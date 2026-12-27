#!/usr/bin/env python3
"""
One speech engine in a process of its own, so that stopping the process gives
its GPU memory back and each engine can have the libraries it needs.

usage: worker.py cohere|qwen|whisper

Speaks one JSON object per line on its standard output: {"ready": true} once
the model is loaded, then one answer for each request read from standard input.

  request  {"id", "pcm", "task", "language", "prompt", "word_timestamps", "vad_filter", "detect"}
           pcm: a file of raw 16 kHz mono 16-bit audio
           prompt, word_timestamps, vad_filter: Whisper only
           detect: which language is spoken (Whisper, Qwen); the result is
           then {"language"} with Whisper's "confidence" or what Qwen "named"
  answer   {"id", "ok": true, "result": {...}, "seconds", "gpu_gb", "gpu_kept_gb"}
           or {"id", "ok": false, "error", "gpu_kept_gb"}
           gpu_gb: the request's peak; gpu_kept_gb: what the engine still
           holds once it has answered (nothing spare is kept between requests)

  result   whisper: {"language", "segments"}   (Whisper's own lines)
           cohere, qwen: {"language", "text", "words": [{"w", "s", "e"}]}
"""
from __future__ import annotations

import gc
import json
import os
import sys
import time

RATE = 16000


def pieces(audio, seconds: float, search: float = 20.0) -> list[tuple[int, int]]:
    """(from, to) sample positions that cut AUDIO into stretches of about
    SECONDS, each cut where the last SEARCH seconds of the stretch are quietest,
    so that no word is cut in two."""
    import numpy as np

    size, look, frame = int(seconds * RATE), int(search * RATE), RATE // 10
    out, at = [], 0
    while len(audio) - at > size + look:
        low = at + size - look
        window = audio[low:at + size]
        count = len(window) // frame
        energy = (window[:count * frame].reshape(count, frame) ** 2).mean(axis=1)
        quietest = int(np.argmin(np.convolve(energy, np.ones(3) / 3.0, mode="same")))
        cut = low + quietest * frame + frame // 2
        out.append((at, cut))
        at = cut
    out.append((at, len(audio)))
    return out


def load_whisper():
    import dataclasses

    import torch
    from faster_whisper import WhisperModel

    # The engine, model and settings of the Whisper web service's defaults, so
    # a request left with Whisper gets the answer it got from that service.
    model = WhisperModel(os.getenv("ASR_WHISPER_MODEL", "turbo"),
                         device="cuda" if torch.cuda.is_available() else "cpu",
                         compute_type=os.getenv("ASR_WHISPER_QUANTIZATION")
                         or ("float32" if torch.cuda.is_available() else "int8"),
                         download_root=os.getenv("ASR_WHISPER_DIR", "/whisper-cache"), local_files_only=True)
    beam = int(os.getenv("ASR_WHISPER_BEAM_SIZE", "5"))

    def run(audio, request):
        if request.get("detect"):
            code, confidence, _ = model.detect_language(audio)
            return {"language": code, "confidence": float(confidence)}
        options = {"task": request.get("task") or "transcribe"}
        if request.get("language"):
            options["language"] = request["language"]
        if request.get("prompt"):
            options["initial_prompt"] = request["prompt"]
        if request.get("word_timestamps"):
            options["word_timestamps"] = True
        if request.get("vad_filter"):
            # The engine's own voice filter, as the Whisper service switches it
            # on: Whisper is not given the stretches without a voice. PlexMind
            # asks for it when the first answer is one line over and over
            # (music where the file begins, and a made-up line for it that
            # Whisper then repeats to the end).
            options["vad_filter"] = True
        found, info = model.transcribe(audio, beam_size=beam, **options)
        segments = [dataclasses.asdict(segment) for segment in found]
        return {"language": options.get("language") or info.language, "segments": segments}

    return run


def load_cohere():
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    path = os.getenv("ASR_COHERE_MODEL") or os.path.join(os.getenv("ASR_MODELS_DIR", "/models"), "cohere-transcribe-2.0")
    processor = AutoProcessor.from_pretrained(path)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(path, device_map="cuda:0" if torch.cuda.is_available() else "cpu")
    stretch = float(os.getenv("ASR_COHERE_PIECE_SECONDS", "300"))

    def run(audio, request):
        language = request["language"]
        texts, words = [], []
        # About five minutes at a time; the processor cuts each further at quiet points.
        for begin, finish in pieces(audio, stretch):
            offset = begin / RATE
            inputs = processor.apply_transcription_request(audio[begin:finish], language=language)
            inputs = inputs.to(model.device, dtype=model.dtype)
            with torch.inference_mode():
                out = model.generate(**inputs, return_alignment_logits=True)
            decoded = processor.decode(out.sequences, skip_special_tokens=True)
            timed = processor.align_word_timestamps(decoded, out.alignment_logits, inputs["attention_mask"],
                                                    language=language, audio_chunk_index=inputs["audio_chunk_index"])
            for one in timed:
                for chunk in one["chunks"]:
                    start, end = chunk["timestamp"]
                    if start is None:
                        continue
                    words.append({"w": chunk["text"], "s": start + offset, "e": (end if end is not None else start) + offset})
            texts.append(" ".join(decoded) if isinstance(decoded, (list, tuple)) else str(decoded))
        return {"language": language, "text": " ".join(t.strip() for t in texts if t.strip()), "words": words}

    return run


