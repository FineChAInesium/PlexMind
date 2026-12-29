"""
PlexMind FastAPI application.

Endpoints:
  GET  /api/users
  GET  /api/users/{user_id}/history
  GET  /api/users/{user_id}/recommendations
  POST /api/users/{user_id}/feedback
  GET  /api/trending
  GET  /health
"""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import hmac
from ipaddress import ip_address, ip_network
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote_plus
import httpx

os.umask(0o077)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
)
# Prevent httpx/httpcore from logging full URLs (which contain TMDB api_key in query params)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

_QUERY_PARAM_RE = re.compile(r"(^|[?&])([^?&=\s]+)=[^&\s]*")
_SECRET_PARAM_RE = re.compile(r"secret|token|api[_-]?key|password", re.IGNORECASE)


def _redact_secrets(text: object) -> str:
    """Mask the values of secret-looking query parameters (api_key, webhook_secret, X-Plex-Token...)."""
    def _mask(match: re.Match) -> str:
        if not _SECRET_PARAM_RE.search(unquote_plus(match.group(2))):
            return match.group(0)
        return f"{match.group(1)}{match.group(2)}=***"
    return _QUERY_PARAM_RE.sub(_mask, str(text))


class _SecretQueryFilter(logging.Filter):
    """Redact secret query values from uvicorn's request lines.

    Plex webhooks cannot send headers, so webhook_secret has to travel in the URL.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_secrets(arg) if isinstance(arg, str) else arg for arg in record.args)
        if not record.args and isinstance(record.msg, str):
            record.msg = _redact_secrets(record.msg)
        return True


# The uvicorn CLI configures its loggers before importing this module, and
# dictConfig keeps logger filters. uvicorn.error carries WebSocket handshake URLs.
logging.getLogger("uvicorn.access").addFilter(_SecretQueryFilter())
logging.getLogger("uvicorn.error").addFilter(_SecretQueryFilter())

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from typing import Literal
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app import cache, llama_lifecycle, llm_client, model_advisor, model_trial, plex_auth, plex_client, plex_sync, recommender, scheduler, speech_router, tmdb_client, whisper_models, recommendation_jobs

# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    required_secrets = {
        "PLEXMIND_API_KEY": _API_KEY,
        "PLEXMIND_CONTROL_TOKEN": os.getenv("PLEXMIND_CONTROL_TOKEN", ""),
        "PLEXMIND_BROKER_TOKEN": os.getenv("PLEXMIND_BROKER_TOKEN", ""),
        "PLEXMIND_WEBHOOK_SECRET": os.getenv("PLEXMIND_WEBHOOK_SECRET", ""),
    }
    missing_secrets = [name for name, value in required_secrets.items() if not value]
    if missing_secrets:
        raise RuntimeError(f"Required PlexMind secrets are missing: {', '.join(missing_secrets)}")
    if len(set(required_secrets.values())) != len(required_secrets):
        raise RuntimeError("PlexMind API, control, broker, and webhook secrets must be distinct")
    if _SCRIPT_MODE != "remote":
        raise RuntimeError("PLEXMIND_SCRIPT_MODE must be remote in the least-privilege topology")
    if not os.getenv("DOCKER_BROKER_URL", "") or not _SCRIPTS_API_URL:
        raise RuntimeError("DOCKER_BROKER_URL and SCRIPTS_API_URL are required")
    data_dir = Path(os.getenv("DATA_DIR", "/app/data"))
    required_writes = [
        Path(os.getenv("FEEDBACK_FILE", data_dir / "feedback.json")),
        Path(os.getenv("SHOWN_RECS_FILE", data_dir / "shown_recs.json")),
        Path(os.getenv("WATCHLIST_TRACK_FILE", data_dir / "watchlist_track.json")),
        Path(os.getenv("REC_HISTORY_FILE", data_dir / "recommendation_history.json")),
        data_dir / "recommendation_jobs.json",
        data_dir / "scheduler_state.json",
        _SESSION_FILE,
    ]
    unwritable = [
        str(path) for path in required_writes
        if (path.exists() and not os.access(path, os.W_OK))
        or (not path.exists() and not os.access(path.parent, os.W_OK))
    ]
    if unwritable:
        raise RuntimeError(f"PlexMind persistent files are not writable: {', '.join(unwritable)}")

    _load_sessions()

    ok = await llm_client.recommendations_ready()
    cloud_jobs = llm_client.cloud_jobs()
    sent = [job for job, on in cloud_jobs.items() if on]
    if sent:
        problem = await llm_client.cloud_problem()
        print(f"The cloud API does {' and '.join(sent)}: {llm_client.LLM_MODEL} @ {llm_client.LLM_API_URL}"
              + (f". WARNING: {problem}. Those jobs will fail until resolved." if problem else " (ready)."))
    if llm_client.where().get("translation") == "agent":
        print("Translation is handed to the agent (Antigravity CLI), "
              + ("which is ready." if llm_client.agent()["ready"] else "which is NOT ready: translation will stop until it is."))
    if llm_client.CLOUD:
        if not cloud_jobs.get("translation") and llm_client.where().get("translation") != "agent":
            print(f"Translation keeps using llama.cpp ({llm_client.current_model()}).")
    elif not ok and llama_lifecycle.ON_DEMAND:
        print(f"llama.cpp is on standby; it starts on demand ({llm_client.current_model()}).")
    elif not ok:
        print(
            f"WARNING: llama.cpp model '{llm_client.current_model()}' not found at "
            f"{llm_client.LLAMA_CPP_URL}. Recommendations will fail until resolved."
        )
    else:
        print(f"LLM ready: {llm_client.current_model()} @ {llm_client.LLAMA_CPP_URL}")

    async def _launch_scheduled_script(job: str, max_runtime: int = 0) -> dict:
        payload = {"run_now": True}
        if max_runtime:
            payload["max_runtime_minutes"] = max_runtime
        try:
            return await _scripts_request("POST", f"/jobs/{job}/start", json=payload)
        except HTTPException as exc:
            if exc.status_code == 409:
                return {"status": "already_running"}
            raise

    async def _stop_scheduled_script(job: str) -> dict:
        return await _scripts_request("POST", f"/jobs/{job}/stop")

    async def _scheduled_script_status(job: str) -> dict:
        return await _scripts_request("GET", f"/jobs/{job}")

    scheduler.set_script_launcher(_launch_scheduled_script)
    scheduler.set_script_controls(_stop_scheduled_script, _scheduled_script_status)
    scheduler.set_recommendation_launcher(
        lambda triggered_by: recommendation_jobs.create(triggered_by)
    )
    scheduler.start()
    yield
    scheduler.stop()


limiter = Limiter(key_func=get_remote_address)

app = FastAPI(
    title="PlexMind",
    description="llama.cpp powered movie/TV recommendation engine for Plex",
    version="1.0.30",
    lifespan=lifespan,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------
_cors_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["X-API-Key", "Content-Type"],
)

# ---------------------------------------------------------------------------
# Required API key auth. Startup refuses an unset key.
# ---------------------------------------------------------------------------
_API_KEY = os.getenv("PLEXMIND_API_KEY", "")

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

_API_KEY_COOKIE = "plexmind_api_key"
_SESSIONS: dict[str, float] = {}
_SESSION_FILE = Path(os.getenv(
    "PLEXMIND_SESSION_FILE",
    Path(os.getenv("DATA_DIR", "/app/data")) / "auth_sessions.json",
))
_SESSION_MAX_AGE = max(1, int(os.getenv("PLEXMIND_SESSION_DAYS", "30"))) * 24 * 60 * 60


_SESSION_FILE_VERSION = 2


def _session_id(token: str) -> str:
    """Store only a one-way digest of the browser's opaque session token.

    Keyed by the API key so rotating PLEXMIND_API_KEY revokes every session.
    """
    return hmac.new(_API_KEY.encode(), token.encode(), hashlib.sha256).hexdigest()


def _save_sessions() -> None:
    _SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = _SESSION_FILE.with_suffix(f"{_SESSION_FILE.suffix}.tmp")
    temporary.write_text(
        json.dumps({"version": _SESSION_FILE_VERSION, "sessions": _SESSIONS}, separators=(",", ":")),
        encoding="utf-8",
    )
    os.chmod(temporary, 0o600)
    os.replace(temporary, _SESSION_FILE)


def _load_sessions() -> None:
    _SESSIONS.clear()
    try:
        payload = json.loads(_SESSION_FILE.read_text(encoding="utf-8"))
        if payload.get("version") != _SESSION_FILE_VERSION:
            # v1 stored unkeyed SHA-256 digests, which survive key rotation.
            logging.getLogger(__name__).info("Discarding browser sessions from an older session format")
            return
        sessions = payload.get("sessions", {})
        if not isinstance(sessions, dict):
            raise ValueError("sessions must be an object")
        now = time.time()
        _SESSIONS.update({
            token_id: float(expires)
            for token_id, expires in sessions.items()
            if isinstance(token_id, str) and float(expires) > now
        })
    except FileNotFoundError:
        return
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        logging.getLogger(__name__).warning("Ignoring invalid persisted browser sessions: %s", exc)


def _prune_sessions(now: float | None = None) -> bool:
    now = time.time() if now is None else now
    changed = False
    for token, expires in list(_SESSIONS.items()):
        if expires <= now:
            _SESSIONS.pop(token, None)
            changed = True
    if len(_SESSIONS) >= 1024:
        for token, _expires in sorted(_SESSIONS.items(), key=lambda item: item[1])[:len(_SESSIONS) - 1023]:
            _SESSIONS.pop(token, None)
            changed = True
    return changed


async def _require_key(
    request: Request,
    key: str | None = Depends(_api_key_header),
) -> None:
    """Accept key via X-API-Key or an authenticated same-origin session cookie.
    Uses secrets.compare_digest for timing-safe comparison."""
    if not _API_KEY:
        return
    cookie = request.cookies.get(_API_KEY_COOKIE, "")
    header_ok = bool(key and secrets.compare_digest(key.encode(), _API_KEY.encode()))
    now = time.time()
    if _prune_sessions(now):
        _save_sessions()
    session_ok = bool(cookie and _SESSIONS.get(_session_id(cookie), 0) > now)
    if not header_ok and not session_ok:
        raise HTTPException(status_code=403, detail="Invalid or missing API key")


async def _require_header_key(key: str | None = Depends(_api_key_header)) -> None:
    """Authenticate a new browser session without trusting an existing cookie."""
    if _API_KEY and (not key or not secrets.compare_digest(key.encode(), _API_KEY.encode())):
        raise HTTPException(status_code=403, detail="Invalid or missing API key")


async def _require_webhook_key(request: Request) -> None:
    expected = os.getenv("PLEXMIND_WEBHOOK_SECRET", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Webhook secret is not configured")
    provided = request.query_params.get("webhook_secret", "")
    if not provided or not secrets.compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")


def _secure_cookie() -> bool:
    return os.getenv("PLEXMIND_SECURE_COOKIE", "").lower() in ("1", "true", "yes")


def _start_session(request: Request, response: JSONResponse) -> None:
    """Give this browser a new login, replacing the one it had."""
    if not _API_KEY:
        return
    _prune_sessions()
    previous = request.cookies.get(_API_KEY_COOKIE, "")
    if previous:
        _SESSIONS.pop(_session_id(previous), None)
    session_token = secrets.token_urlsafe(32)
    _SESSIONS[_session_id(session_token)] = time.time() + _SESSION_MAX_AGE
    _save_sessions()
    response.set_cookie(
        _API_KEY_COOKIE, session_token, httponly=True,
        samesite="strict", secure=_secure_cookie(), max_age=_SESSION_MAX_AGE,
    )


@app.post("/api/session", include_in_schema=False)
@limiter.limit("10/minute")
async def create_session(request: Request, _: None = Depends(_require_header_key)):
    response = JSONResponse({"status": "ok"})
    _start_session(request, response)
    return response


# ---------------------------------------------------------------------------
# Sign in with Plex. Before PlexMind has a Plex token this connects it to the
# server the signing-in account owns; afterwards only that owner may log in.
# ---------------------------------------------------------------------------
_PLEX_PIN_COOKIE = "plexmind_plex_pin"
_PENDING_PINS = plex_auth.PendingPins()
_OWNER_ID: dict[str, str] = {}


async def _owner_account_id(client: httpx.AsyncClient) -> str:
    """The plex.tv account id of the token PlexMind runs with."""
    saved_id = plex_auth.saved().get("account_id")
    if saved_id and plex_auth.saved().get("token") == os.getenv("PLEX_TOKEN", ""):
        return str(saved_id)
    if "id" not in _OWNER_ID:
        _OWNER_ID["id"] = str((await plex_auth.account(client, os.getenv("PLEX_TOKEN", ""))).get("id", ""))
    return _OWNER_ID["id"]


async def _is_owner(client: httpx.AsyncClient, pending: dict) -> bool:
    """Whether the signing-in account owns the Plex server PlexMind uses.
    Checked against the server's own identifier first, which needs no token,
    so the owner can still sign in after PlexMind's token was revoked."""
    identity = await plex_auth.server_identity(client, os.getenv("PLEX_URL", ""))
    if identity:
        servers = await plex_auth.owned_servers(client, pending["token"])
        pending["servers"] = servers
        return any(s["id"] == identity for s in servers)
    return str(pending["account"].get("id", "")) == await _owner_account_id(client)

