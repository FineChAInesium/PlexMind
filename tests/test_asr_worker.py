"""What the speech router's Whisper engine is asked for (asr/worker.py, asr/server.py)."""
import dataclasses
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_whisper(monkeypatch, asked):
    """worker.load_whisper() with a stand-in for the engine; ASKED collects
    what each transcription was called with."""
    @dataclasses.dataclass
    class Segment:
        start: float
        end: float
        text: str

    class WhisperModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, audio, **options):
            asked.append(options)
            return iter([Segment(0.0, 1.0, " hello")]), types.SimpleNamespace(language="ja")

    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: False)
    engine = types.ModuleType("faster_whisper")
    engine.WhisperModel = WhisperModel
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "faster_whisper", engine)
    monkeypatch.delenv("ASR_WHISPER_BEAM_SIZE", raising=False)
    spec = importlib.util.spec_from_file_location("asr_worker", ROOT / "asr" / "worker.py")
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    return worker.load_whisper()


def test_whisper_is_asked_as_the_whisper_service_asks_it(monkeypatch):
    asked = []
    run = load_whisper(monkeypatch, asked)
    result = run([0.0], {"task": "transcribe", "language": "ja", "prompt": None, "word_timestamps": False, "vad_filter": False})
    assert asked == [{"beam_size": 5, "task": "transcribe", "language": "ja"}]
    assert result["language"] == "ja" and [s["text"] for s in result["segments"]] == [" hello"]


def test_the_voice_filter_is_on_only_when_the_request_asks_for_it(monkeypatch):
    asked = []
    run = load_whisper(monkeypatch, asked)
    run([0.0], {"task": "transcribe", "language": "ja", "vad_filter": True})
    run([0.0], {"task": "transcribe", "language": "ja"})
    assert asked[0] == {"beam_size": 5, "task": "transcribe", "language": "ja", "vad_filter": True}
    assert "vad_filter" not in asked[1]


def load_qwen(monkeypatch, asked, named):
    """worker.load_qwen() with a stand-in for the model, which says it heard NAMED."""
    class Model:
        def transcribe(self, audio, language=None, return_time_stamps=False):
            asked.append({"language": language, "return_time_stamps": return_time_stamps})
            stamps = [types.SimpleNamespace(text="你", start_time=0.0, end_time=0.5)] if return_time_stamps else None
            return [types.SimpleNamespace(language=named if language is None else language, text="你好", time_stamps=stamps)]

    class Qwen3ASRModel:
        @staticmethod
        def from_pretrained(*args, **kwargs):
            return Model()

    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: False)
    torch.bfloat16 = "bfloat16"
    package = types.ModuleType("qwen_asr")
    package.Qwen3ASRModel = Qwen3ASRModel
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "qwen_asr", package)
    # The engine finds router.py beside worker.py, as it does in the image.
    monkeypatch.syspath_prepend(str(ROOT / "asr"))
    monkeypatch.delitem(sys.modules, "router", raising=False)
    spec = importlib.util.spec_from_file_location("asr_worker", ROOT / "asr" / "worker.py")
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    return worker.load_qwen()


def test_qwen_names_the_language_when_it_is_asked_which_is_spoken(monkeypatch):
    asked = []
    run = load_qwen(monkeypatch, asked, "Cantonese")
    assert run([0.0], {"detect": True}) == {"language": "yue", "named": "Cantonese"}
    # Told no language, and no times asked for: the aligner is left out.
    assert asked == [{"language": None, "return_time_stamps": False}]


def test_qwen_naming_nothing_is_no_language(monkeypatch):
    run = load_qwen(monkeypatch, [], "")
    assert run([0.0], {"detect": True}) == {"language": "", "named": ""}


def test_qwen_is_told_cantonese_for_a_cantonese_transcription(monkeypatch):
    asked = []
    run = load_qwen(monkeypatch, asked, "Chinese")
    result = run([0.0], {"task": "transcribe", "language": "yue"})
    assert asked == [{"language": "Cantonese", "return_time_stamps": True}]
    assert result["language"] == "yue" and result["words"] == [{"w": "你", "s": 0.0, "e": 0.5}]


def test_which_language_is_asked_of_the_hinted_engine_and_of_whisper_otherwise():
    server = (ROOT / "asr" / "server.py").read_text(encoding="utf-8")
    assert "hint: Optional[str] = Query(default=None)" in server
    assert "engine = router.pick_listener(hint, ROUTES)" in server
    # An engine that cannot start does not leave the question unanswered.
    named = server[server.index("def name_language("):server.index('@app.post("/detect-language")')]
    assert named.count('"detect": True') == 2 and 'ask("whisper", {"pcm": pcm, "detect": True})' in named
    assert "except router.EngineFailed" in named
    # PlexMind asks with a hint only of a router that says it takes one.
    assert '"names_language": list(router.NAMES_THE_LANGUAGE)' in server[server.index("def health("):server.index('@app.post("/asr")')]


def test_the_router_hands_the_voice_filter_to_whisper():
    server = (ROOT / "asr" / "server.py").read_text(encoding="utf-8")
    # /asr takes it as the Whisper service does and passes it on ...
    assert "vad_filter: bool = Query(default=False)" in server
    assert 'transcribe(pcm, seconds, task, language or "", initial_prompt, word_timestamps, vad_filter)' in server
    # ... to Whisper and to no other engine.
    assert server.count('"vad_filter": bool(vad_filter)') == 1
    whisper = server[server.index('ask("whisper", {"pcm": pcm, "task": task'):]
    assert '"vad_filter": bool(vad_filter)' in whisper[:300]