def load_qwen():
    import torch
    from qwen_asr import Qwen3ASRModel

    import router

    folder = os.getenv("ASR_MODELS_DIR", "/models")
    names = {"zh": "Chinese", "en": "English", "yue": "Cantonese", "fr": "French", "de": "German", "it": "Italian",
             "ja": "Japanese", "ko": "Korean", "pt": "Portuguese", "ru": "Russian", "es": "Spanish"}
    model = Qwen3ASRModel.from_pretrained(
        os.getenv("ASR_QWEN_MODEL") or os.path.join(folder, "Qwen3-ASR-1.7B"),
        dtype=torch.bfloat16, device_map="cuda:0",
        # 2 keeps the peak inside a 12 GB card; 8 took 17 GB.
        max_inference_batch_size=int(os.getenv("ASR_QWEN_BATCH", "2")), max_new_tokens=2048,
        forced_aligner=os.getenv("ASR_QWEN_ALIGNER") or os.path.join(folder, "Qwen3-ForcedAligner-0.6B"),
        forced_aligner_kwargs=dict(dtype=torch.bfloat16, device_map="cuda:0"))

    def run(audio, request):
        if request.get("detect"):
            # Told no language, the model names the one it hears before it
            # writes the words. No times are asked for: the aligner stays out.
            answer = model.transcribe(audio=(audio, RATE), language=None)[0]
            return {"language": router.heard_by_qwen(answer.language), "named": answer.language or ""}
        language = request["language"]
        # The package cuts long audio itself and runs the aligner on each part.
        answer = model.transcribe(audio=(audio, RATE), language=names[language], return_time_stamps=True)[0]
        stamps = getattr(answer.time_stamps, "items", answer.time_stamps) or []
        words = [{"w": item.text, "s": float(item.start_time), "e": float(item.end_time)} for item in stamps]
        return {"language": language, "text": answer.text or "", "words": words}

    return run


LOADERS = {"whisper": load_whisper, "cohere": load_cohere, "qwen": load_qwen}


def give_back(torch) -> float:
    """Hand the GPU memory PyTorch keeps for the next request back to the card;
    returns the GB still held (the model itself). PyTorch never gives that
    spare memory back by itself: Cohere needs 5.5 GB at its peak and sat on
    7.5 GB after a request, which left Whisper room to start beside it only
    while nothing else used the card."""
    if not torch.cuda.is_available():
        return 0.0
    gc.collect()
    torch.cuda.empty_cache()
    return round(torch.cuda.memory_reserved() / 2 ** 30, 2)


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in LOADERS:
        print(__doc__, file=sys.stderr)
        return 2
    name = sys.argv[1]
    # The answers go out on the real standard output; anything a library
    # prints goes to the log instead of into the middle of an answer.
    channel = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    def say(message: dict) -> None:
        channel.write(json.dumps(message, ensure_ascii=False) + "\n")
        channel.flush()

    began = time.time()
    try:
        import numpy as np
        import torch
        run = LOADERS[name]()
    except Exception as exc:
        say({"ready": False, "error": f"{type(exc).__name__}: {exc}"[:600]})
        return 1
    say({"ready": True, "engine": name, "seconds": round(time.time() - began, 1),
         "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else ""})

    while True:
        line = sys.stdin.readline()
        if not line:
            return 0
        if not line.strip():
            continue
        request, began, answer = {}, time.time(), None
        try:
            request = json.loads(line)
            audio = np.fromfile(request["pcm"], dtype=np.int16).astype(np.float32) / 32768.0
            if torch.cuda.is_available():
                torch.cuda.reset_peak_memory_stats()
            result = run(audio, request)
            peak = torch.cuda.max_memory_allocated() / 2 ** 30 if torch.cuda.is_available() else 0.0
            if not peak and torch.cuda.is_available():
                # Whisper's engine keeps its own memory: report what the card has in use.
                free, total = torch.cuda.mem_get_info()
                peak = (total - free) / 2 ** 30
            answer = {"id": request.get("id"), "ok": True, "result": result,
                      "seconds": round(time.time() - began, 2), "gpu_gb": round(peak, 2)}
        except Exception as exc:
            answer = {"id": request.get("id"), "ok": False, "error": f"{type(exc).__name__}: {exc}"[:600]}
        # Before the answer goes out, and with the error and what it held on
        # to gone: the router may start another engine the moment it has it.
        audio = None
        answer["gpu_kept_gb"] = give_back(torch)
        say(answer)


if __name__ == "__main__":
    sys.exit(main())