def _session_valid(request: Request) -> bool:
    cookie = request.cookies.get(_API_KEY_COOKIE, "")
    return bool(cookie and _SESSIONS.get(_session_id(cookie), 0) > time.time())


@app.get("/api/auth/status", include_in_schema=False)
async def auth_status(request: Request):
    return {
        "signed_in": not _API_KEY or _session_valid(request),
        "plex_configured": plex_auth.configured(),
    }


class PlexSignInStart(BaseModel):
    reconnect: bool = False


@app.post("/api/auth/plex/start", include_in_schema=False)
@limiter.limit("10/minute")
async def plex_sign_in_start(request: Request, body: PlexSignInStart | None = None):
    reconnect = bool(body and body.reconnect)
    if reconnect:
        # Re-picking the server (a new address, a revoked token) is for a signed-in owner.
        await _require_key(request, request.headers.get("X-API-Key"))
        mode = "reconnect"
    elif not plex_auth.configured():
        # Whoever finishes first-run setup gets the dashboard: only from the
        # home network, never from a forwarded port.
        if not _is_lan(request.client.host if request.client else ""):
            raise HTTPException(status_code=403, detail="First-time setup only works from your home network")
        mode = "setup"
    else:
        mode = "login"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            pin = await plex_auth.create_pin(client)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Could not reach plex.tv: {type(exc).__name__}")
    secret = _PENDING_PINS.add(pin, mode)
    response = JSONResponse({"auth_url": pin["auth_url"], "setup": mode != "login", "mode": mode,
                             "env_token": bool(reconnect and os.getenv("PLEX_TOKEN") and not plex_auth.saved().get("token") == os.getenv("PLEX_TOKEN"))})
    response.set_cookie(
        _PLEX_PIN_COOKIE, secret, httponly=True, samesite="strict",
        secure=_secure_cookie(), max_age=plex_auth.PIN_LIFETIME_SECONDS,
    )
    return response


def _finish_sign_in(request: Request, payload: dict) -> JSONResponse:
    response = JSONResponse(payload)
    _start_session(request, response)
    _PENDING_PINS.drop(request.cookies.get(_PLEX_PIN_COOKIE))
    response.delete_cookie(_PLEX_PIN_COOKIE, samesite="strict")
    return response


async def _connect_server(request: Request, client: httpx.AsyncClient, pending: dict, server: dict) -> JSONResponse:
    url = await plex_auth.reachable_url(client, server, pending["token"])
    if not url:
        raise HTTPException(status_code=502, detail=f"PlexMind cannot reach {server['name']} from its container")
    plex_auth.save(url, pending["token"], pending["account"], server["name"])
    # supervisor.py sees the new file and restarts the API and worker with it.
    return _finish_sign_in(request, {"status": "configured", "server": server["name"], "url": url, "restarting": True})


