"""The optional speech router (Dockerfile.asr), as the dashboard shows it:
whether PlexMind sends its speech work there, and which language goes to
which speech model.

The router decides (asr/router.py) and says what it does in its health
answer. Its container is stopped between jobs, though, so the same reading of
its ASR_ROUTES setting is kept here; tests/test_speech_router_display.py
holds the two to each other.
"""
from __future__ import annotations

import os

DEFAULT_ROUTES = ("en=cohere,zh=qwen,yue=qwen,ar=cohere,de=cohere,el=cohere,es=cohere,fr=cohere,it=cohere,"
                  "ja=cohere,ko=cohere,nl=cohere,pl=cohere,pt=cohere,vi=cohere")
DEFAULT_WHISPER_MODEL = "turbo"

SUPPORTED = {
    "cohere": {"ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh"},
    "qwen": {"zh", "en", "yue", "fr", "de", "it", "ja", "ko", "pt", "ru", "es"},
}
ALIASES = {"eng": "en", "chi": "zh", "zho": "zh", "cmn": "zh", "zh-cn": "zh", "zh-tw": "zh", "zh-hans": "zh",
           "zh-hant": "zh", "english": "en", "chinese": "zh", "mandarin": "zh", "zh-yue": "yue", "cantonese": "yue"}


def enabled(environ=None) -> bool:
    """ASR_ROUTER=1: the supervisor has put the router's address in Whisper's place."""
    value = (os.environ if environ is None else environ).get("ASR_ROUTER", "")
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def base_language(language: str | None) -> str:
    code = (language or "").strip().lower()
    if not code:
        return ""
    code = ALIASES.get(code, code)
    return ALIASES.get(code.split("-")[0], code.split("-")[0]) if "-" in code else code


def routes(spec: str | None) -> dict:
    """{language: model} as the router reads ASR_ROUTES. A pair it leaves out
    (a model it does not have, a language that model does not take) and a
    language sent back to Whisper are not in it."""
    chosen = {}
    for entry in (spec if spec is not None else DEFAULT_ROUTES).replace(";", ",").split(","):
        if entry.strip().lower() == "default":      # the default table, to change single languages of
            chosen.update(routes(None))
            continue
        language, _, engine = entry.strip().partition("=")
        language, engine = base_language(language), engine.strip().lower()
        if engine == "whisper":
            chosen.pop(language, None)
        elif language in SUPPORTED.get(engine, ()):
            chosen[language] = engine
    return chosen


def describe(container_env=None) -> dict:
    """What the router does, from its container's environment (docker inspect's
    Config.Env); with none, what it does when nothing is set."""
    spec, whisper_model = None, ""
    for item in container_env or []:
        name, _, value = str(item).partition("=")
        if name == "ASR_ROUTES":
            spec = value
        elif name == "ASR_WHISPER_MODEL":
            whisper_model = value.strip()
    return {"routes": routes(spec), "whisper_model": whisper_model or DEFAULT_WHISPER_MODEL, "running": []}


def with_answer(described: dict, answer) -> dict:
    """The same, corrected by the running router's own health answer: the
    routes it took and the models it has loaded now."""
    if not isinstance(answer, dict) or not isinstance(answer.get("routes"), dict):
        return described
    taken = {str(language): str(engine) for language, engine in answer["routes"].items() if str(engine) in SUPPORTED}
    names = (*SUPPORTED, "whisper")
    loaded = answer.get("running") if isinstance(answer.get("running"), list) else []
    return {**described, "routes": taken, "running": [str(name) for name in loaded if str(name) in names]}
