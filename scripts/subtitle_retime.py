#!/usr/bin/env python3
"""
Subtitle re-time: put an out-of-step subtitle back in step, from the audio alone.

A subtitle made for another release of a video still has good timing between
its own lines. What is wrong is where whole stretches of it sit: everything
late by the length of a missing intro, later again after each ad break, or
drifting because the release ran at another frame rate.

This transcribes the video's audio with the speech model (word timestamps), finds short
phrases that occur exactly once in the subtitle and once in the transcript,
and fits

    one drift rate for the whole file        (another frame rate)
  + one offset for each stretch of lines     (another intro, recap or break)

Every line of a stretch moves by the same amount, so the subtitle keeps its
own line-to-line timing and Whisper's wobble on single lines never reaches
it. No other subtitle is used as a reference for a subtitle in a language
that is spoken in the video.

  in_step   every stretch within MAX_OK_OFFSET: nothing is written
  retimed   written; the original is copied to DATA_DIR/quarantine/retime-backups first
  refused   too little of the subtitle matches the speech, or too much of it
            has no place in this video: nothing is written

A subtitle in another language whose lines are timed like a measured one (a
translation of it) is moved the same way.

A subtitle in a language the video has no audio for, timed on its own, cannot
be matched to the speech. It is lined up with a subtitle of the video that is
in step (or has just been put in step) by timing alone: translators break
their lines at the same pauses, so most lines of any two subtitles of one
video start and end together, whatever the languages. The offsets that make
the most lines do so are found for the whole file, then each stretch of lines
is given the one it follows, at the speed (frame rate) that explains the file
best. Where too few lines start together to be sure (another episode, or line
breaks all of its own) the subtitle is reported and left alone.

  subtitle_retime.py queue PATH [PATH ...]   queue videos (or their subtitles)
  subtitle_retime.py queue --reported        queue what the sync check found out of step, less
                                             what the job has dealt with since (--again: those too)
  subtitle_retime.py pending                 how many videos are queued
  subtitle_retime.py run [--deadline EPOCH]  work through the queue; needs the speech service
  subtitle_retime.py video PATH [--apply]    one video now; report-only without --apply
  subtitle_retime.py summary                 results as JSON (for the dashboard)
"""
from __future__ import annotations

import bisect
import hashlib
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import srt_encoding  # noqa: E402
import subtitle_sync as sync  # noqa: E402

PHRASE_WORDS = 4           # words in a phrase (6 characters for scripts without spaces)
NEIGHBOURS = 8             # phrases on each side a phrase is compared with
AGREE_SECONDS = 1.0        # ...and how closely it must agree with one side
MIN_PHRASES = 40           # fewer agreeing phrases: not this video's speech
JUMP_SECONDS = 0.6         # a change of offset this large starts a new stretch
MERGE_SECONDS = 0.3        # neighbouring stretches this close are one stretch
MIN_STRETCH_PHRASES = 12
MIN_STRETCH_SECONDS = 15
MIN_DRIFT = 0.0004         # 24 against 23.976 fps is 0.001
FIT_SECONDS = 0.75         # a phrase this near the fit is explained by it
MIN_FIT = 0.6              # explained share below this: refuse
COVER_SECONDS = 45         # a line this near a matched phrase is covered
MIN_COVERAGE = 0.6         # covered share of lines below this: refuse
MAX_OK_OFFSET = 1.0        # every line within this: in step, nothing written
SLIGHT_OFFSET = 2.5        # ...or nothing further out than this,
MIN_OUT_SHARE = 0.15       # ...and fewer lines than this beyond MAX_OK_OFFSET
STEADY_SECONDS = 0.3       # a line start this near the fit is steady
MIN_STEADY = 0.6           # steady share below this: the subtitle's own timing is uneven
MIN_MOVE = 0.3             # a stretch nearer than this stays exactly where it is

MAX_LEFT_OUT = 0.2         # more lines than this with no place in the video: refuse
SHARED_TIMING = 0.9        # share of line starts in common that makes a translation

# Lining a subtitle up with another subtitle of the same video (line_up).
SPEEDS = (1.0, 25 / 23.976, 23.976 / 25, 24 / 23.976, 23.976 / 24, 25 / 24, 24 / 25)
LINE_UP_RANGE = 150.0      # seconds either way the subtitle may be out
LINE_UP_SPREAD = 60.0      # ...and either way of that another stretch of it may sit
LINE_UP_AROUND = 3.0       # a stretch may sit this near an offset the whole file votes for
LINE_UP_STEP = 0.1
CLOSE_SECONDS = 0.1        # a line this near a line of the other subtitle starts with it,
NEAR_SECONDS = 0.3         # ...and this near, nearly
MIN_VOTE = 6.5             # deviations the main offset must stand above the rest; another episode reaches 5.5
SIDE_VOTE = 5.0            # ...and any other offset
MIN_LINED_UP = 0.4         # share of lines that must start with a line of the other; chance is a quarter
MIN_STRETCH_LINES = 12
SWITCH_COST = 14.0         # what a change of offset must earn back, in the scores below
NO_PLACE_COST = 8.0        # ...and a run of lines the video has no place for,
NO_PLACE_LINE = -0.4       # ...which then cost this much each
# How much likelier than by chance a line starts (ends) this near a line of the
# other subtitle when the offset is right: logarithms, for close, near and
# neither, measured on subtitle tracks that share a video.
START_SCORES = (1.5, 0.7, -1.1)
END_SCORES = (1.2, 0.45, -0.55)
CHUNK_SECONDS = 600        # audio sent to Whisper at a time
REPORTED = ("shifted", "stretched", "different_cut", "partly_off")
# What the job did with a subtitle, for as long as nothing beside its video
# changes: listening to the video again would end the same way.
SETTLED = ("retimed", "in_step", "refused", "no_audio")

_STOP = {"asked": False, "writing": False}


class Stopped(Exception):
    """The job was told to stop (or ran out of time) before anything was written."""


class Held(Stopped):
    """A THROTTLE_* limit stayed exceeded for too long."""


def log(message: str) -> None:
    try:
        print(message, flush=True)
    except OSError:
        pass   # a Stop closes the log pipe before the last lines are written


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/app/data"))


def state_file() -> Path:
    return data_dir() / "subtitle_retime.json"


def queue_file() -> Path:
    return data_dir() / "subtitle_retime_queue.json"


def whisper_url() -> str:
    return os.getenv("WHISPER_API_URL", "http://whisper:9000/asr")