@app.post("/api/auth/plex/poll", include_in_schema=False)
@limiter.limit("40/minute")
async def plex_sign_in_poll(request: Request):
    pending = _PENDING_PINS.get(request.cookies.get(_PLEX_PIN_COOKIE))
    if not pending:
        raise HTTPException(status_code=410, detail="This sign-in expired; start again")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            if not pending["token"]:
                token = await plex_auth.pin_token(client, pending["id"])
                if not token:
                    return {"status": "waiting"}
                pending["token"] = token
                pending["account"] = await plex_auth.account(client, token)

            if pending.get("mode", "login") == "login" and plex_auth.configured():
                if not await _is_owner(client, pending):
                    _PENDING_PINS.drop(request.cookies.get(_PLEX_PIN_COOKIE))
                    raise HTTPException(status_code=403, detail="Only the owner of this Plex server can sign in to PlexMind")
                # PlexMind's saved token was revoked: the owner just signed in,
                # so use their fresh token (it used to fail every job with 401).
                saved = plex_auth.saved()
                if saved.get("token") and saved.get("token") == os.getenv("PLEX_TOKEN", "") \
                        and await plex_auth.token_valid(client, saved["token"]) is False:
                    plex_auth.save(saved["url"], pending["token"], pending["account"], saved.get("server_name", ""))
                    return _finish_sign_in(request, {"status": "signed_in", "token_refreshed": True, "restarting": True})
                return _finish_sign_in(request, {"status": "signed_in"})

            servers = pending.get("servers") or await plex_auth.owned_servers(client, pending["token"])
            if not servers:
                _PENDING_PINS.drop(request.cookies.get(_PLEX_PIN_COOKIE))
                raise HTTPException(status_code=400, detail="This Plex account does not own a Plex server")
            pending["servers"] = servers
            if len(servers) == 1:
                return await _connect_server(request, client, pending, servers[0])
            return {"status": "choose_server", "servers": [{"id": s["id"], "name": s["name"]} for s in servers]}
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            raise HTTPException(status_code=403, detail="Plex rejected this sign-in or PlexMind's saved token; try again, or Reconnect Plex")
        raise HTTPException(status_code=502, detail=f"plex.tv answered HTTP {exc.response.status_code}")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Could not reach plex.tv: {type(exc).__name__}")


class PlexServerChoice(BaseModel):
    server_id: str = Field(min_length=1, max_length=128)


@app.post("/api/auth/plex/server", include_in_schema=False)
@limiter.limit("10/minute")
async def plex_sign_in_server(request: Request, choice: PlexServerChoice):
    pending = _PENDING_PINS.get(request.cookies.get(_PLEX_PIN_COOKIE))
    if not pending or not pending.get("servers") or pending.get("mode") not in ("setup", "reconnect"):
        raise HTTPException(status_code=410, detail="This sign-in expired; start again")
    server = next((s for s in pending["servers"] if s["id"] == choice.server_id), None)
    if not server:
        raise HTTPException(status_code=404, detail="Unknown server")
    async with httpx.AsyncClient(timeout=10.0) as client:
        return await _connect_server(request, client, pending, server)


@app.delete("/api/session", include_in_schema=False)
async def delete_session(request: Request, everywhere: bool = Query(False)):
    if everywhere:
        # Revoking other browsers' sessions requires an authenticated caller.
        await _require_key(request, request.headers.get("X-API-Key"))
        _SESSIONS.clear()
        _save_sessions()
    token = request.cookies.get(_API_KEY_COOKIE, "")
    if token and not everywhere:
        _SESSIONS.pop(_session_id(token), None)
        _save_sessions()
    response = JSONResponse({"status": "signed_out"})
    response.delete_cookie(_API_KEY_COOKIE, samesite="strict")
    return response

# ---------------------------------------------------------------------------
# LAN allowlist (used as defence-in-depth on webhook)
# ---------------------------------------------------------------------------
_LAN_NETS = [
    ip_network("10.0.0.0/8"),
    ip_network("172.16.0.0/12"),
    ip_network("192.168.0.0/16"),
    ip_network("127.0.0.0/8"),
]

def _is_lan(host: str) -> bool:
    try:
        return any(ip_address(host) in net for net in _LAN_NETS)
    except ValueError:
        return False

# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------
_USER_ID_RE = re.compile(r'^[a-zA-Z0-9_@.\- ]{1,60}$')

