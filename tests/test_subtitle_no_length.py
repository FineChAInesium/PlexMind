"""No step that tidies a transcript may write a line that ends at or before
its start: validate_srt fails the whole file for one such line, and a film's
transcript (seventeen minutes of a speech model's work) is thrown away.

The steps are Python inside scripts/lib.sh; they are run here as they are
written there, on files.
"""
from __future__ import annotations

import contextlib
import io
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIB = (ROOT / "scripts" / "lib.sh").read_text(encoding="utf-8")
STAMP = re.compile(r"^(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})$", re.M)


def step(function: str):
    at = LIB.index(f"\n{function}() {{")
    start = LIB.index("\n", LIB.index("<<'PYEOF'", at)) + 1
    return compile(LIB[start:LIB.index("\nPYEOF", start)], function, "exec")


NORMALIZE, READABILITY, VALIDATE = (step(name) for name in ("normalize_timestamps", "format_srt_readability", "validate_srt"))


def run(code, *args) -> str:
    out, old = io.StringIO(), sys.argv
    sys.argv = ["-"] + [str(a) for a in args]
    try:
        with contextlib.redirect_stdout(out):
            exec(code, {"__name__": "__main__"})
    except SystemExit:
        pass
    finally:
        sys.argv = old
    return out.getvalue().strip()


def stamp(ms: int) -> str:
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def srt(cues) -> str:
    return "".join(f"{n}\n{stamp(a)} --> {stamp(b)}\n{text}\n\n" for n, (a, b, text) in enumerate(cues, 1))


def times(text: str) -> list[tuple[int, int]]:
    out = []
    for m in STAMP.finditer(text):
        v = list(map(int, m.groups()))
        assert v[2] < 60 and v[6] < 60 and v[1] < 60 and v[5] < 60, m.group(0)
        out.append((v[0] * 3600000 + v[1] * 60000 + v[2] * 1000 + v[3], v[4] * 3600000 + v[5] * 60000 + v[6] * 1000 + v[7]))
    return out


def readable(tmp_path: Path, cues) -> str:
    path = tmp_path / "t.srt"
    path.write_text(srt(cues), encoding="utf-8")
    run(READABILITY, path, tmp_path / "t.readable", 42, 2, 20, 1.0, 7.0, 0.04)
    return (tmp_path / "t.readable").read_text(encoding="utf-8")


def normalized(tmp_path: Path, cues) -> str:
    path = tmp_path / "t.srt"
    path.write_text(srt(cues), encoding="utf-8")
    run(NORMALIZE, path, tmp_path / "t.normalized")
    return (tmp_path / "t.normalized").read_text(encoding="utf-8")


# Lines of a Chinese transcript joined into one subtitle: five "words" of 20,
# 21, 20, 21 and 17 characters. Wrapped at 42 that is three rows, so two
# subtitles: one of two rows and one of the last 17 characters.
JOINED = " ".join("字" * n for n in (20, 21, 20, 21, 17))
# Five rows of 42, 33, 42, 40 and 30 characters: three subtitles.
THREE = " ".join("字" * n for n in (42, 33, 42, 40, 30))


def test_the_parts_of_a_subtitle_too_short_for_them_all_last(tmp_path):
    """Much text in a fraction of a second (an aligner put a passage at one
    moment). The first parts took all the time but the gaps, and the last one
    started where it ended, or a hair before: 00:10:43,553 --> 00:10:43,553."""
    for length in (200, 500, 501, 750):
        for start in range(0, 120_000, 37):
            out = readable(tmp_path, [(start, start + length, THREE), (start + 5000, start + 6000, "好")])
            parts = times(out)
            assert len(parts) == 4, out
            assert all(end - begin >= 49 for begin, end in parts), (start, length, out)
            assert parts[0][0] == start and all(b[0] > a[1] for a, b in zip(parts[:3], parts[1:3])), out   # in order, apart


def test_a_file_with_such_a_subtitle_passes_validation(tmp_path):
    out = readable(tmp_path, [(643_053, 643_553, THREE)])
    path = tmp_path / "whole.srt"
    path.write_text(out + "".join(f"\n{n}\n{stamp(n * 3000)} --> {stamp(n * 3000 + 2000)}\n這是一句話\n" for n in range(10, 20)),
                    encoding="utf-8")
    assert run(VALIDATE, path, 5, 15, 150, "quality").startswith("ok|")

