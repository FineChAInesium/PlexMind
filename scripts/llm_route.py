#!/usr/bin/env python3
"""
Where each LLM job is sent: the local llama.cpp server, a cloud API, or (for
translation) an agent that takes a whole subtitle file as one task.

The cloud API is any provider with an OpenAI-compatible chat API. It is set on
the dashboard (Settings, Cloud AI), which saves DATA_DIR/llm_cloud.json, or
with LLM_API_KEY, LLM_API_URL and LLM_MODEL. A saved value wins over the
environment. Each kind of job is then sent to the cloud API or kept on
llama.cpp:

  recommendations   cloud once a key is set, unless switched to local
  translation       local, unless switched to cloud

A job set to cloud with no key stays on llama.cpp. The dashboard
(app/llm_client.py) and translate.sh both read the answer here, so they
cannot disagree.

The agent is Google's Antigravity CLI in a companion container
(scripts/agent_runner.py), signed in by the server's owner. PlexMind never
sees that sign-in: it writes task folders under DATA_DIR/agent and reads the
companion's status.json there. Only translation can go to it: an agent is
given a file to work on, not one request per line.

  llm_route.py export JOB HEADER_FILE
      Print four lines for JOB: "cloud", "agent" or "local", the API base
      URL, the model, and the provider's host name. For "cloud" the
      Authorization header is written to HEADER_FILE (mode 600) for
      `curl -H @HEADER_FILE`, so the key is never on a command line. For
      "agent" the address is empty, the model is the agent's (empty for
      the CLI's own default), and a fifth line says which older translations
      it makes again: "off", "next_up" or "all".
  llm_route.py show
      Print the settings as JSON, without the key.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_API_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1017"
# Every job an LLM does, with where it goes when nothing was chosen.
# Recommendations default to cloud because a key in LLM_API_KEY meant exactly
# that before the choice existed.
DEFAULT_JOBS = {"recommendations": "cloud", "translation": "local"}
JOBS = tuple(DEFAULT_JOBS)
# Where each job may go. The agent works on whole files, which only translation has.
WHERE = {"recommendations": ("local", "cloud"), "translation": ("local", "cloud", "agent")}
MAX_URL, MAX_MODEL, MAX_KEY = 300, 200, 500
# A model name is handed to the agent's command line: plain characters only.
AGENT_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# The agent stops before its allowance falls under this share, so translation
# cannot use up what its owner needs for their own work.
DEFAULT_AGENT_RESERVE = 25
# Which translations the local model made earlier the agent makes again
# (scripts/translation_redo.py): none, those of the episodes people are about
# to watch, or all of them, most wanted first.
AGENT_REDO = ("off", "next_up", "all")
# The companion rewrites status.json several times a minute; older than this, it is gone.
AGENT_FRESH_SECONDS = 150


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/app/data"))


def settings_path() -> Path:
    return data_dir() / "llm_cloud.json"


def agent_dir() -> Path:
    """Shared with the agent's container: its status file and the task folders."""
    return data_dir() / "agent"


def _text(value, limit: int) -> str:
    """A short printable string from a file another container wrote."""
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isprintable())[:limit]


def agent_status(now: float | None = None) -> dict:
    """What the agent's container last said about itself, read as data: the
    file is written outside PlexMind. "present" means it is running now,
    "ready" that it can take a task (its CLI is installed and signed in)."""
    empty = {"present": False, "ready": False, "signed_in": False, "cli": "", "state": "", "note": "",
             "task": "", "models": [], "allowance": [], "updated": 0}
    try:
        path = agent_dir() / "status.json"
        if path.stat().st_size > 200_000:
            return empty
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(raw, dict):
        return empty
    updated = raw.get("updated")
    updated = int(updated) if isinstance(updated, (int, float)) and not isinstance(updated, bool) else 0
    now = time.time() if now is None else now
    present = 0 <= now - updated <= AGENT_FRESH_SECONDS
    models = []
    for item in raw.get("models") if isinstance(raw.get("models"), list) else []:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and AGENT_MODEL.fullmatch(item["id"]):
            models.append({"id": item["id"], "name": _text(item.get("name"), 80) or item["id"]})
    allowance = []
    for item in raw.get("allowance") if isinstance(raw.get("allowance"), list) else []:
        left = item.get("remaining_pct") if isinstance(item, dict) else None
        if isinstance(left, (int, float)) and not isinstance(left, bool) and 0 <= left <= 100:
            allowance.append({"group": _text(item.get("group"), 60), "window": _text(item.get("window"), 20),
                              "remaining_pct": int(left), "resets": _text(item.get("resets"), 40)})
    signed_in = raw.get("signed_in") is True
    cli = _text(raw.get("cli"), 40)
    state = _text(raw.get("state"), 20)
    return {"present": present, "signed_in": signed_in, "cli": cli,
            "ready": present and signed_in and bool(cli) and state not in ("setup", "stopped"),
            "state": state, "note": _text(raw.get("note"), 300),
            "task": _text(raw.get("task"), 100), "models": models[:60], "allowance": allowance[:12],
            "updated": updated}