def _validate_user_id(user_id: str) -> str:
    if not _USER_ID_RE.match(user_id):
        raise HTTPException(status_code=400, detail="Invalid user_id")
    return user_id


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class FeedbackRequest(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    rating: Literal["like", "dislike", "watched"]
    note: str = Field(default="", max_length=2000)


class RecommendationItem(BaseModel):
    title: str
    year: int | None = None
    type: str            # "movie" | "tv"
    reason: str
    poster_url: str | None = None


class ScriptJobRequest(BaseModel):
    run_now: bool = True
    max_runtime_minutes: int = 0
    target_languages: str | None = None

    @field_validator("target_languages")
    @classmethod
    def validate_target_languages(cls, value: str | None) -> str | None:
        if value is None:
            return None
        languages = [item.strip() for item in value.split(",") if item.strip()]
        if not languages or len(languages) > 10 or any(
            not re.fullmatch(r"[a-z]{2,3}(?:-[A-Za-z]{2,8})?", item) for item in languages
        ):
            raise ValueError("target_languages must be 1-10 comma-separated BCP-47 language tags")
        return ",".join(languages)


_SCRIPT_JOB_NAMES = {"transcribe", "translate", "maintenance-audit", "maintenance-dupes", "maintenance-pgs", "maintenance-all", "retime"}
_SCRIPTS_API_URL = os.getenv("SCRIPTS_API_URL", "http://127.0.0.1:9010").rstrip("/")
_SCRIPT_MODE = os.getenv("PLEXMIND_SCRIPT_MODE", "remote").lower()


def _validate_script_job(job: str) -> str:
    if job not in _SCRIPT_JOB_NAMES:
        raise HTTPException(status_code=404, detail="Unknown script job")
    return job


async def _scripts_request(method: str, path: str, **kwargs):
    headers = dict(kwargs.pop("headers", {}) or {})
    control_token = os.getenv("PLEXMIND_CONTROL_TOKEN", "")
    if control_token:
        headers["X-Control-Token"] = control_token
    if method not in ("GET", "HEAD"):
        headers["Idempotency-Key"] = secrets.token_urlsafe(24)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.request(method, f"{_SCRIPTS_API_URL}{path}", headers=headers, **kwargs)
    except httpx.RequestError:
        detail = (
            "Scripts controller is unavailable"
            if method in ("GET", "HEAD")
            else "Scripts controller outcome is unknown; mutation was not retried"
        )
        raise HTTPException(status_code=503, detail=detail)
    try:
        payload = res.json()
    except ValueError:
        payload = {"detail": res.text}
    if res.status_code >= 400:
        raise HTTPException(status_code=res.status_code, detail=payload)
    return payload


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

async def _whisper_health() -> dict:
    url = os.getenv("WHISPER_API_URL", "http://whisper:9000/asr")

    container_name = os.getenv("WHISPER_CONTAINER_NAME", "whisper-asr-webservice")
    container_state = "unknown"
    actual_model = None
    # With the speech router on (ASR_ROUTER=1) the supervisor has put its
    # address and container here in Whisper's place. "router" then says which
    # language goes to which speech model; it is None while Whisper does it all.
    router = speech_router.describe() if speech_router.enabled() else None
    broker_url = os.getenv("DOCKER_BROKER_URL", "")
    broker_token = os.getenv("PLEXMIND_BROKER_TOKEN", "")
    if broker_url:
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                inspect = await client.get(f"{broker_url.rstrip('/')}/containers/{container_name}/json", headers={"X-Broker-Token": broker_token})
                if inspect.status_code == 200:
                    payload = inspect.json()
                    state = payload.get("State") or {}
                    container_state = "running" if state.get("Running") else "standby" if state.get("Status") in ("created", "exited") else "fault"
                    env = (payload.get("Config") or {}).get("Env") or []
                    if router is not None:
                        # The router's Whisper model is ASR_WHISPER_MODEL, turbo when unset.
                        router = speech_router.describe(env)
                        actual_model = router["whisper_model"]
                    else:
                        for item in env:
                            if item.startswith("ASR_MODEL="):
                                actual_model = item.split("=", 1)[1]
                                break
        except Exception:
            pass
    if container_state == "standby":
        return {"ready": False, "state": "standby", "url": url, "actual_model": actual_model, "router": router}

    base_url = url[:-4] if url.endswith("/asr") else url.rstrip("/")
    probes = [base_url or url, url]
    last_error = ""
    for probe in probes:
        try:
            async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
                res = await client.get(probe)
            if router is not None and res.status_code == 200:
                try:
                    router = speech_router.with_answer(router, res.json())
                except ValueError:
                    pass
            return {
                "ready": res.status_code < 500,
                "url": url,
                "status_code": res.status_code,
                "state": "ready" if res.status_code < 500 else "fault",
                "actual_model": actual_model,
                "router": router,
            }
        except Exception as exc:
            last_error = str(exc)
    return {"ready": False, "state": "starting" if container_state == "running" else "fault", "url": url, "actual_model": actual_model, "router": router, "error": last_error or "unreachable"}


@app.get("/health/live")
def health_live():
    """Fast liveness check for the UI connection badge. Does not probe sidecars."""
    return {"status": "ok"}


_PLEX_HEALTH: dict = {"checked": 0.0, "value": None}


def _plex_health() -> dict:
    """Whether Plex itself answers, rechecked at most every 30 seconds."""
    if not plex_auth.configured():
        return {"ready": False, "error": "Not connected yet: sign in with Plex", "configured": False}
    if time.time() - _PLEX_HEALTH["checked"] > 30 or _PLEX_HEALTH["value"] is None:
        ready, reason = plex_client.server_reachable()
        _PLEX_HEALTH.update(checked=time.time(), value={"ready": ready, "error": reason, "configured": True})
    return _PLEX_HEALTH["value"]


@app.get("/health")
async def health():
    # Which jobs the cloud API does, as saved on the dashboard since last asked.
    cloud_jobs = llm_client.cloud_jobs()
    uses_cloud = any(cloud_jobs.values())
    where = llm_client.where()
    agent = llm_client.agent() if "agent" in where.values() else None
    llm_ok, whisper, plex = await asyncio.gather(
        llm_client.recommendations_ready(),
        _whisper_health(),
        asyncio.to_thread(_plex_health),
    )
    # Answered from the check just made (it is remembered for a while).
    llm_error = await llm_client.cloud_problem() if uses_cloud else None
    if llm_ok:
        llm_state = "ready"
    elif llama_lifecycle.ON_DEMAND and not llm_client.CLOUD:
        # Stopped on purpose between uses: like Whisper, that is standby, not a fault.
        container = await llama_lifecycle.container_state()
        llm_state = {"standby": "standby", "running": "starting"}.get(container, "fault")
    else:
        llm_state = "fault"
    llm_available = llm_state in ("ready", "standby")
    try:
        scripts = await _scripts_request("GET", "/health")
    except HTTPException as exc:
        scripts = {"status": "unavailable", "detail": exc.detail}
    heartbeat_path = Path(os.getenv("DATA_DIR", "/app/data")) / "recommendation_worker_heartbeat"
    try:
        recommendation_worker_ready = time.time() - float(heartbeat_path.read_text()) < 10
    except (OSError, ValueError):
        recommendation_worker_ready = False
    return {
        "status": "ok" if llm_available and scripts["status"] == "ok" and recommendation_worker_ready else "degraded",
        "version": app.version,
        "plex": plex,
        # The model recommendations use, the llama.cpp model, and the model
        # translation uses: all the same unless a job is sent to a cloud API.
        "llm": llm_client.recommendation_model(),
        "llm_local": llm_client.current_model(),
        "llm_translation": (agent["model"] or "Antigravity CLI") if where.get("translation") == "agent"
        else llm_client.LLM_MODEL if cloud_jobs.get("translation") else llm_client.current_model(),
        "llm_ready": llm_ok,
        "llm_state": llm_state,
        "llm_on_demand": llama_lifecycle.ON_DEMAND and not llm_client.CLOUD,
        # llm_cloud: recommendations go to the cloud API. llm_cloud_jobs: every job.
        "llm_cloud": llm_client.CLOUD,
        "llm_cloud_jobs": cloud_jobs,
        "llm_cloud_host": llm_client.cloud_host() if uses_cloud else None,
        "llm_cloud_model": llm_client.LLM_MODEL if uses_cloud else None,
        "llm_error": llm_error,
        # Where each job goes: "local", "cloud" or "agent". llm_agent is set
        # while a job is handed to the agent: whether it can work, and why not.
        "llm_where": where,
        "llm_agent": {"ready": agent["ready"], "note": agent["note"], "cli": agent["cli"], "model": agent["model"]}
        if agent else None,
        "whisper": whisper,
        "scripts": scripts,
        "recommendation_worker_ready": recommendation_worker_ready,
        # Without TMDB, picks have no ratings or posters and genres come from Plex only.
        "tmdb_configured": bool(tmdb_client.TMDB_API_KEY),
    }


@app.get("/api/users")
def list_users(_: None = Depends(_require_key)):
    """List all Plex users available on this server."""
    try:
        users = plex_client.get_users()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Plex error: {exc}")
    return {"users": users}


@app.get("/api/users/{user_id}/history")
def user_history(user_id: str, _: None = Depends(_require_key)):
    """Return the deduplicated watch history for a specific user."""
    _validate_user_id(user_id)
    try:
        history = plex_client.get_watch_history(user_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Plex error: {exc}")
    return {
        "user_id": user_id,
        "count": len(history),
        "history": [
            {
                "title": item.title,
                "year": item.year,
                "type": item.media_type,
                "genres": item.genres,
            }
            for item in history
        ],
    }


@app.get("/api/recommendations/recent", response_model=list[RecommendationItem])
def recent_recommendations(limit: int = Query(24, ge=1, le=60), _: None = Depends(_require_key)):
    """Return recently generated recommendations from persistent history."""
    return cache.get_recent_recommendations(limit)


@app.get("/api/recommendations/log/status", dependencies=[Depends(_require_key)])
def recommendation_log_status():
    """Return dashboard log metadata for recommendation batch runs."""
    return scheduler.recommendation_log_status()


@app.get("/api/recommendations/log", dependencies=[Depends(_require_key)])
def recommendation_log(lines: int = Query(200, ge=1, le=500)):
    """Return the current recommendation batch log session."""
    return {
        "job": "recommendations",
        "log": scheduler.recommendation_log_tail(lines),
        "mode": "local",
        "session_only": True,
    }


async def _llm_gate(user_id: str, force: bool) -> None:
    """Refuse a dashboard request that needs the LLM while a media job or the
    batch holds the GPU lock: it used to load a model next to Whisper or a
    translation and run the GPU out of memory. Cached picks are still served.
    With a cloud API the request loads nothing on the GPU, so it is let through."""
    if llm_client.cloud():
        return
    if not force and await asyncio.to_thread(cache.cache_get, user_id) is not None:
        return
    if await asyncio.to_thread(scheduler._gpu_lock_held):
        raise HTTPException(status_code=409, detail="A transcription, translation or recommendation run is using the GPU; try again when it finishes")


@app.get("/api/users/{user_id}/recommendations", response_model=list[RecommendationItem])
@limiter.limit("20/minute")
async def user_recommendations(
    request: Request,
    user_id: str,
    force: bool = Query(False, description="Bypass cache and regenerate"),
    _: None = Depends(_require_key),
):
    """
    Return personalised recommendations for a specific user.
    Results are cached per-user and invalidated on new feedback.
    """
    _validate_user_id(user_id)
    await _llm_gate(user_id, force)
    try:
        recs = await recommender.get_recommendations(user_id, force=force)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=f"LLM parse error: {exc}")
    return recs


@app.post("/api/users/{user_id}/feedback")
def user_feedback(user_id: str, body: FeedbackRequest, _: None = Depends(_require_key)):
    """
    Record like / dislike / watched feedback for a recommendation.
    Automatically invalidates the user's recommendation cache.
    """
    _validate_user_id(user_id)
    cache.add_feedback(user_id, body.title, body.rating, body.note)
    return {"status": "ok", "user_id": user_id, "title": body.title, "rating": body.rating}


@app.delete("/api/users/{user_id}/feedback")
def delete_feedback(user_id: str, title: str | None = Query(None, max_length=300), _: None = Depends(_require_key)):
    """Forget the user's feedback on TITLE, or all of it (a dislike used to be permanent)."""
    _validate_user_id(user_id)
    return {"status": "ok", "removed": cache.remove_feedback(user_id, title)}


@app.get("/api/users/{user_id}/feedback")
def get_feedback(user_id: str, _: None = Depends(_require_key)):
    """Return all feedback entries for a user."""
    _validate_user_id(user_id)
    return {
        "user_id": user_id,
        "feedback": cache.get_user_feedback(user_id),
    }


@app.post("/api/users/{user_id}/sync")
async def sync_plex(user_id: str, force: bool = Query(False), _: None = Depends(_require_key)):
    """
    Push the current recommendations for this user into a Plex collection
    and pin it to the home screen between Continue Watching and Recently Added.
    Re-runs recommendation generation if force=True or cache is empty.
    """
    _validate_user_id(user_id)
    await _llm_gate(user_id, force)
    recs = await recommender.get_recommendations(user_id, force=force)
    if not recs:
        raise HTTPException(status_code=404, detail="No recommendations to sync — generate them first.")
    def _sync() -> dict:
        users = plex_client.get_users()
        username = next((u["username"] for u in users if str(u["id"]) == str(user_id)), str(user_id))
        user_token = None if user_id == "admin" else plex_client.get_user_token(user_id)
        return plex_sync.sync_to_plex(user_id, username, recs, user_token=user_token)

    try:
        result = await asyncio.to_thread(_sync)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Plex sync failed: {exc}")
    mode = str(result.get("mode", ""))
    if not mode or mode.endswith("_error"):
        # The dashboard used to say "sent to Plex" whenever this returned at all.
        raise HTTPException(status_code=502, detail=f"Picks were made but did not reach Plex: "
                                                    f"{result.get('error') or result.get('reason') or mode or 'unknown'}")
    delivered = await asyncio.to_thread(plex_sync.mark_delivered, user_id, recs, result)
    status = "partial" if mode.endswith("_partial") or result.get("unmatched") else "ok"
    return {"status": status, "user_id": user_id, "delivered": len(delivered), **result}


@app.delete("/api/users/{user_id}/sync")
def remove_plex_sync(user_id: str, _: None = Depends(_require_key)):
    """Remove the PlexMind collection from Plex for this user."""
    _validate_user_id(user_id)
    try:
        users = plex_client.get_users()
        username = next((u["username"] for u in users if str(u["id"]) == str(user_id)), str(user_id))
        plex_sync.remove_collection(user_id, username)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Plex remove failed: {exc}")
    return {"status": "removed", "user_id": user_id}


@app.post("/api/run-all")
@limiter.limit("3/hour")
async def run_all(
    request: Request,
    _: None = Depends(_require_key),
):
    """
    Trigger recommendation generation + Plex sync for all users.
    Returns immediately with a job_id. Poll /api/jobs/{job_id}/status or
    stream /api/jobs/{job_id}/events (SSE) to track progress.
    """
    job_id = recommendation_jobs.create("api")
    return {
        "status": "started",
        "job_id": job_id,
        "events_url": f"/api/jobs/{job_id}/events",
    }


@app.get("/api/jobs/{job_id}/status")
def job_status(job_id: str, _: None = Depends(_require_key)):
    """Return the current status of a run-all job."""
    job = recommendation_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"job_id": job_id, **job}


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str, _: None = Depends(_require_key)):
    """
    Server-Sent Events stream for a run-all job.
    Connect immediately after POST /api/run-all and receive progress events.
    Stream ends with a 'done' or 'error' event.
    """
    if recommendation_jobs.get(job_id) is None:
        raise HTTPException(status_code=404, detail="Job not found")

    async def generate():
        index = 0
        while True:
            job = recommendation_jobs.get(job_id)
            if not job:
                break

            events = job.get("details", [])
            while index < len(events):
                event = events[index]
                index += 1
                yield f"data: {json.dumps(event)}\n\n"
                if event.get("type") in ("done", "error", "already_running"):
                    return

            if job.get("status") in ("completed", "failed", "skipped", "interrupted"):
                return

            await asyncio.sleep(1)
            yield ": keepalive\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream",
                              headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/scripts/health", dependencies=[Depends(_require_key)])
