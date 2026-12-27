#!/usr/bin/env python3
"""
The speech router: answers POST /asr the way the Whisper web service PlexMind
calls does, and picks the speech model by the language of the request.

  language routed to Cohere or Qwen (ASR_ROUTES; default: router.DEFAULT_ROUTES)
      that engine transcribes, and lines.py makes subtitle lines from its words
  anything else: another language, no language (Whisper names it),
  task=translate (speech into English)
      Whisper, with the same call and the same output as the Whisper service

Each engine is a process of its own (worker.py), started when first needed
and stopped when another engine needs its GPU memory or it has been idle.
An engine keeps only its model between requests, and before one is started
beside others the card is asked what it has free.

Settings (environment):
  ASR_ROUTES                language=engine pairs, e.g. "en=cohere,zh=qwen"
  ASR_MODELS_DIR            folder with cohere-transcribe-2.0, Qwen3-ASR-1.7B,
                            Qwen3-ForcedAligner-0.6B (default /models)
  ASR_WHISPER_DIR           folder with Whisper's model file (default /whisper-cache)
  ASR_WHISPER_MODEL         Whisper model name (default turbo)
  ASR_GPU_BUDGET_GB         GPU memory the engines may hold together; default:
                            the card's memory less 1 GB, or one engine at a time
                            when the card cannot be read
  ASR_IDLE_SECONDS          stop an engine idle this long (default 600; 0: never)
  ASR_GAP_RETRY_SECONDS     listen again to a stretch this long that has speech
                            and no line (default 30; 0: off)
  ASR_QWEN_BATCH            Qwen's batch size (default 2, for a 12 GB card)
"""
from __future__ import annotations

import glob
import json
import os
import select
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import quote

import av
import numpy as np
import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import Response

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import lines  # noqa: E402
import router  # noqa: E402

RATE = 16000
PYTHONS = {"cohere": "/opt/env-cohere/bin/python", "qwen": "/opt/env-qwen/bin/python",
           "whisper": "/opt/env-whisper/bin/python"}
LOAD_TIMEOUT = float(os.getenv("ASR_LOAD_TIMEOUT_SECONDS", "900"))
REQUEST_TIMEOUT = float(os.getenv("ASR_REQUEST_TIMEOUT_SECONDS", "7200"))
GAP_SECONDS = float(os.getenv("ASR_GAP_RETRY_SECONDS", "30"))
GAP_LIMIT = 6             # stretches listened to again in one request
GAP_SPEECH = 5.0          # seconds of speech that make such a stretch worth a second listen
VAD_TIMEOUT = 600.0
VAD_LEAST = 60.0          # seconds of audio below which the voice detector is not asked
LOUD = 0.01               # a 20 ms frame louder than this (of full scale) has sound in it
OUTPUTS = ("txt", "vtt", "srt", "tsv", "json")


def log(message: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "-", message, flush=True)


# --- engines as processes ------------------------------------------------------

def engine_environment() -> dict:
    """Whisper's engine looks for the CUDA libraries on the library path; they
    are the ones PyTorch brought along."""
    env = dict(os.environ)
    found = sorted(glob.glob(os.path.join(sysconfig.get_paths()["purelib"], "nvidia", "*", "lib")))
    if found:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(found + [p for p in env.get("LD_LIBRARY_PATH", "").split(os.pathsep) if p])
    return env


class Process:
    def __init__(self, name: str):
        self.name = name
        self._buffer = b""
        self._proc = subprocess.Popen([PYTHONS[name], os.path.join(HERE, "worker.py"), name],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=engine_environment())
        self._out = self._proc.stdout.fileno()
        try:
            first = self._read(LOAD_TIMEOUT)
        except router.EngineFailed:
            self.stop()
            raise
        if not first.get("ready"):
            self.stop()
            raise router.EngineFailed(f"{name} could not start: {first.get('error') or 'no reason given'}")
        log(f"{name} is ready after {first.get('seconds')} s on {first.get('gpu') or 'the CPU'}")

    def _read(self, timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        while b"\n" not in self._buffer:
            left = deadline - time.monotonic()
            if left <= 0:
                raise router.EngineFailed(f"{self.name} gave no answer in {int(timeout)} s")
            ready, _, _ = select.select([self._out], [], [], min(left, 5.0))
            if not ready:
                if self._proc.poll() is not None:
                    raise router.EngineFailed(f"{self.name} ended (exit {self._proc.returncode})")
                continue
            chunk = os.read(self._out, 1 << 16)
            if not chunk:
                raise router.EngineFailed(f"{self.name} ended (exit {self._proc.poll()})")
            self._buffer += chunk
        line, _, self._buffer = self._buffer.partition(b"\n")
        return json.loads(line)

    def call(self, request: dict) -> dict:
        try:
            self._proc.stdin.write((json.dumps(request) + "\n").encode())
            self._proc.stdin.flush()
        except OSError as exc:
            raise router.EngineFailed(f"{self.name} ended ({type(exc).__name__})") from exc
        return self._read(REQUEST_TIMEOUT)

    def alive(self) -> bool:
        return self._proc.poll() is None

    def stop(self) -> None:
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=15)
        for pipe in (self._proc.stdin, self._proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass


def gpu_budget() -> float:
    try:
        if os.getenv("ASR_GPU_BUDGET_GB"):
            return float(os.environ["ASR_GPU_BUDGET_GB"])
    except ValueError:
        pass
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15).stdout
        return max(0.0, float(out.strip().splitlines()[0]) / 1024.0 - 1.0)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0.0


