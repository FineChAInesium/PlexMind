"""
Which engine answers a request, and which engines may hold the GPU together.

Pure Python: the engines themselves are started by whoever builds an Engines
object (server.py starts one process per engine; the tests use stand-ins).
"""
from __future__ import annotations

import threading
import time

ENGINES = ("cohere", "qwen", "whisper")

# Measured on real videos: Cohere Transcribe 2 for English and (one episode)
# Japanese, Qwen3-ASR for Chinese. The other languages Cohere takes, and
# Cantonese on Qwen, go by the per-language error rates their makers
# published against Whisper (docs/CONFIGURATION.md, Speech router): each has
# the lower one. A language not named here stays with Whisper.
DEFAULT_ROUTES = ("en=cohere,zh=qwen,yue=qwen,ar=cohere,de=cohere,el=cohere,es=cohere,fr=cohere,it=cohere,"
                  "ja=cohere,ko=cohere,nl=cohere,pl=cohere,pt=cohere,vi=cohere")

# Languages each engine can be given. Qwen's list is its aligner's, because a
# subtitle needs the times.
SUPPORTED = {
    "cohere": {"ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh"},
    "qwen": {"zh", "en", "yue", "fr", "de", "it", "ja", "ko", "pt", "ru", "es"},
}
QWEN_NAMES = {"zh": "Chinese", "en": "English", "yue": "Cantonese", "fr": "French", "de": "German", "it": "Italian",
              "ja": "Japanese", "ko": "Korean", "pt": "Portuguese", "ru": "Russian", "es": "Spanish"}

ALIASES = {"eng": "en", "chi": "zh", "zho": "zh", "cmn": "zh", "zh-cn": "zh", "zh-tw": "zh", "zh-hans": "zh",
           "zh-hant": "zh", "english": "en", "chinese": "zh", "mandarin": "zh", "zh-yue": "yue", "cantonese": "yue"}

# Qwen names the language it hears when it is not told one. Its names (the
# package's SUPPORTED_LANGUAGES) and the codes PlexMind files subtitles under.
QWEN_HEARS = {
    "chinese": "zh", "english": "en", "cantonese": "yue", "arabic": "ar", "german": "de", "french": "fr",
    "spanish": "es", "portuguese": "pt", "indonesian": "id", "italian": "it", "korean": "ko", "russian": "ru",
    "thai": "th", "vietnamese": "vi", "japanese": "ja", "turkish": "tr", "hindi": "hi", "malay": "ms",
    "dutch": "nl", "swedish": "sv", "danish": "da", "finnish": "fi", "polish": "pl", "czech": "cs",
    "filipino": "tl", "persian": "fa", "greek": "el", "romanian": "ro", "hungarian": "hu", "macedonian": "mk",
}
# Engines that can say which language is spoken. Cohere must be told.
NAMES_THE_LANGUAGE = ("qwen", "whisper")

# Peak GPU memory of each engine in GB, measured on a 12 GB RTX 3060 (Qwen
# with a batch size of 2).
DEFAULT_NEEDS = {"cohere": 5.5, "qwen": 8.4, "whisper": 3.5}

# What an engine's process takes on top of that peak (its CUDA context): asked
# of the card as well before an engine is started beside others.
HEADROOM = 0.5


def out_of_memory(answer) -> bool:
    """True for an engine's answer that says the GPU ran out during the request."""
    return (isinstance(answer, dict) and answer.get("ok") is False
            and "out of memory" in str(answer.get("error") or "").lower())


def base_language(language: str | None) -> str:
    code = (language or "").strip().lower()
    if not code:
        return ""
    code = ALIASES.get(code, code)
    return ALIASES.get(code.split("-")[0], code.split("-")[0]) if "-" in code else code


def parse_routes(spec: str | None) -> tuple[dict, list[str]]:
    """({language: engine}, notes on entries that were left out). A setting
    takes the place of the whole default table; the entry "default" stands for
    that table, so "default,zh=whisper" changes one language of it."""
    routes, notes = {}, []
    for entry in (spec if spec is not None else DEFAULT_ROUTES).replace(";", ",").split(","):
        entry = entry.strip()
        if not entry:
            continue
        if entry.lower() == "default":
            routes.update(parse_routes(None)[0])
            continue
        language, _, engine = entry.partition("=")
        language, engine = base_language(language), engine.strip().lower()
        if engine == "whisper":
            routes.pop(language, None)
        elif engine not in SUPPORTED:
            notes.append(f"{entry}: no engine of that name")
        elif language not in SUPPORTED[engine]:
            notes.append(f"{entry}: {engine} does not take that language")
        else:
            routes[language] = engine
    return routes, notes


def pick_engine(task: str | None, language: str | None, routes: dict) -> str:
    """Whisper unless the request is a transcription in a routed language:
    only Whisper translates speech into English or names the language."""
    if (task or "transcribe") != "transcribe":
        return "whisper"
    return routes.get(base_language(language), "whisper")


def heard_by_qwen(named: str | None) -> str:
    """The code for what Qwen says it heard: "Cantonese" is yue. It names
    more than one for audio it took in parts ("Chinese,English"): the one it
    named most, the first of them when there is no most. "" when it named
    none (silence, music) or one PlexMind has no code for."""
    counts: dict = {}
    for name in str(named or "").split(","):
        code = QWEN_HEARS.get(name.strip().lower())
        if code:
            counts[code] = counts.get(code, 0) + 1
    return max(counts, key=counts.get) if counts else ""