async def scripts_health():
    """Return scripts control-service health."""
    return await _scripts_request("GET", "/health")


@app.get("/api/whisper/models", dependencies=[Depends(_require_key)])
async def available_whisper_models():
    """Return only Whisper models already present in the mounted local cache."""
    inventory = whisper_models.discover()
    sidecar = await _whisper_health()
    inventory["actual_sidecar_model"] = sidecar.get("actual_model")
    inventory["sidecar_state"] = sidecar.get("state")
    # Not None while the speech router is on: {language: model} and the like.
    inventory["router"] = sidecar.get("router")
    inventory["ready_for_start"] = bool(
        inventory.get("configured_model")
        and sidecar.get("actual_model") == inventory.get("configured_model")
    )
    return inventory


@app.get("/api/model-advisor", dependencies=[Depends(_require_key)])
def advise_models(context_tokens: int = Query(8192, ge=2048, le=32768)):
    """Recommend compatible quantizations without downloading or switching models."""
    return model_advisor.recommendations(scheduler.gpu_info(), context_tokens, llm_client.current_model())


class ModelChoice(BaseModel):
    model: str = Field(min_length=1, max_length=200)


@app.get("/api/models", dependencies=[Depends(_require_key)])
async def available_models():
    """Models this server can use, and which one is selected."""
    return await llm_client.list_models()


@app.post("/api/models", dependencies=[Depends(_require_key)])
async def select_model(choice: ModelChoice):
    """Use MODEL from now on. The choice is remembered across restarts."""
    available = await llm_client.list_models()
    if choice.model not in {item["id"] for item in available["models"]}:
        raise HTTPException(status_code=422, detail=f"{choice.model} is not available on this server")
    failures = model_trial.failed(choice.model)
    if failures:
        raise HTTPException(status_code=409, detail=f"{choice.model} failed its trial: {'; '.join(failures)}")
    llm_client.save_model(choice.model)
    return await llm_client.list_models()


class CloudSettings(BaseModel):
    """A change to the cloud API settings. A field left out stays as it is.
    An empty api_url, model or api_key removes the saved value, which puts the
    server's own (LLM_API_URL, LLM_MODEL, LLM_API_KEY) or the default back."""
    api_url: str | None = Field(None, max_length=400)
    model: str | None = Field(None, max_length=300)
    api_key: str | None = Field(None, max_length=600)
    jobs: dict[Literal["recommendations", "translation"], Literal["local", "cloud", "agent"]] | None = None
    # The agent (Antigravity CLI in its companion container): its model, ""
    # for the CLI's own default, the share of its allowance left alone, and
    # which translations the local model made it makes again.
    agent_model: str | None = Field(None, max_length=100)
    agent_reserve_pct: int | None = Field(None, ge=0, le=95)
    agent_redo: Literal["off", "next_up", "all"] | None = None


async def _cloud_status() -> dict:
    settings = llm_client.cloud_settings()
    in_use = any(settings["cloud_jobs"].values())
    # Asked of the provider at most every few minutes; see cloud_problem().
    return {**settings, "problem": await llm_client.cloud_problem() if in_use else None}


@app.get("/api/llm/cloud", dependencies=[Depends(_require_key)])
async def cloud_llm_settings():
    """The cloud API and which jobs are sent to it. The key is never returned:
    only whether one is set, where it came from and its last four characters."""
    llm_client.refresh()
    return await _cloud_status()