def gpu_free() -> Optional[float]:
    """GB of the card's memory that nothing holds right now; None when the
    card cannot be asked."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15).stdout
        return float(out.strip().splitlines()[0]) / 1024.0
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


ROUTES, ROUTE_NOTES = router.parse_routes(os.getenv("ASR_ROUTES"))
GPU_BUDGET = gpu_budget()
ENGINES = router.Engines(Process, budget=GPU_BUDGET, idle_seconds=float(os.getenv("ASR_IDLE_SECONDS") or "600"), log=log,
                         free=gpu_free)


# --- audio ---------------------------------------------------------------------

def decode(source: str, target: str) -> None:
    """Any audio or video file as raw 16 kHz mono 16-bit audio."""
    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    with av.open(source, mode="r") as container, open(target, "wb") as out:
        if not container.streams.audio:
            raise ValueError("The uploaded file contains no audio")
        for packet in container.demux(container.streams.audio[0]):
            try:
                frames = packet.decode()
            except av.error.InvalidDataError:
                continue                    # one bad packet is not the end of the file
            for frame in frames:
                for piece in resampler.resample(frame):
                    out.write(piece.to_ndarray().tobytes())
        for piece in resampler.resample(None):
            out.write(piece.to_ndarray().tobytes())


def save_audio(upload: UploadFile, encode: bool) -> tuple[str, float]:
    """(path of the raw audio, its length in seconds). The caller removes it."""
    folder = tempfile.gettempdir()
    raw = os.path.join(folder, f"asr-{uuid.uuid4().hex}.pcm")
    try:
        if encode:
            original = raw + ".in"
            try:
                with open(original, "wb") as out:
                    shutil.copyfileobj(upload.file, out)
                decode(original, raw)
            except (av.error.FFmpegError, ValueError) as exc:
                raise HTTPException(422, f"Failed to load audio: {getattr(exc, 'strerror', None) or exc}") from exc
            finally:
                if os.path.exists(original):
                    os.remove(original)
        else:
            with open(raw, "wb") as out:
                shutil.copyfileobj(upload.file, out)
        size = os.path.getsize(raw)
        if size < 2 or size % 2:
            raise HTTPException(422, "The uploaded file contains no audio")
        return raw, size / 2 / RATE
    except BaseException:
        if os.path.exists(raw):
            os.remove(raw)
        raise


def loud_share(pcm: str, begin: float, finish: float) -> float:
    """The share of the stretch that has sound in it."""
    data = np.fromfile(pcm, dtype=np.int16, offset=int(begin * RATE) * 2, count=int((finish - begin) * RATE))
    frame = RATE // 50
    count = len(data) // frame
    if not count:
        return 0.0
    level = np.sqrt(((data[:count * frame].astype(np.float32) / 32768.0).reshape(count, frame) ** 2).mean(axis=1))
    return float((level > LOUD).mean())


# --- a request -----------------------------------------------------------------

def ask(engine: str, request: dict) -> dict:
    answer = ENGINES.run(engine, {"id": uuid.uuid4().hex, **request})
    if not answer.get("ok"):
        raise HTTPException(500, f"{engine}: {answer.get('error') or 'failed'}")
    return answer


def voice_spans(pcm: str) -> Optional[list[tuple[float, float]]]:
    """Where a voice is heard in the audio, as (start, end) in seconds, by the
    voice detector that comes with Whisper's engine. It runs on the CPU, so it
    can be asked while another engine has the GPU. None when it cannot be
    asked."""
    try:
        done = subprocess.run([PYTHONS["whisper"], os.path.join(HERE, "vad.py"), pcm],
                              capture_output=True, text=True, timeout=VAD_TIMEOUT, env=engine_environment())
        if done.returncode == 0:
            return [(float(begin), float(finish)) for begin, finish in json.loads(done.stdout.strip().splitlines()[-1])]
        reason = ((done.stderr or "").strip().splitlines() or ["no answer"])[-1][:200]
    except (OSError, ValueError, IndexError, TypeError, subprocess.SubprocessError) as exc:
        reason = f"{type(exc).__name__}: {exc}"[:200]
    log(f"the voice detector could not be asked ({reason})")
    return None


def fill_gaps(engine: str, pcm: str, seconds: float, language: str, segments: list[dict],
              speech: Optional[list] = None) -> list[dict]:
    """Listen once more to long stretches that have speech and no line: a
    model now and then passes over a stretch of talk. SPEECH is where the
    voice detector hears a voice; without it loudness has to do, a poor judge
    (music is loud and has no words, and quiet talk is the kind a model
    passes over)."""
    if GAP_SECONDS <= 0:
        return segments
    stretches = lines.gaps(segments, seconds, GAP_SECONDS)
    if speech is None:
        spoken = [finish - begin if loud_share(pcm, begin, finish) >= 0.5 else 0.0 for begin, finish in stretches]
    else:
        spoken = [lines.heard(speech, begin, finish) for begin, finish in stretches]
    found = [(stretch, talk) for stretch, talk in zip(stretches, spoken) if talk >= GAP_SPEECH][:GAP_LIMIT]
    for (begin, finish), talk in found:
        low, high = max(0.0, begin - 0.5), min(seconds, finish + 0.5)
        part = f"{pcm}.{int(low)}.part"
        try:
            np.fromfile(pcm, dtype=np.int16, offset=int(low * RATE) * 2, count=int((high - low) * RATE)).tofile(part)
            result = ask(engine, {"pcm": part, "task": "transcribe", "language": language})["result"]
        except (HTTPException, router.EngineFailed) as exc:
            log(f"listening again to {begin:.0f}-{finish:.0f} s failed: {getattr(exc, 'detail', exc)}")
            continue
        finally:
            if os.path.exists(part):
                os.remove(part)
        there = None if speech is None else [(a - low, b - low) for a, b in speech if b > low and a < high]
        piece = lines.build_lines(result.get("text") or "", result.get("words") or [], language, high - low,
                                  speech=there)
        extra = [line for line in lines.shift(piece, low)
                 if line["start"] >= begin - 0.05 and line["end"] <= finish + 0.25]
        log(f"{begin:.0f}-{finish:.0f} s had {talk:.0f} s of speech and no line: "
            f"{len(extra)} line(s) found on a second listen")
        if extra:
            segments = lines.merge(segments, extra)
    return segments


def transcribe(pcm: str, seconds: float, task: str, language: str, prompt: Optional[str], word_timestamps: bool,
               vad_filter: bool = False) -> tuple[dict, str, dict]:
    engine = router.pick_engine(task, language, ROUTES)
    code = router.base_language(language)
    if engine != "whisper":
        try:
            answer = ask(engine, {"pcm": pcm, "task": task, "language": code})
        except router.EngineFailed as exc:
            # Its model is not there, say: the file still gets a subtitle.
            log(f"{exc}; Whisper answers instead")
            engine = "whisper"
        else:
            result = answer["result"]
            text, words = result.get("text") or "", result.get("words") or []
            segments = lines.build_lines(text, words, code, seconds)
            lost, timed = lines.unplaced(text, words, code)
            if lost > max(5, timed // 50):
                log(f"{lost} of {timed} timed words were not found in the text; their times went to the words before them")
            speech = None
            # The voice detector is asked once, and only for audio that can
            # need it: a short sample has no long gap, and its lines are not
            # shown to anyone.
            if seconds >= VAD_LEAST and (lines.has_lone(text, words, code, seconds)
                                         or (GAP_SECONDS > 0 and lines.gaps(segments, seconds, GAP_SECONDS))):
                speech = voice_spans(pcm)
                if speech is not None:
                    before = len(segments)
                    segments = lines.build_lines(text, words, code, seconds, speech=speech)
                    if len(segments) != before:
                        log(f"{before - len(segments)} lone line(s) with no voice at their moment put back with their sentence or left out")
            segments = fill_gaps(engine, pcm, seconds, code, segments, speech)
            return {"task": task, "language": code, "duration": seconds, "segments": segments}, engine, answer
    try:
        # vad_filter is Whisper's own switch, as on the Whisper service: the
        # other engines have none, and their lines are checked against the
        # voice detector above.
        answer = ask("whisper", {"pcm": pcm, "task": task, "language": code or None, "prompt": prompt or None,
                                 "word_timestamps": bool(word_timestamps), "vad_filter": bool(vad_filter)})
    except router.EngineFailed as exc:
        raise HTTPException(503, str(exc)) from exc
    result = answer["result"]
    return ({"task": task, "language": result.get("language") or code, "duration": seconds,
             "segments": result.get("segments") or [], "whisper": True}, engine, answer)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    for path in (os.getenv("HOME"), os.getenv("NUMBA_CACHE_DIR"), os.getenv("HF_HOME")):
        if path:
            os.makedirs(path, exist_ok=True)
    for note in ROUTE_NOTES:
        log(f"ASR_ROUTES: left out {note}")
    shown = ", ".join(f"{language} to {engine}" for language, engine in sorted(ROUTES.items())) or "none"
    room = f"{GPU_BUDGET:.1f} GB of GPU memory for the engines" if GPU_BUDGET > 0 else "one engine on the GPU at a time"
    log(f"speech router ready; routes: {shown}; everything else to Whisper; {room}")
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(30):
            ENGINES.stop_idle()

    threading.Thread(target=watch, daemon=True).start()
    yield
    stop.set()
    ENGINES.stop_all()


app = FastAPI(title="PlexMind speech router", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.get("/")
@app.get("/health")
def health() -> dict:
    # names_language: the engines /detect-language can hand a hinted request
    # to. PlexMind reads it to know this router takes hints at all.
    return {"status": "ok", "routes": ROUTES, "running": ENGINES.running(),
            "names_language": list(router.NAMES_THE_LANGUAGE)}


@app.post("/asr")
def asr(
    audio_file: UploadFile = File(...),  # noqa: B008
    encode: bool = Query(default=True),
    task: str = Query(default="transcribe"),
    language: Optional[str] = Query(default=None),
    initial_prompt: Optional[str] = Query(default=None),
    vad_filter: bool = Query(default=False),
    word_timestamps: bool = Query(default=False),
    output: str = Query(default="txt"),
):
    if task not in ("transcribe", "translate"):
        raise HTTPException(422, "task must be transcribe or translate")
    if output not in OUTPUTS:
        raise HTTPException(422, "output must be one of " + ", ".join(OUTPUTS))
    began = time.time()
    pcm, seconds = save_audio(audio_file, encode)
    try:
        result, engine, answer = transcribe(pcm, seconds, task, language or "", initial_prompt, word_timestamps, vad_filter)
    finally:
        if os.path.exists(pcm):
            os.remove(pcm)
    filtered = "voice filter on, " if vad_filter and result.get("whisper") else ""
    log(f"{engine}: {seconds:.0f} s of audio, task {task}, language {language or 'auto'}, {filtered}"
        f"{len(result['segments'])} line(s), output {output}, {time.time() - began:.1f} s, "
        f"GPU peak {answer.get('gpu_gb', 0)} GB" + (f", {answer['gpu_kept_gb']} GB kept" if answer.get("gpu_kept_gb") else ""))
    name = quote(audio_file.filename or "audio")
    return Response(lines.format_result(result, output), media_type=lines.MEDIA_TYPES[output],
                    headers={"Asr-Engine": engine, "Content-Disposition": f'attachment; filename="{name}.{output}"'})


def name_language(pcm: str, hint: str) -> tuple[dict, str]:
    """(what was heard, the engine that said so). Whisper is asked, unless
    the caller's HINT is a language whose own engine can name what it hears
    (router.pick_listener): that engine then, and Whisper if it cannot start."""
    engine = router.pick_listener(hint, ROUTES)
    if engine != "whisper":
        try:
            return ask(engine, {"pcm": pcm, "detect": True})["result"], engine
        except router.EngineFailed as exc:
            log(f"{exc}; Whisper names the language instead")
    return ask("whisper", {"pcm": pcm, "detect": True})["result"], "whisper"


@app.post("/detect-language")
def detect_language(
    audio_file: UploadFile = File(...),  # noqa: B008
    encode: bool = Query(default=True),
    hint: Optional[str] = Query(default=None),
):
    began = time.time()
    pcm, seconds = save_audio(audio_file, encode)
    try:
        result, engine = name_language(pcm, hint or "")
    except router.EngineFailed as exc:
        raise HTTPException(503, str(exc)) from exc
    finally:
        if os.path.exists(pcm):
            os.remove(pcm)
    code = result.get("language") or ""
    log(f"{engine}: {seconds:.0f} s of audio, which language{f' (hint {hint})' if hint else ''}: "
        f"{code or 'none named'}, {time.time() - began:.1f} s")
    # language_code is empty when the engine named none (music, silence).
    # Whisper gives a probability; Qwen names the language and gives none.
    return {"detected_language": lines.LANGUAGE_NAMES.get(code, code), "language_code": code,
            "confidence": result.get("confidence"), "engine": engine}


if __name__ == "__main__":
    uvicorn.run(app, host=os.getenv("ASR_HOST", "0.0.0.0"), port=int(os.getenv("ASR_PORT", "9000")),
                log_level=os.getenv("ASR_LOG_LEVEL", "warning"))
