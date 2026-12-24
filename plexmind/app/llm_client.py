"""
LLM client for recommendations: the local llama.cpp server, or a cloud API
that speaks the same OpenAI-compatible protocol.
Handles JSON parsing, fence stripping, variable-assignment prefix removal, and retries.

The cloud API and which jobs use it are set on the dashboard (Settings, Cloud
AI) or with LLM_API_KEY, LLM_API_URL and LLM_MODEL; scripts/llm_route.py holds
the rules, and translate.sh reads the same answer there. This module sends
recommendations (recommendation_model). The Model Trial and the dashboard's
model choice (current_model) are always llama.cpp.
"""
import contextlib
import json
import logging
import os
import re
import sys
import tempfile
import time
from urllib.parse import urlsplit

import httpx

from app import llama_lifecycle

log = logging.getLogger("plexmind.llm")
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _route_module():
    """scripts/llm_route.py: /app in the image, ../scripts in a checkout."""
    try:
        import llm_route
        return llm_route
    except ImportError:
        import importlib.util
        here = Path(__file__).resolve()
        # Beside the app package (the image, started from another folder), or
        # in the checkout's scripts folder.
        candidates = (here.parents[1] / "llm_route.py", here.parents[2] / "scripts" / "llm_route.py")
        path = next((p for p in candidates if p.is_file()), candidates[-1])
        spec = importlib.util.spec_from_file_location("llm_route", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["llm_route"] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop("llm_route", None)
            raise
        return module


llm_route = _route_module()

LLAMA_CPP_URL = os.getenv("LLAMA_CPP_URL", "http://localhost:11435")
LLAMA_CPP_MODEL = (
    os.getenv("LLAMA_CPP_MODEL")
    or os.getenv("LLAMA_CPP_MODEL_ALIAS")
    or "gemma-4-12b-it-Q5_K_M"
)
# Cloud AI: an OpenAI-compatible hosted API (OpenRouter, OpenAI, Groq, ...).
# LLM_API_URL is the base URL including the version path; LLM_MODEL is the
# model asked for there. These hold the settings in effect, saved ones over
# the environment's, and are set by _apply(): refresh() brings them up to date
# after a save on the dashboard, in this process or the other one. The
# dashboard's model choice stays the llama.cpp model.
LLM_API_KEY = ""
LLM_API_URL = llm_route.DEFAULT_API_URL
LLM_MODEL = llm_route.DEFAULT_MODEL
CLOUD = False            # recommendations go to the cloud API
CLOUD_JOBS: dict = {}    # {job: True when it goes to the cloud API}
REQUEST_TIMEOUT = 180  # seconds
_log = logging.getLogger("plexmind.llm")

# Set once a cloud API has refused a request with HTTP 400 and then taken the
# same request without the sampling settings: some hosted models accept only
# their default temperature. Remembered so later requests skip the refusal.
_CLOUD_DEFAULT_SAMPLING = False
_CLOUD_CHECK: dict = {"until": 0.0, "problem": None}
_APPLIED: tuple | None = None


def _apply() -> None:
    """Take the cloud settings as they are saved now."""
    global LLM_API_KEY, LLM_API_URL, LLM_MODEL, CLOUD, CLOUD_JOBS, _APPLIED, _CLOUD_DEFAULT_SAMPLING
    seen = llm_route.stamp()
    conf = llm_route.configured()
    if (conf["api_key"], conf["api_url"], conf["model"]) != (LLM_API_KEY, LLM_API_URL, LLM_MODEL):
        # What was learned about the other provider, key or model is void.
        _CLOUD_CHECK.update(until=0.0, problem=None)
        _CLOUD_DEFAULT_SAMPLING = False
    LLM_API_KEY, LLM_API_URL, LLM_MODEL = conf["api_key"], conf["api_url"], conf["model"]
    CLOUD_JOBS = {job: bool(conf["api_key"]) and where == "cloud" for job, where in conf["jobs"].items()}
    CLOUD = CLOUD_JOBS.get("recommendations", False)
    _APPLIED = seen


_apply()


def refresh() -> None:
    """Pick up cloud settings saved since they were last read. Called where a
    piece of work starts (a batch, a dashboard request, a health check), never
    in the middle of one: a batch that started on llama.cpp holds the GPU lock
    for it and keeps its route to the end."""
    if llm_route.stamp() != _APPLIED:
        _apply()


def cloud() -> bool:
    """Whether recommendations go to the cloud API, as the settings stand now."""
    refresh()
    return CLOUD


def cloud_jobs() -> dict:
    """{job: True when it goes to the cloud API}, as the settings stand now."""
    refresh()
    return {**CLOUD_JOBS, "recommendations": CLOUD}


def where() -> dict:
    """{job: "local", "cloud" or "agent"}, as the settings stand now."""
    return llm_route.where()


def agent() -> dict:
    """The agent companion's state and its settings, for /health."""
    return {**llm_route.agent_status(), **llm_route.agent_route()}


def cloud_settings() -> dict:
    """The cloud and agent settings for the dashboard, without the key."""
    return llm_route.public()


def save_cloud_settings(update: dict) -> dict:
    """Save a change from the dashboard (ValueError on a value that cannot be
    used) and use it from now on."""
    llm_route.save(update)
    _apply()
    return cloud_settings()


def _api_base() -> str:
    """Base URL that serves /chat/completions for recommendations."""
    return LLM_API_URL if CLOUD else f"{LLAMA_CPP_URL.rstrip('/')}/v1"


def _headers() -> dict:
    return {"Authorization": f"Bearer {LLM_API_KEY}"} if CLOUD else {}


def _in_use():
    """Hold the backend up for a request: llama.cpp may be on demand; a cloud API is always up."""
    return contextlib.nullcontext() if CLOUD else llama_lifecycle.in_use()


def cloud_host() -> str:
    """The cloud API's host name, for messages and the dashboard."""
    return urlsplit(LLM_API_URL).hostname or LLM_API_URL


def _data_file(name: str) -> Path:
    return Path(os.getenv("DATA_DIR", "/app/data")) / name


def _read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w") as stream:
            json.dump(value, stream)
        os.chmod(temporary, 0o644)   # translate.sh reads this as another user
        os.replace(temporary, path)
    except OSError:
        Path(temporary).unlink(missing_ok=True)
        raise


def current_model() -> str:
    """The llama.cpp model last chosen in the dashboard, or the configured default."""
    saved = _read_json(_data_file("llm_model.json"))
    model = saved.get("model") if isinstance(saved, dict) else None
    return model if isinstance(model, str) and model else LLAMA_CPP_MODEL


def recommendation_model() -> str:
    """The model recommendations are asked of. With a cloud API that is
    LLM_MODEL: the dashboard's choice names a llama.cpp model, which the cloud
    API does not have, and translation reads that choice from the same file."""
    return LLM_MODEL if CLOUD else current_model()


def save_model(model: str) -> None:
    _write_json(_data_file("llm_model.json"), {"model": model})


async def list_models() -> dict:
    """Models llama.cpp offers. While it is on standby, the list from when it
    last ran, so opening the dashboard never has to wake the GPU."""
    seen_file = _data_file("llm_models_seen.json")
    models, live = None, False
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            # Always llama.cpp, also with a cloud API: this is the list the
            # dashboard chooses the translation model from.
            resp = await client.get(f"{LLAMA_CPP_URL.rstrip('/')}/v1/models")
            resp.raise_for_status()
        models = [{"id": m["id"], "loaded": (m.get("status") or {}).get("value") in (None, "loaded")}
                  for m in resp.json().get("data", []) if m.get("id")]
        live = True
        _write_json(seen_file, [m["id"] for m in models])
    except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError):
        models = None
    if models is None:
        seen = _read_json(seen_file)
        models = [{"id": m, "loaded": False} for m in seen] if isinstance(seen, list) else []
    current = current_model()
    ids = [m["id"] for m in models]
    if live and ids and current not in ids and current != LLAMA_CPP_MODEL:
        # The file was removed: fall back rather than fail every request.
        _log.warning("Selected model %s is no longer available; using the default.", current)
        _data_file("llm_model.json").unlink(missing_ok=True)
        current = LLAMA_CPP_MODEL
    if current not in ids:
        models.insert(0, {"id": current, "loaded": False})
    return {"current": current, "default": LLAMA_CPP_MODEL, "live": live, "models": models}