@app.post("/api/llm/cloud", dependencies=[Depends(_require_key)])
@limiter.limit("30/minute")
async def save_cloud_llm_settings(request: Request, body: CloudSettings):
    """Save the cloud API and where each job goes. Recommendations follow at
    the next request or batch, translation at its next run."""
    try:
        llm_client.save_cloud_settings(body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Could not save the cloud settings") from exc
    return await _cloud_status()


@app.post("/api/llm/cloud/test", dependencies=[Depends(_require_key)])
@limiter.limit("12/minute")
async def check_cloud_llm_settings(request: Request, body: CloudSettings):
    """Ask the provider whether an address, key and model work: the values
    given, and the saved ones for the rest. Nothing is saved."""
    try:
        candidate = llm_client.llm_route.preview(
            body.model_dump(exclude_none=True, exclude={"jobs", "agent_model", "agent_reserve_pct", "agent_redo"}))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    host = llm_client.llm_route.host(candidate["api_url"])
    if not candidate["api_key"]:
        problem = "No API key is set"
    else:
        problem = await llm_client.check_cloud(candidate["api_url"], candidate["api_key"], candidate["model"])
    return {"ok": problem is None, "problem": problem, "host": host, "model": candidate["model"]}


_TRIAL_TASK: dict = {}


async def _pause_translation() -> bool:
    """Stop a running translation for a trial; True if it was running."""
    try:
        status = await _scripts_request("GET", "/jobs/translate")
    except HTTPException:
        return False
    if not status.get("running"):
        return False
    await _scripts_request("POST", "/jobs/translate/stop")
    model_trial.STATE["step"] = "Pausing translation (it resumes from where it stopped)"
    for _ in range(60):
        await asyncio.sleep(2)
        if not (await _scripts_request("GET", "/jobs/translate")).get("running"):
            break
    return True


async def _resume_translation() -> None:
    await _scripts_request("POST", "/jobs/translate/start", json={"run_now": True})


@app.get("/api/models/trial", dependencies=[Depends(_require_key)])
async def model_trial_status():
    """The running or last trial, and the saved result of every model tried."""
    return {"state": model_trial.STATE, "trials": model_trial.saved_trials(),
            "languages": model_trial.target_languages()}


@app.post("/api/models/trial", dependencies=[Depends(_require_key)])
@limiter.limit("6/hour")
async def start_model_trial(request: Request, choice: ModelChoice):
    """Try MODEL on this GPU next to the current one; takes a few minutes."""
    if model_trial.STATE.get("status") == "running":
        raise HTTPException(status_code=409, detail=f"A trial of {model_trial.STATE.get('model')} is already running")
    available = await llm_client.list_models()
    if choice.model not in {item["id"] for item in available["models"]}:
        raise HTTPException(status_code=422, detail=f"{choice.model} is not available on this server")
    model_trial.STATE.update(status="running", model=choice.model, step="Starting", result=None, error=None)
    _TRIAL_TASK["task"] = asyncio.create_task(model_trial.run_trial(
        choice.model, available["current"], _pause_translation, _resume_translation))
    return {"status": "started", "model": choice.model}


@app.get("/api/scripts/jobs", dependencies=[Depends(_require_key)])
async def script_jobs():
    """Return all PlexMind-controlled script jobs."""
    return await _scripts_request("GET", "/jobs")


@app.get("/api/scripts/{job}/status", dependencies=[Depends(_require_key)])
async def script_job_status(job: str):
    """Return status for a transcription or translation script job."""
    job = _validate_script_job(job)
    return await _scripts_request("GET", f"/jobs/{job}")


@app.get("/api/scripts/{job}/log", dependencies=[Depends(_require_key)])
async def script_job_log(job: str, lines: int = Query(200, ge=1, le=500)):
    """Return the tail of a transcription or translation log."""
    job = _validate_script_job(job)
    return await _scripts_request("GET", f"/jobs/{job}/log", params={"lines": lines})


@app.post("/api/scripts/{job}/start", dependencies=[Depends(_require_key)])
@limiter.limit(os.getenv("SCRIPT_START_RATE_LIMIT", "60/hour"))
async def script_job_start(request: Request, job: str, body: ScriptJobRequest):
    """Start a transcription or translation job in the scripts container."""
    job = _validate_script_job(job)
    payload = body.model_dump()
    if payload.get("max_runtime_minutes", 0) < 0 or payload.get("max_runtime_minutes", 0) > 10080:
        raise HTTPException(status_code=422, detail="max_runtime_minutes must be 0-10080")
    return await _scripts_request("POST", f"/jobs/{job}/start", json=payload)


@app.post("/api/scripts/{job}/stop", dependencies=[Depends(_require_key)])
async def script_job_stop(job: str):
    """Stop a transcription or translation job in the scripts container."""
    job = _validate_script_job(job)
    if job == "translate":
        scheduler.clear_translation_pause()  # a stop by the user is not resumed
    # A stop inside the job's window is final for that window, not a failure to retry.
    scheduler.mark_window_done(job)
    return await _scripts_request("POST", f"/jobs/{job}/stop")


@app.get("/api/scheduler/status", dependencies=[Depends(_require_key)])
def scheduler_status():
    """Return next scheduled run time and GPU state."""
    from app.scheduler import gpu_info
    job = scheduler.scheduler.get_job("monthly_recs")
    next_run = job.next_run_time.isoformat() if job and job.next_run_time else None
    info = gpu_info()
    util = info["pct"]
    vendor = info["vendor"]
    trigger = job.trigger if job else None

    def _cron_expr(index: int, default: str) -> str:
        if not trigger:
            return default
        field = trigger.fields[index]
        return str(field.expressions[0])

    cron_day = _cron_expr(2, "1")
    cron_hour = _cron_expr(5, "3")
    cron_minute = _cron_expr(6, "0")
    threshold = int(os.getenv("GPU_THRESHOLD_PCT", "30"))
    return {
        "next_run_utc": next_run,
        "gpu_utilization_pct": util,
        "gpu_vendor": vendor,
        "gpu_detection_source": info.get("source"),
        "gpu_probe_error": info.get("probe_error"),
        "gpu_threshold_pct": threshold,
        "gpu_busy": (util or 0) >= threshold,
        "cron_day": cron_day,
        "cron_hour": cron_hour,
        "cron_minute": cron_minute,
        "script_timezone": os.getenv("TZ", "UTC"),
        "script_windows": {job: {"start_hour": s["start_hour"], "end_hour": s["end_hour"], "max_runtime": s["max_runtime"]}
                           for job, s in scheduler.job_schedules().items() if "start_hour" in s},
        "schedules": scheduler.job_schedules(),
        "alerts": scheduler.alerts(),
    }


class JobSchedule(BaseModel):
    start_hour: int | None = Field(None, ge=0, le=23)
    end_hour: int | None = Field(None, ge=0, le=23)
    max_runtime: int | None = Field(None, ge=0, le=10080)
    enabled: bool | None = None
    weekday: int | None = Field(None, ge=0, le=6)
    hour: int | None = Field(None, ge=0, le=23)


@app.post("/api/scheduler/jobs/{job}", dependencies=[Depends(_require_key)])
def save_job_schedule(job: str, body: JobSchedule):
    """Save when JOB runs. Takes effect at the next scheduler tick (15 min)."""
    values = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        return {"schedules": scheduler.save_job_schedule(job, values)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/scheduler/configure", dependencies=[Depends(_require_key)])
def scheduler_configure(
    day: int = Query(1, ge=1, le=28, description="Day of month (1–28)"),
    hour: int = Query(3, ge=0, le=23, description="Hour (UTC, 0–23)"),
    minute: int = Query(0, ge=0, le=59, description="Minute (0–59)"),
):
    """Reschedule the monthly recommendation batch run."""
    next_run = scheduler.configure_monthly(day, hour, minute)
    return {"status": "ok", "day": day, "hour": hour, "minute": minute, "next_run_utc": next_run}


class ThrottleRequest(BaseModel):
    limits: dict[str, int | None]


# Lowest and highest limit the dashboard accepts for each sensor.
THROTTLE_RANGES = {
    "THROTTLE_GPU_TEMP": (30, 110),
    "THROTTLE_CPU_TEMP": (30, 110),
    "THROTTLE_NVME_TEMP": (30, 110),
    "THROTTLE_DISK_TEMP": (30, 110),
    "THROTTLE_RAM_PCT": (20, 99),
}


def _throttle_limits_file() -> Path:
    return Path(os.getenv("DATA_DIR", "/app/data")) / "throttle_limits.json"


def _throttle_status() -> dict:
    """Each sensor's limit, reading and allowed range."""
    try:
        result = subprocess.run([sys.executable, str(scheduler.RESOURCE_GUARD), "status"],
                                capture_output=True, text=True, timeout=45, check=True)
        data = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Could not read the server's sensors") from exc
    for sensor in data["sensors"]:
        sensor["min"], sensor["max"] = THROTTLE_RANGES[sensor["name"]]
    return data


@app.get("/api/throttle", dependencies=[Depends(_require_key)])
def throttle_status():
    """Return every sensor's limit and current reading."""
    return _throttle_status()


@app.post("/api/throttle", dependencies=[Depends(_require_key)])
def throttle_configure(request: ThrottleRequest):
    """Save the limits (null turns a sensor off). Running jobs pick them up."""
    if set(request.limits) != set(THROTTLE_RANGES):
        raise HTTPException(status_code=422, detail="Send a limit, or null, for every sensor")
    for name, value in request.limits.items():
        low, high = THROTTLE_RANGES[name]
        if value is not None and not low <= value <= high:
            raise HTTPException(status_code=422, detail=f"{name} must be between {low} and {high}")
    path = _throttle_limits_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".throttle_limits.")
    try:
        with os.fdopen(handle, "w") as stream:
            json.dump(request.limits, stream)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except OSError as exc:
        Path(temporary).unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail="Could not save the limits") from exc
    return _throttle_status()