def pick_listener(hint: str | None, routes: dict) -> str:
    """The engine that is asked which language is spoken. Whisper, unless the
    caller already knows roughly (HINT, a language) and the engine that
    writes that language down can name it too: the question then needs no
    other model than the one the answer is for. Which Chinese is spoken,
    Mandarin or Cantonese, is asked this way of the engine for Chinese."""
    engine = routes.get(base_language(hint), "whisper") if hint else "whisper"
    return engine if engine in NAMES_THE_LANGUAGE else "whisper"


class EngineFailed(RuntimeError):
    """The engine could not be started, or stopped answering."""


class Engines:
    """The running engines. One request at a time; an engine is started when
    first asked for, and others are stopped first when the GPU cannot hold
    them together.

    The sums are made with each engine's measured peak. An engine can hold
    more than that (Cohere sat on 7.5 GB, against 5.5), and other programs
    use the card too (a Plex transcode, for one). So the card is asked too
    before a start; an engine that still cannot start beside the
    others gets the card to itself and one more try; and so does a request
    that runs out of memory beside them."""

    def __init__(self, start, needs: dict | None = None, budget: float = 0.0, idle_seconds: float = 600.0,
                 clock=time.monotonic, log=print, free=None):
        self._start = start              # start(name) -> object with call(request), alive(), stop()
        self._needs = {**DEFAULT_NEEDS, **(needs or {})}
        self._budget = budget            # GB; 0 or less: one engine at a time
        self._idle = idle_seconds
        self._clock = clock
        self._log = log
        self._free = free                # free() -> GB the card has free right now, or None when it cannot be asked
        self._lock = threading.Lock()
        self._workers: dict = {}
        self._used: dict = {}

    def _drop(self, name: str, why: str) -> None:
        worker = self._workers.pop(name, None)
        self._used.pop(name, None)
        if worker is not None:
            self._log(f"stopping {name}: {why}")
            try:
                worker.stop()
            except Exception as exc:     # a worker that will not stop must not hold the next request
                self._log(f"{name} did not stop cleanly: {exc}")

    def _make_room(self, name: str) -> None:
        for other in [n for n, w in self._workers.items() if not w.alive()]:
            self._drop(other, "it had ended")
        others = sorted(self._workers, key=lambda n: self._used.get(n, 0.0))
        while others and (self._budget <= 0
                          or sum(self._needs[o] for o in others) + self._needs[name] > self._budget):
            self._drop(others.pop(0), f"the GPU cannot hold it together with {name}")
        # The sums say there is room. Does the card?
        wanted = self._needs[name] + HEADROOM
        while others and self._free is not None:
            free = self._free()
            if free is None or free >= wanted:
                break
            self._drop(others.pop(0), f"the GPU has {free:.1f} GB free and {name} needs {wanted:.1f}")

    def _ready(self, name: str):
        worker = self._workers.get(name)
        if worker is not None and worker.alive():
            return worker
        if worker is not None:
            self._drop(name, "it had ended")
        self._make_room(name)
        self._log(f"starting {name}")
        try:
            worker = self._start(name)
        except EngineFailed as exc:
            self._log(f"{name} did not start: {exc}")
            if not self._workers:
                raise                    # it had the card to itself: not tried twice
            # Beside other engines the likeliest reason is room, whatever the
            # sums and the card said. Without this a language that needs this
            # engine got no answer for as long as the others stayed loaded.
            for other in list(self._workers):
                self._drop(other, f"{name} could not start beside it")
            self._log(f"starting {name} once more, with the GPU to itself")
            try:
                worker = self._start(name)
            except EngineFailed as again:
                self._log(f"{name} did not start: {again}")
                raise
        self._workers[name] = worker
        return worker

    def _call(self, name: str, worker, request: dict) -> dict:
        answer = worker.call(request)
        if out_of_memory(answer) and len(self._workers) > 1:
            for other in [n for n in self._workers if n != name]:
                self._drop(other, f"{name} ran out of GPU memory beside it")
            answer = worker.call(request)
        return answer

    def run(self, name: str, request: dict) -> dict:
        if name not in ENGINES:
            raise EngineFailed(f"no engine named {name}")
        with self._lock:
            worker = self._ready(name)
            try:
                answer = self._call(name, worker, request)
            except EngineFailed as first:
                # An engine that died mid-request gets one fresh start.
                self._drop(name, f"it failed ({first})")
                worker = self._ready(name)
                try:
                    answer = self._call(name, worker, request)
                except EngineFailed as second:
                    self._drop(name, f"it failed again ({second})")
                    raise
            self._used[name] = self._clock()
            return answer

    def stop_idle(self) -> list[str]:
        if self._idle <= 0 or not self._lock.acquire(blocking=False):
            return []                    # busy: nothing is idle
        try:
            now = self._clock()
            idle = [n for n in self._workers if now - self._used.get(n, now) >= self._idle]
            for name in idle:
                self._drop(name, f"idle for {int(self._idle)} s")
            return idle
        finally:
            self._lock.release()

    def stop_all(self) -> None:
        with self._lock:
            for name in list(self._workers):
                self._drop(name, "the router is stopping")

    def running(self) -> list[str]:
        return sorted(self._workers)