def media_roots() -> list[Path]:
    return [Path(p) for p in (os.getenv("MOVIE_DIR", "/media/movies"), os.getenv("TV_DIR", "/media/tv")) if p]


# --- words -------------------------------------------------------------------

_CJK = "\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
_TOKEN = re.compile(rf"[{_CJK}]|[^\W\d_{_CJK}]+(?:'[^\W\d_{_CJK}]+)*|\d+")
# Not speech: tags; then sound captions, song lines and speaker labels.
_TAGS = re.compile(r"<[^>]+>|\{[^}]*\}")
_NOT_SPOKEN = re.compile(r"\[[^\]]*\]|\([^)]*\)|♪[^♪\n]*♪?|^\s*-?\s*[A-Z][A-Z0-9 .'&-]{1,24}:", re.M)


def spoken_tokens(text: str) -> list[str]:
    """Words as spoken, or single characters for scripts written without spaces."""
    # Tags go first, so a speaker label behind one still starts its line.
    text = _NOT_SPOKEN.sub(" ", _TAGS.sub("", text.replace("\u2019", "'")))
    return _TOKEN.findall(text.lower())


def subtitle_words(cues: list[dict]) -> list[tuple]:
    """(word, time, first word of its line) for every spoken word; a line's
    words are spread evenly over the time it is on screen."""
    out = []
    for cue in cues:
        if cue.get("fixed"):
            continue
        words = spoken_tokens(cue["text"])
        span = max(0.0, cue["end"] - cue["start"])
        for k, word in enumerate(words):
            out.append((word, cue["start"] + span * k / len(words), k == 0))
    return out


def transcript_words(data: dict, offset: float = 0.0) -> tuple[list[tuple], bool]:
    """(word, time) from one Whisper JSON answer, and whether the times are
    per word. Without word timestamps a segment's words are spread over it."""
    words = data.get("words")
    if not words:
        words = [w for seg in data.get("segments") or [] for w in seg.get("words") or []]
    out = []
    if words:
        for w in words:
            for token in spoken_tokens(str(w.get("word") or w.get("text") or "")):
                out.append((token, offset + float(w.get("start") or 0.0)))
        return out, True
    for seg in data.get("segments") or []:
        tokens = spoken_tokens(str(seg.get("text") or ""))
        start, end = float(seg.get("start") or 0.0), float(seg.get("end") or 0.0)
        for k, token in enumerate(tokens):
            out.append((token, offset + start + max(0.0, end - start) * k / len(tokens)))
    return out, False


# --- the fit -----------------------------------------------------------------

def find_phrases(sub_words: list[tuple], ref_words: list[tuple]) -> tuple[list[tuple], list[tuple]]:
    """Phrases found exactly once in the subtitle and once in the speech, as
    (subtitle time, speech time minus subtitle time, starts a line); and those
    of them that agree with their neighbours on one side or the other."""
    spaced = sum(1 for w in sub_words[:400] if len(w[0]) > 1 or w[0].isascii())
    n = PHRASE_WORDS if spaced >= min(len(sub_words), 400) / 2 else 6

    def once(words):
        seen = {}
        for i in range(len(words) - n + 1):
            key = tuple(w[0] for w in words[i:i + n])
            seen[key] = -1 if key in seen else i
        return {key: i for key, i in seen.items() if i >= 0}

    in_sub, in_ref = once(sub_words), once(ref_words)
    found = sorted((sub_words[i][1], ref_words[in_ref[key]][1] - sub_words[i][1], sub_words[i][2])
                   for key, i in in_sub.items() if key in in_ref)
    kept = []
    for j, phrase in enumerate(found):
        before = [o for _, o, _ in found[max(0, j - NEIGHBOURS):j]]
        after = [o for _, o, _ in found[j + 1:j + 1 + NEIGHBOURS]]
        if any(len(side) >= 3 and abs(phrase[1] - statistics.median(side)) <= AGREE_SECONDS for side in (before, after)):
            kept.append(phrase)
    return found, kept


def _drift(times: list[float], offsets: list[float]) -> float:
    """Seconds of offset gained per second of video, from pairs of phrases
    1.5-4 minutes apart: far enough to measure, near enough that few pairs
    straddle a break."""
    slopes, k = [], 0
    for j in range(0, len(times), 3):
        k = max(k, j + 1)
        while k < len(times) and times[k] - times[j] < 90:
            k += 1
        if k < len(times) and times[k] - times[j] < 240:
            slopes.append((offsets[k] - offsets[j]) / (times[k] - times[j]))
    if len(slopes) < 20:
        return 0.0
    drift = statistics.median(slopes)
    return drift if MIN_DRIFT <= abs(drift) < 0.1 else 0.0


def _stretches(kept: list[tuple], drift: float) -> list[dict]:
    times = [t for t, _, _ in kept]
    flat = [o - drift * t for t, o, _ in kept]
    smooth = [statistics.median(flat[max(0, j - 7):j + 8]) for j in range(len(flat))]

    def offset(indexes):
        # A phrase that starts a line is timed by the line itself; the others
        # by a guess at where in the line they fall.
        starts = [flat[i] for i in indexes if kept[i][2]]
        return statistics.median(starts if len(starts) >= 8 else [flat[i] for i in indexes])

    groups, current, level = [], [0], smooth[0]
    for j in range(1, len(flat)):
        if abs(smooth[j] - level) > JUMP_SECONDS:
            groups.append(current)
            current, level = [j], smooth[j]
        else:
            current.append(j)
            if len(current) % 25 == 0:
                level = statistics.median(smooth[i] for i in current)
    groups.append(current)
    out: list[dict] = []
    for group in groups:
        if len(group) < MIN_STRETCH_PHRASES or times[group[-1]] - times[group[0]] < MIN_STRETCH_SECONDS:
            continue
        value = offset(group)
        if out and abs(out[-1]["offset"] - value) <= MERGE_SECONDS:
            out[-1]["indexes"] += group
            out[-1]["offset"] = offset(out[-1]["indexes"])
            out[-1]["end"] = times[group[-1]]
        else:
            out.append({"indexes": list(group), "offset": value, "start": times[group[0]], "end": times[group[-1]]})
    return out