def _script_module(name: str):
    """A helper from scripts/: /app in the image, ../scripts in a checkout."""
    import importlib
    try:
        return importlib.import_module(name)
    except ImportError:
        import importlib.util
        path = Path(__file__).resolve().parents[2] / "scripts" / f"{name}.py"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
        return module


def _subtitle_sync_module():
    return _script_module("subtitle_sync")


@app.get("/api/subtitle-sync", dependencies=[Depends(_require_key)])
def subtitle_sync_status():
    """Results of the subtitle sync check, and whether it fixes or only reports."""
    module = _subtitle_sync_module()
    module.DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data"))
    module.STATE_FILE = module.DATA_DIR / "subtitle_sync.json"
    module.SETTINGS_FILE = module.DATA_DIR / "subtitle_sync_settings.json"
    return module.summary()


class SubtitleSyncSettings(BaseModel):
    mode: Literal["fix", "report", "off"]


@app.post("/api/subtitle-sync/settings", dependencies=[Depends(_require_key)])
def subtitle_sync_settings(request: SubtitleSyncSettings):
    path = Path(os.getenv("DATA_DIR", "/app/data")) / "subtitle_sync_settings.json"
    try:
        llm_client._write_json(path, {"mode": request.mode})
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Could not save the setting") from exc
    return subtitle_sync_status()


@app.get("/api/subtitle-retime", dependencies=[Depends(_require_key)])
def subtitle_retime_status():
    """The re-time queue, and what re-timing did with each subtitle it looked at."""
    return _script_module("subtitle_retime").summary()


class SubtitleRetimeRequest(BaseModel):
    files: list[str] = Field(default_factory=list, max_length=200)
    reported: bool = False
    again: bool = False


@app.post("/api/subtitle-retime/queue", dependencies=[Depends(_require_key)])
def subtitle_retime_queue(request: SubtitleRetimeRequest):
    """Queue videos for the retime job: by video or subtitle path, or everything
    the sync check found out of step. Of the latter, a video the job has
    already dealt with is left out until something beside it changes
    (`left_out` counts them; `again` queues them too). A video named by path
    is always queued. The job itself is started like any other script job
    (/api/scripts/retime/start)."""
    module = _script_module("subtitle_retime")
    videos, left_out = module.reported(again=request.again) if request.reported else ([], 0)
    for raw in request.files:
        path = Path(raw)
        video = module.video_for(path) if module.inside_library(path) else None
        if video is None:
            raise HTTPException(status_code=422, detail=f"Not a video or subtitle in the library: {path.name}")
        videos.append(str(video))
    if not videos and not left_out:
        raise HTTPException(status_code=422, detail="Nothing to queue")
    try:
        added = module.enqueue(videos) if videos else 0
    except (OSError, TimeoutError) as exc:
        raise HTTPException(status_code=500, detail="Could not save the queue") from exc
    return {**module.summary(), "added": added, "left_out": left_out}


@app.delete("/api/subtitle-retime/queue", dependencies=[Depends(_require_key)])
def subtitle_retime_clear():
    """Empty the re-time queue. A video being worked on is finished first."""
    module = _script_module("subtitle_retime")
    try:
        module.dequeue(None)
    except (OSError, TimeoutError) as exc:
        raise HTTPException(status_code=500, detail="Could not save the queue") from exc
    return module.summary()


_LANGUAGE_TAG = re.compile(r"[a-z]{2,3}(?:-[A-Za-z]{2,8})?")


def _translation_settings_path() -> Path:
    return Path(os.getenv("DATA_DIR", "/app/data")) / "translation_settings.json"


def _language_list(raw: str | None) -> list[str]:
    return [item.strip() for item in str(raw or "").split(",") if item.strip()]


