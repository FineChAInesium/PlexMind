#!/usr/bin/env python3
"""
Seconds of speech in stretches of raw audio, by the voice detector that comes
with faster-whisper (Silero VAD). It runs on the CPU and holds no GPU memory,
so the router can ask it while another engine has the card.

usage: vad.py PCM START END [START END ...]
       PCM: raw 16 kHz mono 16-bit audio; prints one number per stretch
"""
import sys

import numpy as np
from faster_whisper.vad import VadOptions, get_speech_timestamps

RATE = 16000


def speech_seconds(path: str, begin: float, finish: float) -> float:
    audio = np.fromfile(path, dtype=np.int16, offset=int(begin * RATE) * 2, count=int((finish - begin) * RATE))
    if not len(audio):
        return 0.0
    spans = get_speech_timestamps(audio.astype(np.float32) / 32768.0,
                                  VadOptions(min_silence_duration_ms=500, speech_pad_ms=100))
    return sum(span["end"] - span["start"] for span in spans) / RATE


def main() -> int:
    if len(sys.argv) < 4 or len(sys.argv) % 2:
        print(__doc__, file=sys.stderr)
        return 2
    times = [float(value) for value in sys.argv[2:]]
    for begin, finish in zip(times[0::2], times[1::2]):
        print(round(speech_seconds(sys.argv[1], begin, finish), 2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