def stamp() -> tuple | None:
    """Changes whenever the saved settings do; None when there are none."""
    try:
        stat = settings_path().stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def host(url: str) -> str:
    """The provider's host name, for messages and the dashboard."""
    try:
        return urlsplit(url).hostname or url
    except ValueError:
        return url


def _clean_url(value: str) -> str:
    url = value.strip().rstrip("/")
    # People paste the full endpoint; the base is what every request builds on.
    if url.endswith("/chat/completions"):
        url = url[: -len("/chat/completions")].rstrip("/")
    return url


def _url_problem(url: str) -> str | None:
    if len(url) > MAX_URL or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return "The API address is too long or has spaces in it"
    try:
        parts = urlsplit(url)
        port = parts.port  # noqa: F841 - raises on a port that is not a number
    except ValueError:
        return "The API address is not a valid URL"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "The API address must start with http:// or https:// and name a host"
    if parts.username or parts.password:
        return "The API address must not carry a user name or password; the key goes in its own field"
    if parts.query or parts.fragment:
        return "The API address must not carry a query or fragment"
    return None


def _key_problem(key: str) -> str | None:
    # The key travels in an HTTP header: anything but plain visible characters
    # could end the header and start another.
    if len(key) > MAX_KEY or any(not 0x21 <= ord(ch) <= 0x7E for ch in key):
        return "The API key must be plain letters, digits and punctuation, without spaces"
    return None


def _model_problem(model: str) -> str | None:
    if len(model) > MAX_MODEL or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in model):
        return "The model name is too long or has control characters in it"
    return None


def _agent_model_problem(model: str) -> str | None:
    if not AGENT_MODEL.fullmatch(model):
        return "The agent's model must be one of the names its CLI lists, such as gemini-4-hydrogen-medium"
    return None