MAX_TOKENS = int(os.getenv("LLAMA_CPP_MAX_TOKENS", "768"))
MAX_RETRIES = 2


def _strip_fences(text: str) -> str:
    """Remove ```json ... ``` or ``` ... ``` fences."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _extract_json(text: str) -> str:
    """
    Pull the first valid JSON array or object out of the response,
    handling common LLM quirks:
      - markdown fences
      - thinking tags (<think>...</think>)
      - variable assignments: `result = [...]` or `json_response = {...}`
      - leading prose before the JSON
    """
    # Strip thinking blocks, which some models emit even when asked not to
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()

    text = _strip_fences(text)

    # Strip variable assignment prefix: `varname = [` or `varname = {`
    text = re.sub(r"^\s*\w+\s*=\s*", "", text).strip()

    # Try direct parse
    try:
        json.loads(text)
        return text
    except json.JSONDecodeError:
        pass

    # Find the first JSON array (greedy from first `[` to last `]`)
    start = text.find("[")
    end = text.rfind("]")

    # Handle truncated arrays — LLM ran out of tokens before closing `]`
    if start != -1 and (end == -1 or end <= start):
        # Try to close the truncated array
        truncated = text[start:]
        # Keep the complete objects: cut after the last `}` first, so a
        # `null` inside the half-written object after it is not a cut point.
        # Then try after the last `null`, for arrays written without braces.
        last_null = truncated.rfind("null")
        last_brace = truncated.rfind("}")
        cuts = [last_brace + 1 if last_brace != -1 else -1, last_null + 4 if last_null != -1 else -1]
        for cut_at in cuts:
            if cut_at <= 0:
                continue
            closed = truncated[:cut_at].rstrip(", \n\t") + "]"
            try:
                json.loads(closed)
                return closed
            except json.JSONDecodeError:
                pass
        if max(cuts) > 0:
            # Will fall through to repair logic below
            text = truncated[:max(cuts)].rstrip(", \n\t") + "]"
            end = len(text) - 1

    if start != -1 and end > start:
        candidate = text[start:end + 1]
        try:
            json.loads(candidate)
            return candidate
        except json.JSONDecodeError:
            pass

        # Repair: LLM sometimes omits {} braces around array elements.
        # Detect pattern: [ "title": ..., "poster_url": null, "title": ... ]
        inner = candidate.strip("[] \n\t")
        if '"title"' in inner and '{"title"' not in inner:
            log.info("Attempting brace repair on %d-char response", len(inner))
            # Split between objects: each starts with "title":
            # Use a regex that matches the boundary between poster_url:null and next title
            parts = re.split(r'(?:"poster_url"\s*:\s*null)\s*,?\s*(?="title")', inner)
            objects = []
            for i, part in enumerate(parts):
                part = part.strip().rstrip(",").strip()
                if i > 0:
                    # Re-add the poster_url field that was consumed by the split
                    part = '"title"' + part if not part.startswith('"title"') else part
                if i < len(parts) - 1:
                    part = part + ', "poster_url": null'
                if part:
                    obj = "{" + part + "}"
                    objects.append(obj)
            if objects:
                repaired = "[" + ", ".join(objects) + "]"
                try:
                    json.loads(repaired)
                    log.info("Brace repair succeeded — %d objects recovered", len(objects))
                    return repaired
                except json.JSONDecodeError as e:
                    log.warning("Brace repair failed: %s\nFirst 200 chars: %s", e, repaired[:200])

            # Fallback: simpler approach — split on "title" and wrap
            parts2 = re.split(r',?\s*\n\s*(?="title"\s*:)', inner)
            objects2 = []
            for part in parts2:
                part = part.strip()
                while part.endswith(","):
                    part = part[:-1].strip()
                if part:
                    objects2.append("{" + part + "}")
            if objects2:
                repaired2 = "[" + ", ".join(objects2) + "]"
                try:
                    json.loads(repaired2)
                    log.info("Fallback brace repair succeeded — %d objects", len(objects2))
                    return repaired2
                except json.JSONDecodeError as e:
                    log.warning("Fallback repair failed: %s\nFirst 200: %s", e, repaired2[:200])

    # Handle a truncated single object before falling back to retry.
    obj_start = text.find("{")
    obj_end = text.rfind("}")
    if obj_start != -1 and (obj_end == -1 or obj_end <= obj_start):
        truncated = text[obj_start:].rstrip(", \n\t")
        missing = truncated.count("{") - truncated.count("}")
        if missing > 0:
            repaired_object = truncated + ("}" * missing)
            try:
                json.loads(repaired_object)
                return repaired_object
            except json.JSONDecodeError:
                pass

    # Find the first JSON object
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start:end + 1]
        try:
            json.loads(candidate)
            return candidate
        except json.JSONDecodeError:
            pass

    return text


def _is_model_output_error(exc: httpx.HTTPStatusError) -> bool:
    """llama.cpp answers HTTP 500 when its chat parser rejects the model's output.

    That is a bad sample ("does not match the expected peg-native format"),
    not an outage, so it is resampled like unparseable JSON.
    """
    if exc.response.status_code != 500:
        return False
    try:
        message = str(exc.response.json().get("error", {}).get("message", ""))
    except (ValueError, AttributeError):
        return False
    return "peg-native" in message or "does not match the expected" in message


async def generate(prompt: str, system: str | None = None, *,
                   temperature: float = 0.2, seed: int | None = None) -> str:
    """Send a recommendation prompt to llama.cpp, or to the cloud API, and return the raw text response."""
    global _CLOUD_DEFAULT_SAMPLING
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt if CLOUD else "/no_think\n" + prompt})

    payload: dict = {"model": recommendation_model(), "messages": messages, "stream": False}
    sampling: dict = {"temperature": temperature}
    if CLOUD:
        # OpenAI's newer models reject max_tokens; other providers still expect it.
        payload["max_completion_tokens" if "api.openai.com" in LLM_API_URL else "max_tokens"] = MAX_TOKENS
        # No top_p: the provider's default applies, and some refuse it next to a temperature.
    else:
        sampling["top_p"] = 0.9
        payload["max_tokens"] = MAX_TOKENS
        # Some models think by default; models that do not ignore this setting.
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    if seed is not None:
        sampling["seed"] = seed

    async with _in_use(), httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        url = f"{_api_base()}/chat/completions"
        with_sampling = not (CLOUD and _CLOUD_DEFAULT_SAMPLING)
        resp = await client.post(url, json={**payload, **sampling} if with_sampling else payload, headers=_headers())
        if CLOUD and with_sampling and resp.status_code == 400:
            plain = await client.post(url, json=payload, headers=_headers())
            if plain.is_success:
                _CLOUD_DEFAULT_SAMPLING = True
                _log.warning("%s refused the sampling settings for %s; its defaults are used from now on.",
                             cloud_host(), LLM_MODEL)
                resp = plain
        resp.raise_for_status()
        data = resp.json()
        # A hosted model can answer with no choices, or with a null content
        # (all its tokens spent thinking): an empty reply, which is resampled.
        choices = (data.get("choices") if isinstance(data, dict) else None) or [{}]
        return (choices[0].get("message") or {}).get("content") or ""


async def generate_json(prompt: str, system: str | None = None) -> list | dict:
    """
    Generate a response and parse it as JSON.
    Retries up to MAX_RETRIES times with a stricter reminder if parsing fails.
    """
    last_error: Exception | None = None
    raw = ""

    for attempt in range(1, MAX_RETRIES + 2):
        retry_suffix = ""
        temperature, seed = 0.2, None
        if attempt > 1:
            retry_suffix = (
                '\n\nIMPORTANT: Your previous response could not be parsed as JSON. '
                'Return ONLY a raw JSON array. Each element MUST be wrapped in curly braces {}. '
                'Example: [{"title":"X","year":2024,"type":"movie","reason":"Because...","poster_url":null}]'
            )
            # Resample (new seed, warmer) instead of replaying the same reply.
            temperature, seed = round(min(0.2 + 0.1 * (attempt - 1), 0.5), 1), attempt

        try:
            raw = await generate(prompt + retry_suffix, system=system, temperature=temperature, seed=seed)
        except httpx.HTTPStatusError as exc:
            if not _is_model_output_error(exc):
                raise
            log.warning("llama.cpp could not parse the model output on attempt %d/%d; resampling.",
                        attempt, MAX_RETRIES + 1)
            last_error = exc
            continue
        extracted = _extract_json(raw)
        try:
            return json.loads(extracted)
        except json.JSONDecodeError as exc:
            last_error = exc
            continue

    raise ValueError(
        f"LLM did not return valid JSON after {MAX_RETRIES + 1} attempts.\n"
        f"Last raw response:\n{raw}"
    ) from last_error


async def health_check() -> bool:
    """Return True if llama.cpp is reachable and exposes a model endpoint.

    Always the local server, also with a cloud API: starting llama.cpp on
    demand waits on this, and translation and the Model Trial still need it.
    """
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{LLAMA_CPP_URL.rstrip('/')}/v1/models")
            resp.raise_for_status()
            models = [m.get("id", "") for m in resp.json().get("data", [])]
            return not models or current_model() in models
    except Exception:
        return False


def _lists_model(ids: set, model: str) -> bool:
    """Whether a provider's model list covers MODEL. Lists differ in form:
    some prefix every id ("models/name"), and some accept a routing suffix
    ("name:variant") that their list does not carry."""
    wanted = {model, model.split(":", 1)[0]}
    return any(i in wanted or any(i.endswith("/" + w) for w in wanted) for i in ids if isinstance(i, str))


async def check_cloud(api_url: str, api_key: str, model: str) -> str | None:
    """What is wrong with this cloud API, key and model, or None when a
    request to it should work. Asks the provider; nothing is remembered."""
    host = llm_route.host(api_url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            if host == "openrouter.ai" or host.endswith(".openrouter.ai"):
                # OpenRouter lists its models to anyone, with or without a
                # key, so the list says nothing about the key. This does.
                key = await client.get(f"{api_url}/key", headers=headers)
                if key.status_code in (401, 403):
                    return f"{host} rejected the API key (HTTP {key.status_code})"
            resp = await client.get(f"{api_url}/models", headers=headers)
    except httpx.HTTPError as exc:
        return f"{host} cannot be reached ({type(exc).__name__})"
    if resp.status_code in (401, 403):
        return f"{host} rejected the API key (HTTP {resp.status_code})"
    if resp.status_code >= 500:
        return f"{host} answered HTTP {resp.status_code}"
    if resp.status_code == 200:
        try:
            ids = {m.get("id") for m in resp.json().get("data", [])}
        except (ValueError, AttributeError, TypeError):
            ids = set()
        if ids and not _lists_model(ids, model):
            return f"{host} does not list the model {model}"
    # Not every provider has /models: any other answer still means it is there.
    return None


async def _check_cloud() -> str | None:
    return await check_cloud(LLM_API_URL, LLM_API_KEY, LLM_MODEL)


_now = time.monotonic


async def cloud_problem() -> str | None:
    """Why the cloud API cannot serve requests, or None when it can.

    The provider is asked at most every five minutes, or every half minute
    while something is wrong: the dashboard asks for /health far more often,
    and a provider's model list can be hundreds of entries.
    """
    now = _now()
    if now >= _CLOUD_CHECK["until"]:
        problem = await _check_cloud()
        _CLOUD_CHECK.update(problem=problem, until=now + (30 if problem else 300))
    return _CLOUD_CHECK["problem"]


async def recommendations_ready() -> bool:
    """Whether a recommendation request can be served: the cloud API when one is set, else llama.cpp."""
    return (await cloud_problem()) is None if CLOUD else await health_check()