def _translation_settings() -> dict:
    try:
        data = json.loads(_translation_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


_FOREIGN_OFF = ("off", "0", "no", "none", "false")


def _foreign_into() -> str:
    """The language a video in another language gets a subtitle in, made from
    PlexMind's transcript of it; "off" leaves such videos as transcribed. The
    saved choice, else FOREIGN_INTO, else the language subtitles are
    translated from. translate.sh reads the same (scripts/foreign_transcript.py)."""
    source = (os.getenv("SOURCE_LANG") or "en").strip() or "en"
    value = str(_translation_settings().get("foreign_into") or os.getenv("FOREIGN_INTO") or source).strip()
    if value.lower() in _FOREIGN_OFF:
        return "off"
    return value if _LANGUAGE_TAG.fullmatch(value) else source


def _translation_languages() -> dict:
    saved = _translation_settings().get("target_languages") or []
    default = _language_list(os.getenv("TARGET_LANGUAGES", "zh,es-MX"))
    # chinese_script: the characters zh is written in. The dashboard offers the
    # choice only while zh is one of the languages.
    return {"languages": saved or default, "saved": saved, "server_default": default,
            "chinese_script": model_trial.chinese_script(), "foreign_into": _foreign_into()}


class TranslationLanguages(BaseModel):
    # Each is saved only when sent, so the languages box and the Chinese
    # characters switch do not undo each other.
    target_languages: str | None = Field(default=None, max_length=200)  # blank: back to TARGET_LANGUAGES
    chinese_script: Literal["traditional", "simplified"] | None = None
    foreign_into: str | None = Field(default=None, max_length=20)  # a language tag or "off"; blank: back to FOREIGN_INTO

    @field_validator("foreign_into")
    @classmethod
    def validate_foreign_into(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if value.lower() in _FOREIGN_OFF:
            return "off"
        if value and not _LANGUAGE_TAG.fullmatch(value):
            raise ValueError("foreign_into must be one language tag, e.g. en, or off")
        return value

    @field_validator("target_languages")
    @classmethod
    def validate_languages(cls, value: str | None) -> str | None:
        if value is None:
            return None
        languages = _language_list(value)
        if len(languages) > 10 or any(not _LANGUAGE_TAG.fullmatch(item) for item in languages):
            raise ValueError("target_languages must be up to 10 comma-separated language tags, e.g. zh,es-MX")
        return ",".join(languages)


@app.get("/api/translation/languages", dependencies=[Depends(_require_key)])
def translation_languages():
    """Languages translation uses: the saved choice, else TARGET_LANGUAGES."""
    return _translation_languages()


@app.post("/api/translation/languages", dependencies=[Depends(_require_key)])
def save_translation_languages(request: TranslationLanguages):
    """Save the languages every translation run uses, scheduled ones too.
    A blank value goes back to the server's TARGET_LANGUAGES. chinese_script
    saves which characters Chinese (zh) subtitles are written in.
    foreign_into saves the language videos in another language get a
    subtitle in ("off": none; blank: back to the server's FOREIGN_INTO)."""
    path = _translation_settings_path()
    settings = _translation_settings()
    if request.target_languages is not None:
        settings["target_languages"] = _language_list(request.target_languages)
    if request.chinese_script is not None:
        settings["chinese_script"] = request.chinese_script
    if request.foreign_into is not None:
        settings["foreign_into"] = request.foreign_into
    settings = {key: value for key, value in settings.items() if value}
    try:
        if settings:
            llm_client._write_json(path, settings)
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Could not save the languages") from exc
    return _translation_languages()


@app.get("/api/maintenance/report", dependencies=[Depends(_require_key)])
def maintenance_report():
    """The newest library audit or maintenance report, as text."""
    folder = Path(os.getenv("REPORT_DIR") or Path(os.getenv("DATA_DIR", "/app/data")) / "reports")
    try:
        # The newest audit first: a later cleanup summary used to hide it.
        reports = sorted((p for p in folder.iterdir() if p.is_file() and p.suffix in (".txt", ".md")),
                         key=lambda p: (p.name.startswith("audit_"), p.stat().st_mtime), reverse=True) if folder.is_dir() else []
        if not reports:
            return {"name": None, "text": "", "updated": None, "truncated": False}
        newest = reports[0]
        data = newest.read_bytes()
        updated = newest.stat().st_mtime
    except PermissionError as exc:
        # The jobs write the reports as root. One written before they were made
        # readable here is opened up by the next report or audit.
        raise HTTPException(status_code=503, detail="The dashboard is not allowed to read the newest report. "
                            "Run Audit Library once: that makes the reports readable.") from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Could not read the maintenance reports") from exc
    return {"name": newest.name, "text": data[:200_000].decode("utf-8", "replace"),
            "updated": updated, "truncated": len(data) > 200_000}


@app.get("/api/storage", dependencies=[Depends(_require_key)])
async def storage_info():
    """Return media-library capacity from the least-privilege scripts worker."""
    return await _scripts_request("GET", "/storage")


def _read_env_stats(path: Path) -> dict[str, int]:
    stats: dict[str, int] = {}
    try:
        for raw_line in path.read_text(errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            try:
                stats[key.strip()] = int(value.strip())
            except ValueError:
                continue
    except OSError:
        pass
    return stats


@app.get("/api/script-stats", dependencies=[Depends(_require_key)])
def script_stats():
    """Return lifetime transcription and translation counters."""
    data_dir = Path(os.getenv("DATA_DIR", "/app/data"))
    transcribe = _read_env_stats(data_dir / "lifetime_stats.env")
    translate = _read_env_stats(data_dir / "translation_stats.env")
    transcribe_processed = (
        transcribe.get("LIFETIME_ENGLISH_PROCESSED", 0)
        + transcribe.get("LIFETIME_BILINGUAL_PROCESSED", 0)
        + transcribe.get("LIFETIME_FOREIGN_PROCESSED", 0)
    )
    return {
        "transcribe": {
            "scanned": transcribe.get("LIFETIME_SCANNED", 0),
            "processed": transcribe_processed,
            "english_processed": transcribe.get("LIFETIME_ENGLISH_PROCESSED", 0),
            "bilingual_processed": transcribe.get("LIFETIME_BILINGUAL_PROCESSED", 0),
            "foreign_processed": transcribe.get("LIFETIME_FOREIGN_PROCESSED", 0),
            "skipped_existing": transcribe.get("LIFETIME_SKIPPED_EXISTING", 0),
            "skipped_failed": transcribe.get("LIFETIME_SKIPPED_FAILED", 0),
            "skipped_size": transcribe.get("LIFETIME_SKIPPED_SIZE", 0),
            "hallucinations_cleaned": transcribe.get("LIFETIME_HALLUCINATIONS_CLEANED", 0),
            "processing_seconds": transcribe.get("LIFETIME_PROCESSING_SECONDS", 0),
        },
        "translate": {
            "scanned": translate.get("LIFETIME_SCANNED", 0),
            "processed": translate.get("LIFETIME_PROCESSED", 0),
            "skipped_existing": translate.get("LIFETIME_SKIPPED_EXISTING", 0),
            "skipped_failed": translate.get("LIFETIME_SKIPPED_FAILED", 0),
            "processing_seconds": translate.get("LIFETIME_PROCESSING_SECONDS", 0),
        },
    }


@app.post("/webhook")
@limiter.limit("30/minute")
async def plex_webhook(request: Request, _: None = Depends(_require_webhook_key)):
    """
    Plex media server webhook receiver.
    On library.new: invalidate all recommendation caches so the next request
    regenerates with the freshly added content included in the candidate pool.

    Configure in Plex: Settings → Webhooks → Add Webhook → http://<host>:8000/webhook
    Add ?webhook_secret=<PLEXMIND_WEBHOOK_SECRET> to the Plex webhook URL.
    """
    # Defence-in-depth: Plex is always on the LAN; reject internet sources
    if request.client and not _is_lan(request.client.host):
        raise HTTPException(status_code=403, detail="Webhook only accepted from LAN")
    try:
        form = await request.form()
        payload = json.loads(form.get("payload", "{}"))
    except Exception:
        return {"status": "ignored", "reason": "bad payload"}

    event = payload.get("event", "")

    if event == "library.new":
        cache.cache_clear_all()
        recommender.clear_library_cache()
        media = payload.get("Metadata", {})
        title = media.get("title", "unknown")
        lib = media.get("librarySectionTitle", "")
        print(f"[webhook] library.new — '{title}' added to '{lib}'. All caches invalidated.")
        return {"status": "ok", "action": "cache_cleared", "title": title}

    if event == "media.rate":
        media = payload.get("Metadata", {})
        title = media.get("title", "")
        account = payload.get("Account", {})
        user_id = str(account.get("id") or "admin")
        # Plex sends the server owner as account 1 (or their plex.tv id);
        # PlexMind keeps the owner's picks and feedback under "admin".
        if user_id in ("1", str(plex_auth.saved().get("account_id") or "-")):
            user_id = "admin"
        rating_val = payload.get("rating")
        if title and rating_val is not None:
            try:
                # 3 stars and up is a like, 2 or fewer a dislike (taste.DISLIKED_RATING);
                # 2.5 stars says little either way.
                value = float(rating_val)
                if 4.0 < value < 6.0:
                    return {"status": "ok", "action": "none", "title": title}
                rating_str = "like" if value >= 6.0 else "dislike"
                cache.add_feedback(user_id, title, rating_str,
                                   note=f"Plex rating {float(rating_val):.0f}/10")
                print(f"[webhook] media.rate — '{title}' rated {rating_val}/10 by {user_id} → {rating_str}")
                return {"status": "ok", "action": "feedback_recorded", "title": title}
            except (ValueError, TypeError):
                pass

    return {"status": "ok", "event": event, "action": "none"}


@app.post("/api/migrate-playlists", dependencies=[Depends(_require_key)])
async def migrate_playlists():
    """One-time: split existing 'PlexMind Picks' into PlexMind Movies + PlexMind TV Pilot."""
    try:
        result = await asyncio.to_thread(plex_sync.migrate_picks_to_split_playlists)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Migration failed: {exc}")
    return result


@app.get("/api/trending", dependencies=[Depends(_require_key)])
async def trending(
    media_type: str = Query("all", description="all | movie | tv"),
    time_window: str = Query("week", description="day | week"),
):
    """Return TMDB trending titles (not personalised)."""
    if media_type not in ("all", "movie", "tv"):
        raise HTTPException(status_code=422, detail="media_type must be all, movie, or tv")
    if time_window not in ("day", "week"):
        raise HTTPException(status_code=422, detail="time_window must be day or week")
    try:
        items = await tmdb_client.get_trending(media_type, time_window)
    except Exception as exc:
        # httpx error text embeds the request URL, and TMDB's URL carries api_key.
        logging.getLogger(__name__).warning("TMDB trending request failed: %s", _redact_secrets(exc))
        status = exc.status_code if isinstance(exc, tmdb_client.TMDBError) else None
        detail = f"TMDB request failed (HTTP {status})" if status else "TMDB request failed"
        raise HTTPException(status_code=502, detail=detail)
    return {
        "media_type": media_type,
        "time_window": time_window,
        "results": [
            {
                "title": m.title,
                "year": m.year,
                "type": m.media_type,
                "genres": m.genres,
                "overview": m.overview,
                "vote_average": m.vote_average,
                "poster_url": m.poster_url,
            }
            for m in items
        ],
    }


# ---------------------------------------------------------------------------
# Dashboard UI (static) — disable with PLEXMIND_NO_GUI=true
# ---------------------------------------------------------------------------

import os as _os
_static_dir = _os.path.join(_os.path.dirname(__file__), "static")
_no_gui = os.getenv("PLEXMIND_NO_GUI", "").lower() in ("1", "true", "yes")
class _CheckedStaticFiles(StaticFiles):
    """Dashboard files the browser asks about before reusing its copy (a 304
    when unchanged). Without this a browser keeps a stylesheet for a share of
    its age, and an upgrade shows the new page with the old styles."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


if not _no_gui and _os.path.isdir(_static_dir):
    app.mount("/static", _CheckedStaticFiles(directory=_static_dir), name="static")

    @app.get("/", include_in_schema=False)
    async def dashboard():
        return FileResponse(_os.path.join(_static_dir, "index.html"), headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return FileResponse(_os.path.join(_static_dir, "favicon-64.png"))
else:
    @app.get("/", include_in_schema=False)
    async def api_root():
        return {"name": "PlexMind", "docs": "/docs", "health": "/health"}