def fit(kept: list[tuple], cues: list[dict]) -> dict | None:
    """{"drift", "stretches": [{"offset", "start", "end"}], "bounds"}: where
    each stretch of the subtitle belongs, or None when nothing lines up."""
    times, offsets = [t for t, _, _ in kept], [o for _, o, _ in kept]
    drift = _drift(times, offsets)
    stretches = _stretches(kept, 0.0)
    if drift:
        # Drift is believed only when it explains the file in a third fewer pieces.
        drifting = _stretches(kept, drift)
        if drifting and (not stretches or len(drifting) * 3 <= len(stretches) * 2):
            stretches = drifting
        else:
            drift = 0.0
    if not stretches:
        return None
    return {"drift": drift, "bounds": _bounds(stretches, cues),
            "stretches": [{"offset": s["offset"], "start": s["start"], "end": s["end"], "phrases": len(s["indexes"])}
                          for s in stretches]}


def _bounds(stretches: list[dict], cues: list[dict]) -> list[float]:
    """Where one stretch gives way to the next: at the longest pause between
    two lines in the gap between them. The line a stretch ends on is its own:
    the pause before it is not in the gap."""
    bounds = []
    for a, b in zip(stretches, stretches[1:]):
        longest, at = -1.0, (a["end"] + b["start"]) / 2
        for previous, cue in zip(cues, cues[1:]):
            if a["end"] < cue["start"] <= b["start"] and cue["start"] - previous["end"] > longest:
                longest, at = cue["start"] - previous["end"], cue["start"]
        bounds.append(at)
    return bounds


def _move(model: dict, index: int, at: float) -> float:
    stretch = model["stretches"][index]
    if not model["drift"] and abs(stretch["offset"]) < MIN_MOVE:
        return 0.0
    return stretch["offset"] + model["drift"] * at


def apply(cues: list[dict], model: dict) -> tuple[list[dict], int]:
    """The cues moved to where the fit puts them, and how many were left out
    because the video has no place for them (a recap or scene it lacks, or
    lines that would start before the video does)."""
    bounds, stretches = model["bounds"], model["stretches"]
    placed = []
    for cue in cues:
        if cue.get("fixed"):
            placed.append({**cue, "stretch": None})
            continue
        index = bisect.bisect_right(bounds, cue["start"])
        move = _move(model, index, cue["start"])
        inside = stretches[index]["start"] - 0.01 <= cue["start"] <= stretches[index]["end"] + 0.01
        placed.append({**cue, "start": cue["start"] + move, "end": cue["end"] + move, "stretch": index,
                       "inside": inside, "before": cue["start"] < stretches[index]["start"], "was": cue["start"]})
    first_start, last_end = {}, {}
    for cue in placed:
        if cue["stretch"] is not None and cue["inside"]:
            first_start.setdefault(cue["stretch"], cue["start"])
            last_end[cue["stretch"]] = cue["end"]

    def no_room(cue, index, before):
        """The line would lie over the stretch on its other side."""
        if before:
            return index - 1 in last_end and cue["start"] < last_end[index - 1] - 1.0
        return index + 1 in first_start and cue["end"] > first_start[index + 1] + 1.0

    out, left_out = [], 0
    for cue in placed:
        index = cue.pop("stretch")
        if index is None:
            out.append(cue)
            continue
        inside, before, was = cue.pop("inside"), cue.pop("before"), cue.pop("was")
        if cue["end"] <= 0:
            left_out += 1
            continue
        if not inside and no_room(cue, index, before):
            # Between two stretches, and no room for it with its own: it may
            # belong to the other one. Kept only where the video has room for it.
            other = index - 1 if before else index + 1
            change = _move(model, other, was) - _move(model, index, was)
            cue = {**cue, "start": cue["start"] + change, "end": cue["end"] + change, "other": True}
            if cue["end"] <= 0 or no_room(cue, other, not before):
                left_out += 1
                continue
        cue["start"] = max(0.0, cue["start"])
        out.append(cue)
    moving = [c for c in out if not c.get("fixed")]
    # ...and where that does not put it ahead of the line before it or behind the one after.
    crossed = {id(c) for k, c in enumerate(moving) if c.pop("other", False) and (
        (k and moving[k - 1]["start"] > c["start"]) or (k + 1 < len(moving) and moving[k + 1]["start"] < c["start"]))}
    if crossed:
        out = [c for c in out if id(c) not in crossed]
        moving = [c for c in moving if id(c) not in crossed]
        left_out += len(crossed)
    for cue, following in zip(moving, moving[1:]):
        if cue["end"] > following["start"] > cue["start"]:
            cue["end"] = max(cue["start"] + 0.3, following["start"] - 0.04)
    return out, left_out


def describe(model: dict) -> str:
    stretches, drift = model["stretches"], model["drift"]
    def side(seconds):  # the offset is speech time minus subtitle time
        return f"{abs(seconds):.1f} s {'late' if seconds < 0 else 'early'}"
    if drift:
        text = f"drifts {abs(drift) * 3600:.0f} s an hour (another frame rate)"
        return text if len(stretches) == 1 else f"{text}, in {len(stretches)} stretches"
    if len(stretches) == 1:
        return f"{side(stretches[0]['offset'])} throughout"
    low, high = min(s["offset"] for s in stretches), max(s["offset"] for s in stretches)
    return f"{len(stretches)} stretches, from {side(high)} to {side(low)} (another edit)"


