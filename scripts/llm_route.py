#!/usr/bin/env python3
"""
Where each LLM job is sent: the local llama.cpp server, or a cloud API.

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

  llm_route.py export JOB HEADER_FILE
      Print four lines for JOB: "cloud" or "local", the API base URL, the
      model, and the provider's host name. For "cloud" the Authorization
      header is written to HEADER_FILE (mode 600) for `curl -H @HEADER_FILE`,
      so the key is never on a command line.
  llm_route.py show
      Print the settings as JSON, without the key.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_API_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1017"
# Every job an LLM does, with where it goes when nothing was chosen.
# Recommendations default to cloud because a key in LLM_API_KEY meant exactly
# that before the choice existed.
DEFAULT_JOBS = {"recommendations": "cloud", "translation": "local"}
JOBS = tuple(DEFAULT_JOBS)
MAX_URL, MAX_MODEL, MAX_KEY = 300, 200, 500


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/app/data"))


def settings_path() -> Path:
    return data_dir() / "llm_cloud.json"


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
        chosen = {job: where for job, where in jobs.items() if job in JOBS and where in ("local", "cloud")}
        if chosen:
            out["jobs"] = chosen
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
    }


def route(job: str, environ=None) -> dict:
    """Where JOB goes now. The key is given only for a cloud route."""
    conf = configured(environ)
    cloud = bool(conf["api_key"]) and conf["jobs"].get(job) == "cloud"
    return {"cloud": cloud, "api_url": conf["api_url"], "model": conf["model"],
            "api_key": conf["api_key"] if cloud else "", "host": host(conf["api_url"])}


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
    jobs = update.get("jobs")
    if jobs is not None:
        if not isinstance(jobs, dict) or any(
                job not in JOBS or where not in ("local", "cloud") for job, where in jobs.items()):
            raise ValueError(f"jobs must map {', '.join(JOBS)} to local or cloud")
        kept["jobs"] = {**kept.get("jobs", {}), **jobs}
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
    where = route(job)
    if not where["cloud"]:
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
        stream.write(f"Authorization: Bearer {where['api_key']}\n")
    print(f"cloud\n{where['api_url']}\n{where['model']}\n{where['host']}")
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
