#!/usr/bin/env python3
"""
Where a voice is heard in raw audio, by the voice detector that comes with
faster-whisper (Silero VAD). It runs on the CPU and holds no GPU memory, so
the router can ask it while another engine has the card.

usage: vad.py PCM
       PCM: raw 16 kHz mono 16-bit audio
       prints one JSON list of [start, end] in seconds
"""
import json
import sys

import numpy as np
from faster_whisper.vad import VadOptions, get_speech_timestamps

RATE = 16000


def spans(path: str) -> list[list[float]]:
    audio = np.fromfile(path, dtype=np.int16).astype(np.float32) / 32768.0
    if not len(audio):
        return []
    found = get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=300, speech_pad_ms=60))
    return [[round(one["start"] / RATE, 2), round(one["end"] / RATE, 2)] for one in found]


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    print(json.dumps(spans(sys.argv[1])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