def measure(cues: list[dict], ref_words: list[tuple]) -> dict:
    """What to do with a subtitle given the words heard in its video, each
    with its own time (Whisper's word timestamps)."""
    sub_words = subtitle_words(cues)
    found, kept = find_phrases(sub_words, ref_words)
    result = {"phrases": len(found), "used": len(kept)}
    if len(kept) < MIN_PHRASES:
        return {**result, "result": "refused",
                "why": f"only {len(kept)} phrases of it match what is said (another episode or language?)"}
    model = fit(kept, cues)
    if model is None:
        return {**result, "result": "refused", "why": "no stretch of it lines up with what is said"}
    bounds, stretches = model["bounds"], model["stretches"]

    def miss(at, offset):
        return abs(offset - stretches[bisect.bisect_right(bounds, at)]["offset"] - model["drift"] * at)

    explained = sum(1 for t, o, _ in found if miss(t, o) <= FIT_SECONDS)
    line_starts = [miss(t, o) for t, o, first in kept if first]
    result.update({"fit": round(explained / len(found), 3), "drift": round(model["drift"], 6),
                   "offsets": [round(s["offset"], 2) for s in stretches][:40]})
    if len(line_starts) >= 30:
        result["steady"] = round(sum(1 for m in line_starts if m <= STEADY_SECONDS) / len(line_starts), 3)
    if result["fit"] < MIN_FIT:
        return {**result, "result": "refused",
                "why": f"only {result['fit']:.0%} of the matching phrases agree on where its lines belong"}
    times = [t for t, _, _ in kept]
    speaking = [c for c in cues if not c.get("fixed") and spoken_tokens(c["text"])]
    covered = sum(1 for c in speaking if _near(times, c["start"], COVER_SECONDS))
    result["covered"] = round(covered / max(1, len(speaking)), 3)
    if result["covered"] < MIN_COVERAGE:
        return {**result, "result": "refused",
                "why": f"only {result['covered']:.0%} of its lines are near anything that is said in this video"}
    moves = [abs(_move(model, bisect.bisect_right(bounds, c["start"]), c["start"])) for c in speaking]
    largest, out = max(moves, default=0.0), sum(1 for m in moves if m > MAX_OK_OFFSET)
    result.update({"largest": round(largest, 2), "out_of_step": out})
    if largest <= MAX_OK_OFFSET:
        return {**result, "result": "in_step", "why": f"within {largest:.1f} s of the speech"}
    if largest <= SLIGHT_OFFSET and out < MIN_OUT_SHARE * len(speaking):
        return {**result, "result": "in_step",
                "why": f"within {MAX_OK_OFFSET:.0f} s of the speech except {out} of {len(speaking)} lines, none over {largest:.1f} s"}
    found_text = describe(model)
    if result.get("steady", 1.0) < MIN_STEADY:
        # Re-timing costs one pass of the speech model, the same as a new transcript.
        return {**result, "result": "refused",
                "why": f"{found_text}, but its own line timing is uneven, as in a machine transcript; "
                       "transcribing the video again would serve better"}

    moved, left_out = apply(cues, model)
    result["left_out"] = left_out
    if left_out > MAX_LEFT_OUT * max(1, len(speaking)):
        return {**result, "result": "refused",
                "why": f"{found_text}; {left_out} of its {len(speaking)} lines have no place in this video"}
    why = found_text + (f"; {left_out} line(s) for a part this video lacks left out" if left_out else "")
    return {**result, "result": "retimed", "why": why, "cues": moved, "model": model}


def _near(sorted_values: list[float], value: float, tolerance: float) -> bool:
    i = bisect.bisect_left(sorted_values, value - tolerance)
    return i < len(sorted_values) and sorted_values[i] <= value + tolerance


def shares_timing(cues: list[dict], other: list[dict]) -> float:
    """Share of CUES' lines that start when one of OTHER's lines does."""
    mine = [c["start"] for c in cues if not c.get("fixed")]
    theirs = sorted(c["start"] for c in other if not c.get("fixed"))
    if len(mine) < 10 or not theirs:
        return 0.0
    return sum(1 for start in mine if _near(theirs, start, 0.05)) / len(mine)


# --- lining up with another subtitle -----------------------------------------

def _votes(lines: list[tuple], ref_starts: list[float], ref_ends: list[float], speed: float) -> list[float]:
    """For every offset from -LINE_UP_RANGE up in steps of LINE_UP_STEP: how
    far the number of line starts and ends it puts on a line of the other
    subtitle stands above the rest, in standard deviations."""
    size = int(round(2 * LINE_UP_RANGE / LINE_UP_STEP)) + 1
    counts = [0] * size
    for pair in lines:
        for value, ref in zip(pair, (ref_starts, ref_ends)):
            value *= speed
            for at in ref[bisect.bisect_left(ref, value - LINE_UP_RANGE):bisect.bisect_right(ref, value + LINE_UP_RANGE)]:
                counts[min(size - 1, max(0, int(round((at - value + LINE_UP_RANGE) / LINE_UP_STEP))))] += 1
    smooth = [counts[max(0, k - 1)] + counts[k] + counts[min(size - 1, k + 1)] for k in range(size)]
    mean, spread = statistics.fmean(smooth), statistics.pstdev(smooth) or 1.0
    return [(count - mean) / spread for count in smooth]


def _voted(votes: list[float], limit: int = 8) -> list[int]:
    """The offsets the whole file votes for: the strongest, then any other
    that stands out within LINE_UP_SPREAD of it."""
    main = max(range(len(votes)), key=votes.__getitem__)
    found, span = [main], int(round(LINE_UP_SPREAD / LINE_UP_STEP))
    for k in sorted(range(max(0, main - span), min(len(votes), main + span + 1)), key=lambda k: -votes[k]):
        if votes[k] < SIDE_VOTE or len(found) >= limit:
            break
        if all(abs(k - other) > 2 * NEAR_SECONDS / LINE_UP_STEP for other in found):
            found.append(k)
    return found


def _nearness(value: float, ref: list[float], scores: tuple) -> float:
    i = bisect.bisect_left(ref, value)
    distance = min(abs(ref[j] - value) for j in (i - 1, i) if 0 <= j < len(ref))
    return scores[0] if distance <= CLOSE_SECONDS else scores[1] if distance <= NEAR_SECONDS else scores[2]


def _follow(lines: list[tuple], ref_starts: list[float], ref_ends: list[float], offsets: list[float]) -> tuple[list, float]:
    """Which of OFFSETS each line follows (None: the video has no place for
    it), decided for all lines at once, and what that reading of the file
    scores. Staying on an offset is free; a change must earn its cost back."""
    scores, nowhere, trail = [0.0] * len(offsets), 0.0, []
    for start, end in lines:
        top = max(scores)
        leader = scores.index(top)
        # The cheapest way onto an offset: from the best one, or from no place.
        if top - SWITCH_COST >= nowhere - NO_PLACE_COST:
            floor, origin = top - SWITCH_COST, leader
        else:
            floor, origin = nowhere - NO_PLACE_COST, None
        trail.append(([score < floor for score in scores], origin, leader if top - NO_PLACE_COST > nowhere else None))
        nowhere = max(nowhere, top - NO_PLACE_COST) + NO_PLACE_LINE
        scores = [max(score, floor) + _nearness(start + offset, ref_starts, START_SCORES)
                  + _nearness(end + offset, ref_ends, END_SCORES) for score, offset in zip(scores, offsets)]
    top = max(scores)
    state = scores.index(top) if top >= nowhere else None
    states = []
    for arrived, origin, left in reversed(trail):
        states.append(state)
        if state is None:
            state = left
        elif arrived[state]:
            state = origin
    states.reverse()
    return states, max(top, nowhere)


