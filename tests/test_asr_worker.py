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


def test_the_router_hands_the_voice_filter_to_whisper():
    server = (ROOT / "asr" / "server.py").read_text(encoding="utf-8")
    # /asr takes it as the Whisper service does and passes it on ...
    assert "vad_filter: bool = Query(default=False)" in server
    assert 'transcribe(pcm, seconds, task, language or "", initial_prompt, word_timestamps, vad_filter)' in server
    # ... to Whisper and to no other engine.
    assert server.count('"vad_filter": bool(vad_filter)') == 1
    whisper = server[server.index('ask("whisper", {"pcm": pcm, "task": task'):]
    assert '"vad_filter": bool(vad_filter)' in whisper[:300]