def _reserve(value) -> int | None:
    """A share of the allowance to leave alone, or None when it is not one."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 95:
        return None
    return value


def _jobs_problem(jobs) -> str | None:
    if not isinstance(jobs, dict) or any(job not in JOBS or where not in WHERE[job] for job, where in jobs.items()):
        return "jobs must map " + " and ".join(f"{job} to {' or '.join(WHERE[job])}" for job in JOBS)
    return None


def saved() -> dict:
    """What the dashboard saved, checked again as it is read: a hand-edited
    or damaged file must not put a line break into a header or a job on a
    route that does not exist. Anything unusable is left out."""
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    url = raw.get("api_url")
    if isinstance(url, str) and url.strip() and not _url_problem(_clean_url(url)):
        out["api_url"] = _clean_url(url)
    model = raw.get("model")
    if isinstance(model, str) and model.strip() and not _model_problem(model.strip()):
        out["model"] = model.strip()
    key = raw.get("api_key")
    if isinstance(key, str) and key.strip() and not _key_problem(key.strip()):
        out["api_key"] = key.strip()
    jobs = raw.get("jobs")
    if isinstance(jobs, dict):
        chosen = {job: where for job, where in jobs.items() if job in JOBS and where in WHERE[job]}
        if chosen:
            out["jobs"] = chosen
    agent_model = raw.get("agent_model")
    if isinstance(agent_model, str) and AGENT_MODEL.fullmatch(agent_model.strip()):
        out["agent_model"] = agent_model.strip()
    if _reserve(raw.get("agent_reserve_pct")) is not None:
        out["agent_reserve_pct"] = raw["agent_reserve_pct"]
    redo = raw.get("agent_redo")
    if isinstance(redo, str) and redo in AGENT_REDO and redo != "off":
        out["agent_redo"] = redo
    return out


def configured(environ=None) -> dict:
    """The cloud API in effect: saved settings over the environment over the
    defaults. "key_source" says where the key came from ("settings",
    "environment" or "")."""
    return _in_effect(saved(), os.environ if environ is None else environ)


def preview(update: dict, environ=None) -> dict:
    """configured() as it would be with UPDATE saved; nothing is written.
    Raises ValueError like save()."""
    environ = os.environ if environ is None else environ
    return _in_effect(_merged(update, environ), environ)


def _in_effect(kept: dict, environ) -> dict:
    env_key = (environ.get("LLM_API_KEY") or "").strip()
    if _key_problem(env_key):
        env_key = ""
    env_url = _clean_url(environ.get("LLM_API_URL") or "")
    if not env_url or _url_problem(env_url):
        env_url = DEFAULT_API_URL
    url = kept.get("api_url") or env_url
    # The server's key is for the server's address. With another provider's
    # address saved it is not used, whatever else was saved or removed.
    if _origin(url) != _origin(env_url):
        env_key = ""
    key = kept.get("api_key") or env_key
    return {
        "api_url": url,
        "model": kept.get("model") or (environ.get("LLM_MODEL") or "").strip() or DEFAULT_MODEL,
        "api_key": key,
        "key_source": "settings" if kept.get("api_key") else "environment" if env_key else "",
        "jobs": {**DEFAULT_JOBS, **kept.get("jobs", {})},
        "agent_model": kept.get("agent_model", ""),
        "agent_reserve_pct": kept.get("agent_reserve_pct", DEFAULT_AGENT_RESERVE),
        "agent_redo": kept.get("agent_redo", "off"),
    }


def _where(conf: dict) -> dict:
    """{job: "local", "cloud" or "agent"} as it takes effect: cloud needs a
    key. A job set to the agent stays there when the agent is away; the run
    then stops and says so, rather than start llama.cpp unasked."""
    return {job: "agent" if conf["jobs"].get(job) == "agent"
            else "cloud" if conf["api_key"] and conf["jobs"].get(job) == "cloud" else "local" for job in JOBS}


def route(job: str, environ=None) -> dict:
    """Where JOB goes now. The key is given only for a cloud route."""
    conf = configured(environ)
    cloud = bool(conf["api_key"]) and conf["jobs"].get(job) == "cloud"
    return {"cloud": cloud, "api_url": conf["api_url"], "model": conf["model"],
            "api_key": conf["api_key"] if cloud else "", "host": host(conf["api_url"])}


def where(environ=None) -> dict:
    """{job: "local", "cloud" or "agent"} for every job."""
    return _where(configured(environ))


def agent_route(environ=None) -> dict:
    """The agent's own settings: its model ("" for the CLI's default), the
    share of its allowance it leaves alone, and which older translations it
    makes again."""
    conf = configured(environ)
    return {"model": conf["agent_model"], "reserve_pct": conf["agent_reserve_pct"], "redo": conf["agent_redo"]}


def routes(environ=None) -> dict:
    """{job: True when it goes to the cloud API} for every job."""
    conf = configured(environ)
    return {job: bool(conf["api_key"]) and conf["jobs"].get(job) == "cloud" for job in JOBS}


def public(environ=None) -> dict:
    """The settings as the dashboard may show them: never the key itself,
    only whether there is one, where it came from and how it ends."""
    conf = configured(environ)
    key = conf["api_key"]
    return {
        "api_url": conf["api_url"],
        "host": host(conf["api_url"]),
        "model": conf["model"],
        "key_set": bool(key),
        "key_source": conf["key_source"],
        # Enough to tell two keys apart, and nothing for a short one.
        "key_hint": key[-4:] if len(key) >= 16 else "",
        "jobs": conf["jobs"],
        "cloud_jobs": {job: bool(key) and conf["jobs"].get(job) == "cloud" for job in JOBS},
        "where": _where(conf),
        "agent": {**agent_status(), "model": conf["agent_model"], "reserve_pct": conf["agent_reserve_pct"],
                  "redo": conf["agent_redo"]},
    }


def _merged(update: dict, environ) -> dict:
    """The saved settings with UPDATE applied. A setting that is absent or
    None stays as it is; "" removes the saved value, which puts the
    environment's (or the default) back in charge. Raises ValueError, with a
    sentence for the user, on a value that cannot be used."""
    kept = saved()
    before = _in_effect(kept, environ)
    for name, clean, problem in (("api_url", _clean_url, _url_problem),
                                 ("model", str.strip, _model_problem),
                                 ("api_key", str.strip, _key_problem)):
        value = update.get(name)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"{name} must be text")
        value = clean(value)
        if not value:
            kept.pop(name, None)
            continue
        wrong = problem(value)
        if wrong:
            raise ValueError(wrong)
        kept[name] = value
    agent_model = update.get("agent_model")
    if agent_model is not None:
        if not isinstance(agent_model, str):
            raise ValueError("agent_model must be text")
        agent_model = agent_model.strip()
        if not agent_model:
            kept.pop("agent_model", None)
        elif _agent_model_problem(agent_model):
            raise ValueError(_agent_model_problem(agent_model))
        else:
            kept["agent_model"] = agent_model
    reserve = update.get("agent_reserve_pct")
    if reserve is not None:
        if _reserve(reserve) is None:
            raise ValueError("The share of the allowance to leave alone must be a whole number from 0 to 95")
        kept["agent_reserve_pct"] = reserve
    redo = update.get("agent_redo")
    if redo is not None:
        if not isinstance(redo, str) or redo not in AGENT_REDO:
            raise ValueError("agent_redo must be one of: " + ", ".join(AGENT_REDO))
        if redo == "off":
            kept.pop("agent_redo", None)
        else:
            kept["agent_redo"] = redo
    jobs = update.get("jobs")
    if jobs is not None:
        if _jobs_problem(jobs):
            raise ValueError(_jobs_problem(jobs))
        newly_agent = [job for job, to in jobs.items() if to == "agent" and before["jobs"].get(job) != "agent"]
        kept["jobs"] = {**kept.get("jobs", {}), **jobs}
        if newly_agent and not agent_status()["ready"]:
            raise ValueError("No signed-in agent was found. Start the PlexMind agent container and sign in to its "
                             "CLI first (docs/CONFIGURATION.md, Agent)")
    after = _in_effect(kept, environ)
    # A key belongs to the provider it was entered for. Without this, changing
    # only the address would hand the key already here to whoever runs the new
    # one, and anyone who got into the dashboard could collect it that way.
    # (_in_effect keeps the server's own key to the server's address.)
    typed_key = isinstance(update.get("api_key"), str) and update["api_key"].strip()
    if not typed_key and _origin(after["api_url"]) != _origin(before["api_url"]):
        saved_key_would_move = bool(kept.get("api_key"))
        left_without_one = bool(before["api_key"]) and not after["api_key"] and update.get("api_key") is None
        if saved_key_would_move or left_without_one:
            raise ValueError(f"The API address now names {host(after['api_url'])}: enter the API key for it as well")
    if jobs is not None and "cloud" in jobs.values() and not after["api_key"]:
        raise ValueError("Add an API key before sending a job to the cloud API")
    return kept


def _origin(url: str) -> tuple:
    """Scheme, host and port: what a key is tied to."""
    parts = urlsplit(url)
    return (parts.scheme, (parts.hostname or "").lower(), parts.port or {"http": 80, "https": 443}.get(parts.scheme))


def save(update: dict, environ=None) -> dict:
    """Merge UPDATE into the saved settings (see _merged) and return public()."""
    environ = os.environ if environ is None else environ
    kept = _merged(update, environ)
    path = settings_path()
    if not kept:
        path.unlink(missing_ok=True)
        return public(environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp makes the file readable by its owner only, and it stays that
    # way: it holds the key. The scripts read it as root.
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(kept, stream)
        os.replace(temporary, path)
    except OSError:
        Path(temporary).unlink(missing_ok=True)
        raise
    return public(environ)


def _export(job: str, header_file: str) -> int:
    if job not in JOBS:
        print(f"Unknown job {job}; one of: {', '.join(JOBS)}", file=sys.stderr)
        return 2
    if where().get(job) == "agent":
        agent = agent_route()
        print(f"agent\n\n{agent['model']}\nthe agent\n{agent['redo']}")
        return 0
    where_to = route(job)
    if not where_to["cloud"]:
        print("local\n\n\n")
        return 0
    # Never through a link: /tmp is shared, and this runs as root.
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        handle = os.open(header_file, flags, 0o600)
    except OSError as exc:
        print(f"Cannot write {header_file}: {exc}", file=sys.stderr)
        return 1
    with os.fdopen(handle, "w", encoding="ascii") as stream:
        if hasattr(os, "fchmod"):
            os.fchmod(stream.fileno(), 0o600)  # it may have existed with other permissions
        stream.write(f"Authorization: Bearer {where_to['api_key']}\n")
    print(f"cloud\n{where_to['api_url']}\n{where_to['model']}\n{where_to['host']}")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "export":
        return _export(argv[2], argv[3])
    if len(argv) == 2 and argv[1] == "show":
        print(json.dumps(public()))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