def _at_speed(mine: list[dict], ref_starts: list[float], ref_ends: list[float], speed: float, votes: list[float]) -> dict:
    """The stretches of MINE and the offset each follows, were it made at SPEED."""
    around = int(round(LINE_UP_AROUND / LINE_UP_STEP))
    bins = sorted({k for peak in _voted(votes) for k in range(max(0, peak - around), min(len(votes), peak + around + 1))})
    offsets = [k * LINE_UP_STEP - LINE_UP_RANGE for k in bins]
    lines = [(cue["start"] * speed, cue["end"] * speed) for cue in mine]
    states, score = _follow(lines, ref_starts, ref_ends, offsets)
    runs: list[dict] = []
    for i, state in enumerate(states):
        if state is None:
            continue
        if runs and runs[-1]["state"] == state:
            runs[-1]["lines"].append(i)
        else:
            runs.append({"state": state, "lines": [i]})
    stretches: list[dict] = []
    for run in runs:
        # The offset is measured on the lines that do start with a line of the
        # other subtitle; the stretch reaches as far as lines that start or end with one.
        offset, apart, first, last = offsets[run["state"]], [], None, None
        for i in run["lines"]:
            at = lines[i][0] + offset
            j = bisect.bisect_left(ref_starts, at)
            nearest = min((ref_starts[k] for k in (j - 1, j) if 0 <= k < len(ref_starts)), key=lambda t: abs(t - at))
            if abs(nearest - at) <= NEAR_SECONDS:
                apart.append(nearest - lines[i][0])
            if abs(nearest - at) <= NEAR_SECONDS or _near(ref_ends, lines[i][1] + offset, NEAR_SECONDS):
                first, last = i if first is None else first, i
        if len(apart) >= MIN_STRETCH_LINES:
            stretches.append({"offset": statistics.median(apart), "apart": apart, "lines": len(run["lines"]),
                              "start": mine[first]["start"], "end": mine[last]["start"]})
    merged = True
    while merged:
        merged = False
        for k in range(len(stretches) - 1):
            a, b = stretches[k], stretches[k + 1]
            if abs(a["offset"] - b["offset"]) <= MERGE_SECONDS:
                apart = a["apart"] + b["apart"]
                stretches[k:k + 2] = [{"offset": statistics.median(apart), "apart": apart, "lines": a["lines"] + b["lines"],
                                       "start": a["start"], "end": b["end"]}]
                merged = True
                break
    return {"speed": speed, "vote": max(votes), "score": score, "stretches": stretches,
            "matched": sum(len(s["apart"]) for s in stretches), "placed": sum(s["lines"] for s in stretches)}


def fit_lines(cues: list[dict], reference: list[dict]) -> dict | None:
    """Where each stretch of CUES belongs for its lines to start and end with
    REFERENCE's, as fit() gives it from the speech, with "matched" (lines that
    start with a line of REFERENCE), "placed" (lines in a stretch that follows
    REFERENCE) and "vote". None when no offset stands out."""
    mine = [c for c in cues if not c.get("fixed")]
    theirs = [c for c in reference if not c.get("fixed")]
    ref_starts, ref_ends = sorted(c["start"] for c in theirs), sorted(c["end"] for c in theirs)
    if not mine or not theirs:
        return None
    lines = [(c["start"], c["end"]) for c in mine]
    best = same = None
    for speed in SPEEDS:
        votes = _votes(lines, ref_starts, ref_ends, speed)
        if max(votes) < MIN_VOTE:
            continue
        solved = _at_speed(mine, ref_starts, ref_ends, speed, votes)
        if speed == 1.0:
            same = solved
        if solved["stretches"] and (best is None or solved["score"] > best["score"]):
            best = solved
    # Another speed is believed only when it explains the file clearly better.
    if same and same["stretches"] and best["score"] <= same["score"] + 2 * SWITCH_COST:
        best = same
    if best is None:
        return None
    stretches = best["stretches"]
    return {"drift": best["speed"] - 1.0, "bounds": _bounds(stretches, mine), "matched": best["matched"],
            "placed": best["placed"], "vote": round(best["vote"], 1),
            "stretches": [{"offset": s["offset"], "start": s["start"], "end": s["end"], "lines": len(s["apart"])}
                          for s in stretches]}


def line_up(cues: list[dict], reference: list[dict], name: str) -> dict:
    """What to do with a subtitle given another subtitle of the same video
    that is in step (NAME): "unmatched" when too few lines start together to
    place it, otherwise as measure()."""
    lines = [c for c in cues if not c.get("fixed")]
    if min(len(lines), sum(1 for c in reference if not c.get("fixed"))) < MIN_PHRASES:
        return {"result": "unmatched", "why": "there are too few lines to place it by timing"}
    model = fit_lines(cues, reference)
    unmatched = {"result": "unmatched", "follows": name,
                 "why": f"too few of its lines start when a line of {name} does to place it by timing"}
    if model is None:
        return unmatched
    matched, placed = model.pop("matched"), model.pop("placed")
    result = {"follows": name, "lined_up": round(matched / len(lines), 3), "covered": round(placed / len(lines), 3),
              "vote": model.pop("vote"), "drift": round(model["drift"], 6),
              "offsets": [round(s["offset"], 2) for s in model["stretches"]][:40]}
    if matched < max(MIN_PHRASES, MIN_LINED_UP * len(lines)):
        return {**result, **unmatched}
    if result["covered"] < MIN_COVERAGE:
        return {**result, "result": "refused",
                "why": f"only {result['covered']:.0%} of its lines follow the lines of {name}; the rest have no place in this video"}
    together = f"{matched} of {len(lines)} lines start with one of its lines"
    moves = [abs(_move(model, bisect.bisect_right(model["bounds"], c["start"]), c["start"])) for c in lines]
    largest, out = max(moves), sum(1 for m in moves if m > MAX_OK_OFFSET)
    result.update({"largest": round(largest, 2), "out_of_step": out})
    if largest <= MAX_OK_OFFSET:
        return {**result, "result": "in_step", "why": f"within {largest:.1f} s of {name} ({together})"}
    if largest <= SLIGHT_OFFSET and out < MIN_OUT_SHARE * len(lines):
        return {**result, "result": "in_step",
                "why": f"within {MAX_OK_OFFSET:.0f} s of {name} except {out} of {len(lines)} lines, none over {largest:.1f} s"}
    found_text = f"lined up with {name} by timing: {describe(model)}"
    moved, left_out = apply(cues, model)
    result["left_out"] = left_out
    if left_out > MAX_LEFT_OUT * len(lines):
        return {**result, "result": "refused",
                "why": f"{found_text}; {left_out} of its {len(lines)} lines have no place in this video"}
    why = f"{found_text} ({together})" + (f"; {left_out} line(s) for a part this video lacks left out" if left_out else "")
    return {**result, "result": "retimed", "why": why, "cues": moved, "model": model}