def test_a_subtitle_with_room_is_split_as_before(tmp_path):
    out = readable(tmp_path, [(10_000, 20_000, JOINED)])
    first, last = times(out)
    assert first[0] == 10_000 and last[1] == 20_000            # the parts fill the subtitle's own time
    assert last[0] - first[1] == 40                             # with the gap between them
    assert abs((first[1] - first[0]) - 10_000 * 84 / 101) <= 2  # each by its share of the text


def test_a_part_never_runs_far_past_the_subtitle(tmp_path):
    """A subtitle of 1 ms with three parts cannot hold them: each still gets
    its moment, and the overrun is no more than those moments and the gaps."""
    text = " ".join("字" * 21 for _ in range(6))                # six rows, three parts
    parts = times(readable(tmp_path, [(5_000, 5_001, text)]))
    assert len(parts) == 3 and all(end - begin >= 49 for begin, end in parts)
    assert parts[-1][1] <= 5_001 + 3 * 50 + 2 * 40


def test_the_last_step_leaves_no_line_without_length_whoever_made_it(tmp_path):
    out = readable(tmp_path, [(1_000, 1_000, "一"), (3_000, 2_000, "二"), (5_000, 6_000, "三")])
    assert all(end > begin for begin, end in times(out)), out


@pytest.mark.parametrize("apart", [0, 1, 2])
def test_an_overlap_is_never_cut_back_to_nothing(tmp_path, apart):
    """The next line starts APART ms after this one, which runs into it. Cut
    back to 1 ms before the next, a line was left with no time: one float in
    two said a hair was left, and it was written 00:00:10,000 --> 00:00:10,000."""
    for start in range(0, 120_000, 37):
        out = normalized(tmp_path, [(start, start + 2000, "一"), (start + apart, start + 3000, "二"), (start + 9000, start + 9900, "三")])
        assert all(end > begin for begin, end in times(out)), (start, out)


@pytest.mark.parametrize("start", [54_969, 114_969, 174_969])
def test_seconds_are_never_written_as_60(tmp_path, start):
    """The second part of this subtitle starts 0.07 ms before a full minute.
    It was written 00:00:60,000: the seconds rounded up under the old minute."""
    out = readable(tmp_path, [(start, start + 6001, JOINED)])
    assert ":60," not in out
    first, last = times(out)
    assert last[0] % 60_000 == 0 and last[0] - first[1] == 40


# --- a transcript whose text lost its times is still refused ------------------

def spoken(count: int, every: int = 2500, text: str = "這是一句很普通的話") -> list:
    return [(n * every, n * every + 2000, text) for n in range(count)]


def test_a_film_of_text_within_seconds_is_refused(tmp_path):
    """Half a film's words on one line of two seconds: that line used to end
    in a part with no length, and the file was refused for that alone. Now
    that every part has a length, the file is refused for what is wrong with
    it."""
    lost = " ".join("words" for _ in range(1500))              # 9,000 characters with their spaces
    out = readable(tmp_path, spoken(40) + [(100_000, 101_700, lost)])
    assert all(end > begin for begin, end in times(out))
    path = tmp_path / "whole.srt"
    path.write_text(out, encoding="utf-8")
    answer = run(VALIDATE, path, 5, 15, 150, "quality", 1000)
    assert answer.startswith("fail|too_much_text_at_once:"), answer
    assert run(VALIDATE, path, 5, 15, 150, "structure", 1000).startswith("ok|")    # the order of a file is not its speed


def test_fast_talk_by_two_people_at_once_is_not(tmp_path):
    """Two voices at 25 characters a second each, for a minute: 500 characters
    within any ten seconds. Faster than people talk, and half the limit."""
    fast = [(n * 2000 + who * 100, n * 2000 + who * 100 + 1900, "x" * 50) for n in range(30) for who in (0, 1)]
    path = tmp_path / "fast.srt"
    path.write_text(srt(sorted(fast)), encoding="utf-8")
    assert run(VALIDATE, path, 5, 15, 150, "quality", 1000).startswith("ok|")
    assert run(VALIDATE, path, 5, 15, 150, "quality").startswith("ok|")           # the limit has a value of its own
    assert run(VALIDATE, path, 5, 15, 150, "quality", 400).startswith("fail|too_much_text_at_once:")