# --- Whisper -----------------------------------------------------------------

_THROTTLE = {"next": 0.0}
_THROTTLE_LIMITS = ("THROTTLE_GPU_TEMP", "THROTTLE_CPU_TEMP", "THROTTLE_NVME_TEMP", "THROTTLE_DISK_TEMP", "THROTTLE_RAM_PCT")


def throttle() -> None:
    """Hold while a THROTTLE_* limit is exceeded, as the other jobs do between
    units of work (lib.sh throttle_if_needed). Raises Held when held too long."""
    guard = Path(__file__).resolve().parent / "resource_guard.py"
    if time.time() < _THROTTLE["next"] or not guard.is_file():
        return
    if not (any(os.getenv(name) for name in _THROTTLE_LIMITS) or (data_dir() / "throttle_limits.json").is_file()):
        return
    process = subprocess.Popen([sys.executable, str(guard), "wait"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        for line in process.stdout:
            log(line.rstrip())
            if line.startswith("THROTTLE: giving up"):
                raise Held()
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
    try:
        pause = float(os.getenv("THROTTLE_CHECK_SECONDS") or 30)
    except ValueError:
        pause = 30.0
    _THROTTLE["next"] = time.time() + pause


def _audio(video: Path, track: int, start: float) -> bytes:
    # first_pts=0 pads a track that starts late, so time 0 is the video's.
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start:.3f}", "-t", str(CHUNK_SECONDS), "-i", str(video),
         "-map", f"0:{track}", "-ac", "1", "-ar", "16000", "-af", "aresample=async=1:first_pts=0", "-f", "wav", "-"],
        capture_output=True, timeout=900).stdout


def _whisper(audio: bytes, lang: str) -> dict:
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio_file\"; filename=\"a.wav\"\r\n"
            "Content-Type: audio/wav\r\n\r\n").encode() + audio + f"\r\n--{boundary}--\r\n".encode()
    url = f"{whisper_url()}?task=transcribe&output=json&encode=true&word_timestamps=true&language={lang}"
    request = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(request, timeout=1800) as response:
        return json.load(response)


def transcribe(video: Path, track: int, lang: str, duration: float, deadline: float | None = None) -> tuple[list[tuple], bool]:
    """Every word said on TRACK with its time, and whether the times are per word."""
    words, precise, start = [], True, 0.0
    limit = duration if duration > 0 else 12 * 3600
    while start < limit:
        if _STOP["asked"] or (deadline and time.time() > deadline):
            raise Stopped()
        throttle()
        audio = _audio(video, track, start)
        if len(audio) < 2000:    # a header and no sound: past the end
            if start == 0:
                raise RuntimeError("ffmpeg could not read the audio track")
            break
        part, per_word = transcript_words(_whisper(audio, lang), start)
        words += part
        precise = precise and (per_word or not part)
        start += CHUNK_SECONDS
    return words, precise


# --- files -------------------------------------------------------------------

def read_cues(path: Path) -> list[dict]:
    """The file's cues, PlexMind's own watermark line marked as fixed in place.
    Raises ValueError for a file that is not UTF-8: rewriting it would garble it."""
    data = path.read_bytes()
    kind = srt_encoding.classify(data)
    if kind not in ("ok", "utf-8-bom"):
        raise ValueError("is not UTF-8; run Maintenance's encoding repair first")
    cues = sync.parse_srt(data.decode("utf-8-sig"))
    for cue in cues:
        if sync.is_plexmind(cue["text"]):
            cue["fixed"] = True
    return cues


def write_cues(path: Path, cues: list[dict]) -> None:
    body = "".join(f"{n}\n{sync._stamp(c['start'])} --> {sync._stamp(c['end'])}\n{c['text']}\n\n"
                   for n, c in enumerate(cues, 1))
    before = path.stat()
    temporary = path.with_name(path.name + ".retime.tmp")
    temporary.write_text(body, encoding="utf-8", newline="\n")
    os.chmod(temporary, before.st_mode & 0o777)
    if hasattr(os, "chown"):
        try:
            os.chown(temporary, before.st_uid, before.st_gid)
        except OSError:
            pass
    os.replace(temporary, path)


def backup(path: Path) -> Path:
    """Copy PATH to quarantine/retime-backups before it is rewritten."""
    folder = data_dir() / "quarantine" / "retime-backups" / time.strftime("%Y%m%d")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    if target.exists():
        target = target.with_name(f"{target.stem}.{int(time.time())}{target.suffix}")
    shutil.copy2(str(path), str(target))
    with (data_dir() / "quarantine" / "quarantine.log").open("a", encoding="utf-8") as handle:
        handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\tsubtitle-retime-backup\t{path}\t{target}\n")
    return target


def video_for(path: Path) -> Path | None:
    """PATH if it is a video; for a subtitle, the video it sits beside."""
    if path.suffix.lower() in sync.VIDEO_EXTS:
        return path if path.is_file() else None
    if path.suffix.lower() != ".srt":
        return None
    candidates = [p for p in path.parent.iterdir()
                  if p.suffix.lower() in sync.VIDEO_EXTS and path.name.startswith(p.stem + ".")] if path.parent.is_dir() else []
    return max(candidates, key=lambda p: len(p.stem)) if candidates else None


# --- one video ---------------------------------------------------------------

def _by_timing(item: dict, primaries: list[dict]) -> dict:
    """A subtitle the speech cannot place, lined up with a measured subtitle
    that is in step, or has just been put in step: the one it fits best."""
    lang, tried = item["record"]["lang"], []
    for primary in primaries:
        measured = primary["measured"]
        if measured["result"] in ("in_step", "retimed"):
            reference = measured["cues"] if measured["result"] == "retimed" else primary["cues"]
            tried.append(line_up(item["cues"], reference, primary["sub"].name))
    placed = [t for t in tried if t["result"] != "unmatched"]
    if placed:
        return max(placed, key=lambda t: (t["result"] != "refused", t["lined_up"]))
    if not tried:
        return {"result": "no_audio", "why": f"the video has no {lang} audio, and no subtitle beside it is in step with the speech to place it by"}
    nearest = max(tried, key=lambda t: t.get("lined_up", 0.0))
    nearest.pop("follows", None)   # it follows nothing: it stays where it is
    return {**nearest, "result": "no_audio", "why": f"the video has no {lang} audio, and {nearest['why']}"}


def process_video(video: Path, write: bool, deadline: float | None = None) -> list[dict]:
    """Measure every subtitle beside VIDEO and (with WRITE) re-time those out
    of step. Returns one record per subtitle."""
    info = sync.probe(video)
    records, primaries, others, transcripts = [], [], [], {}
    for sub, lang, _flags in sorted(sync.subtitle_files(video)):
        record = {"file": str(sub), "video": str(video), "lang": lang}
        try:
            cues = read_cues(sub)
        except (OSError, ValueError) as exc:
            records.append({**record, "result": "refused", "why": str(exc) if isinstance(exc, ValueError) else "could not be read"})
            continue
        if not cues:
            records.append({**record, "result": "refused", "why": "has no lines"})
            continue
        track = sync.audio_track(info, lang)
        (primaries if track is not None else others).append({"sub": sub, "cues": cues, "track": track, "record": record})
    for item in primaries:
        if item["track"] not in transcripts:
            minutes = info["duration"] / 60
            log(f"LISTENING {video.name}: {minutes:.0f} min of {item['record']['lang']} audio")
            transcripts[item["track"]] = transcribe(video, item["track"], item["record"]["lang"], info["duration"], deadline)
        words, precise = transcripts[item["track"]]
        if precise:
            item["measured"] = measure(item["cues"], words)
        else:
            # Tested with plain transcripts: Whisper's line times are too
            # uneven, and subtitles that were in step got moved.
            item["measured"] = {"result": "refused", "why": "the speech service returned no word timestamps, which re-timing needs"}
    for item in others:
        best, share = None, 0.0
        for primary in primaries:
            common = shares_timing(item["cues"], primary["cues"])
            if common > share:
                best, share = primary, common
        if best is None or share < SHARED_TIMING:
            item["measured"] = _by_timing(item, primaries)
            continue
        like, name = best["measured"], best["sub"].name
        if like["result"] == "retimed":
            moved, left_out = apply(item["cues"], like["model"])
            item["measured"] = {"result": "retimed", "why": f"timed like {name}: {like['why']}", "cues": moved,
                                "left_out": left_out, "follows": name}
        else:
            item["measured"] = {"result": like["result"], "why": f"timed like {name}: {like['why']}", "follows": name}
    # Everything is written together: a translation must never be left behind
    # the subtitle it follows.
    _STOP["writing"] = True
    try:
        for item in primaries + others:
            measured = item["measured"]
            cues = measured.pop("cues", None)
            measured.pop("model", None)
            record = {**item["record"], **measured}
            if measured["result"] == "retimed" and write:
                record["backup"] = str(backup(item["sub"]))
                write_cues(item["sub"], cues)
                record["sig"] = sync.signature(item["sub"])
            elif measured["result"] == "retimed":
                record["result"] = "would_retime"
            records.append(record)
    finally:
        _STOP["writing"] = False
    return records


# --- state and queue ---------------------------------------------------------

def _read_json(path: Path, default):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, type(default)) else default
    except (OSError, ValueError):
        return default


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream)
    os.chmod(temporary, 0o644)   # the job runs with umask 077; the dashboard reads this
    os.replace(temporary, path)


class _QueueLock:
    """The dashboard adds to the queue while the job takes from it."""

    def __enter__(self):
        self.path = queue_file().with_name(queue_file().name + ".lock")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(100):
            try:
                self.path.mkdir()
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 30:
                        self.path.rmdir()   # left by a process that died
                        continue
                except OSError:
                    pass
                time.sleep(0.05)
        raise TimeoutError("the re-time queue is busy")

    def __exit__(self, *_exc):
        try:
            self.path.rmdir()
        except OSError:
            pass


def pending() -> list[str]:
    return [entry["video"] for entry in _read_json(queue_file(), []) if isinstance(entry, dict) and entry.get("video")]


def enqueue(videos: list[str]) -> int:
    """Add VIDEOS to the queue; returns how many were not already in it."""
    with _QueueLock():
        queue = [e for e in _read_json(queue_file(), []) if isinstance(e, dict) and e.get("video")]
        have, added = {e["video"] for e in queue}, 0
        for video in videos:
            if video not in have:
                queue.append({"video": video, "at": time.time()})
                have.add(video)
                added += 1
        _write_json(queue_file(), queue)
    return added


def dequeue(video: str | None = None) -> None:
    """Take VIDEO off the queue, or empty it."""
    with _QueueLock():
        queue = [] if video is None else [e for e in _read_json(queue_file(), [])
                                          if isinstance(e, dict) and e.get("video") != video]
        _write_json(queue_file(), queue)


def beside(video: Path) -> str:
    """What sits beside VIDEO now: the video and each subtitle the job looks
    at, by size and the time it was written. What the job found holds for as
    long as this stays the same."""
    parts = []
    for path in [video] + sorted(sub for sub, _lang, _flags in sync.subtitle_files(video)):
        try:
            parts.append(f"{path.name}\t{sync.signature(path)}")
        except OSError:
            parts.append(f"{path.name}\tgone")
    return hashlib.sha1("\n".join(parts).encode("utf-8", "surrogateescape")).hexdigest()[:16]


def settled(path: str, results: dict, seen: dict | None = None) -> bool:
    """True when the job has dealt with the subtitle PATH (re-timed it, found
    it in step, refused it or left it alone) and neither the video nor any
    subtitle beside it has changed since. SEEN keeps what was found beside a
    video while several of its subtitles are asked about."""
    record = results.get(path)
    if not isinstance(record, dict) or record.get("result") not in SETTLED or not record.get("video"):
        return False
    video, seen = Path(record["video"]), seen if seen is not None else {}
    if record.get("beside"):
        if str(video) not in seen:
            seen[str(video)] = beside(video)
        return seen[str(video)] == record["beside"]
    # A result written before this was kept: go by when the files were last
    # written. One the job re-timed itself was written just before the result;
    # two seconds allow for clocks and file systems that round.
    try:
        at = float(record.get("at") or 0) + 2
        return all(p.stat().st_mtime <= at for p in [video] + [sub for sub, _lang, _flags in sync.subtitle_files(video)])
    except (OSError, ValueError):
        return False


def reported(again: bool = False) -> tuple[list[str], int]:
    """(videos with a subtitle the sync check found shifted, drifting or cut
    differently, how many more such videos were left out). A video is left out
    when the job has already dealt with every one of those subtitles and
    nothing beside the video has changed since. The check's verdict stays on
    record until the check looks at the file again, and the job's own look is
    the closer one (the whole video, where the check hears three short
    parts): listening again would cost a pass of the speech model to end the
    same way. AGAIN leaves none out."""
    checked = _read_json(data_dir() / "subtitle_sync.json", {}).get("subtitles") or {}
    results = _read_json(state_file(), {}).get("results") or {}
    needed, seen = {}, {}
    for path, entry in checked.items():
        if entry.get("verdict") in REPORTED and entry.get("video") and Path(path).exists():
            video = entry["video"]
            needed[video] = needed.get(video, False) or again or not settled(path, results, seen)
    return [video for video, need in needed.items() if need], sum(1 for need in needed.values() if not need)


def reported_videos(again: bool = False) -> list[str]:
    return reported(again)[0]


def inside_library(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return any(root.resolve() in resolved.parents for root in media_roots())


def summary() -> dict:
    state = _read_json(state_file(), {})
    results = sorted(({"file": path, **entry} for path, entry in (state.get("results") or {}).items()),
                     key=lambda r: r.get("at") or 0, reverse=True)
    counts: dict[str, int] = {}
    for entry in results:
        counts[entry.get("result", "?")] = counts.get(entry.get("result", "?"), 0) + 1
    return {"queue": pending(), "counts": counts, "results": results[:200], "last_run": state.get("last_run")}


# --- the job -----------------------------------------------------------------

LABELS = {"retimed": "RETIMED", "would_retime": "WOULD RETIME", "in_step": "IN STEP", "refused": "REFUSED",
          "no_audio": "LEFT", "error": "ERROR"}


def _report(records: list[dict]) -> None:
    for record in records:
        extra = f" ({record['used']} phrases, {record['fit']:.0%} fit)" if record.get("fit") is not None and "used" in record else ""
        kept = f"; original in {record['backup']}" if record.get("backup") else ""
        log(f"{LABELS.get(record['result'], record['result'].upper())} {Path(record['file']).name}: {record.get('why', '')}{extra}{kept}")


def _on_signal(_number, _frame) -> None:
    _STOP["asked"] = True
    if not _STOP["writing"]:
        raise Stopped()


def run(deadline: float | None) -> int:
    """Work through the queue. A Stop ends the run between two videos, or
    while one is being listened to; never while its files are being written."""
    _STOP.update(asked=False, writing=False)
    previous = {number: signal.signal(number, _on_signal) for number in (signal.SIGTERM, signal.SIGINT)}
    try:
        return _run(deadline)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _run(deadline: float | None) -> int:
    state = _read_json(state_file(), {})
    results = state.setdefault("results", {})
    done = changed_files = errors = 0
    changed: set[str] = set()
    skipped: set[str] = set()
    held = False
    try:
        while not _STOP["asked"]:
            queue = [v for v in pending() if v not in skipped]
            if not queue:
                break
            if deadline and time.time() > deadline - 120:
                log(f"Out of time; {len(queue)} video(s) stay queued.")
                break
            video = Path(queue[0])
            try:
                if not video.is_file():
                    log(f"MISSING {video.name}: the video is gone")
                    records = []
                else:
                    records = process_video(video, write=True, deadline=deadline)
            except Stopped:
                raise
            except Exception as exc:   # one bad video must not stop the run
                log(f"ERROR {video.name}: {type(exc).__name__}: {exc}")
                errors += 1
                skipped.add(str(video))   # stays queued for the next run
                results[str(video)] = {"video": str(video), "result": "error", "at": time.time(),
                                       "why": f"{type(exc).__name__}: {exc}"[:300]}
                _write_json(state_file(), state)
                continue
            # What was written must be on record before a Stop ends the run.
            _STOP["writing"] = True
            try:
                _report(records)
                results.pop(str(video), None)   # an error from an earlier try
                now_beside = beside(video) if records else ""
                for record in records:
                    results[record.pop("file")] = {**record, "at": time.time(), "beside": now_beside}
                    if record["result"] == "retimed":
                        changed_files += 1
                        changed.add(str(video))
                done += 1
                dequeue(str(video))
                _write_json(state_file(), state)
            finally:
                _STOP["writing"] = False
    except Held:
        held = True
        log(f"Stopping: held by the throttle for too long. {len(pending())} video(s) stay queued for the next run.")
    except Stopped:
        log(f"Stopped; {len(pending())} video(s) stay queued. Nothing was left half written.")
    state["last_run"] = {"at": time.time(), "videos": done, "retimed": changed_files, "errors": errors, "left": len(pending())}
    _write_json(state_file(), state)
    if changed:
        sync.refresh_plex(changed)
    log(f"Checked {done} video(s); re-timed {changed_files} subtitle file(s); {len(pending())} video(s) still queued.")
    # 75: the control server shows the run as skipped, as for a job that found the GPU busy.
    return 75 if held else 2 if errors else 0


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    if command == "summary":
        print(json.dumps(summary()))
        return 0
    if command == "pending":
        print(len(pending()))
        return 0
    if command == "queue" and len(argv) > 2:
        if argv[2] == "--reported":
            videos, left_out = reported(again="--again" in argv[3:])
            if left_out:
                print(f"{left_out} video(s) left out: the job has already dealt with their subtitles and nothing "
                      "beside them has changed since (--again queues them too).")
        else:
            videos = []
            for raw in argv[2:]:
                video = video_for(Path(raw))
                if video is None:
                    print(f"No video for {raw}", file=sys.stderr)
                    return 1
                videos.append(str(video))
        print(f"Queued {enqueue(videos)} video(s); {len(pending())} waiting.")
        return 0
    if command == "run":
        args = dict(zip(argv[2::2], argv[3::2]))
        return run(float(args["--deadline"]) if args.get("--deadline") else None)
    if command == "video" and len(argv) > 2:
        video = video_for(Path(argv[2]))
        if video is None:
            print(f"No video for {argv[2]}", file=sys.stderr)
            return 1
        records = process_video(video, write="--apply" in argv[3:])
        _report(records)
        if any(r["result"] == "retimed" for r in records):
            sync.refresh_plex({str(video)})
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
