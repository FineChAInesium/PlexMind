#!/usr/bin/env python3
"""
Per-cue and batch helpers for translate.sh.

  translation_cue.py validate SOURCE_TEXT OUTPUT_PATH LANG
      Prints "ok" (exit 0) or a rejection reason (exit 1).
  translation_cue.py passthrough SOURCE_TEXT
      Exit 0 if the cue must be copied verbatim instead of translated
      (the PlexMind watermark cue), else exit 1.
  translation_cue.py classify CHUNK_FILE...
      Prints "passthrough" or "translate" for each single-cue chunk file.
  translation_cue.py batch-sources CHUNK_FILE...
      Prints the chunk files' dialogue as one JSON array of strings.
  translation_cue.py batch-validate CONTENT_PATH LANG OUT_DIR CHUNK_FILE...
      Checks a batched reply (a JSON array with one translation per chunk
      file) and writes each accepted cue to OUT_DIR/<index>.cue. Exit 0 if
      every item was accepted, 1 if some were rejected (summary printed),
      3 if the reply is unusable (reason printed).
  translation_cue.py sentence-ends CHUNK_FILE...
      Prints 1 or 0 for each cue: can a batch end after it?
  translation_cue.py recent TEMP_FILE CHUNK_FILE...
      Prints the given finished cues as English/Translation lines, for context.
"""
import json
import os
import re
import sys

# English function words that are not also common Spanish words, so an
# "unchanged" or untranslated cue is only rejected when it is real English
# sentence text — not names, places, titles, or "No, no, no".
ENGLISH_MARKERS = frozenset("""
the and you your yours are is was were be been being what this that these those
with have has had it its of to for not do does did we they them their there here
about would could should will just know think want from my our his her him she
who why how when where which can cannot don doesn didn won isn aren wasn weren
i im ive ill id youre were theyre thats whats lets let get got go going come
okay yes yeah well right really very much sure please thank thanks sorry
""".split())

MIN_MARKERS = 2


def english_markers(text):
    words = re.findall(r"[a-z]+", text.casefold().replace("'", ""))
    return sum(1 for word in words if word in ENGLISH_MARKERS)


def is_junk(text):
    """Pieces of a broken JSON reply, which would otherwise reach the screen."""
    return bool(re.search(r"^\s*\]|`", text))


_CJK = r"[㐀-鿿]"


def source_language():
    return (os.getenv("SOURCE_LANG") or "").strip().lower()


def cantonese_source(lang=None):
    """True while translate.sh works on a Cantonese transcript (its SOURCE_LANG
    is yue then): the source is Chinese characters, not English, and the
    "translation" is the same line in written Chinese. With LANG, only when
    that is what is being written: the same transcript into English or
    Spanish is a translation like any other (foreign_transcript)."""
    return source_language() == "yue" and (lang is None or lang.split("-")[0].lower() == "zh")


def foreign_transcript():
    """True while translate.sh works on a transcript of speech in another
    language (it sets FOREIGN_TRANSCRIPT=1, and SOURCE_LANG to that
    language): the source is not English, and is often written in other
    letters than the translation."""
    return os.getenv("FOREIGN_TRANSCRIPT") == "1"


# The letters languages are written in. One that is not listed is taken to be
# written in Latin letters.
_LETTERS = {
    "han": "㐀-鿿", "kana": "぀-ヿ", "hangul": "ᄀ-ᇿ㄰-㆏가-힯",
    "cyrillic": "Ѐ-ӿ", "greek": "Ͱ-Ͽ", "arabic": "؀-ۿ", "hebrew": "֐-׿",
    "thai": "฀-๿", "devanagari": "ऀ-ॿ", "latin": "A-Za-zÀ-ɏ",
}
_WRITTEN_IN = {
    "zh": ("han",), "yue": ("han",), "cmn": ("han",), "ja": ("kana", "han"), "ko": ("hangul",),
    "ru": ("cyrillic",), "uk": ("cyrillic",), "bg": ("cyrillic",), "sr": ("cyrillic", "latin"),
    "el": ("greek",), "ar": ("arabic",), "fa": ("arabic",), "ur": ("arabic",), "he": ("hebrew",),
    "th": ("thai",), "hi": ("devanagari",), "mr": ("devanagari",), "ne": ("devanagari",),
}
_WIDE = re.compile(f"[{_LETTERS['han']}{_LETTERS['kana']}{_LETTERS['hangul']}]")


def written_in(lang):
    return _WRITTEN_IN.get((lang or "").split("-")[0].lower(), ("latin",))


def letters(text, kinds):
    """How many letters of TEXT are of KINDS (names from _LETTERS)."""
    return len(re.findall("[" + "".join(_LETTERS[kind] for kind in kinds) + "]", text)) if kinds else 0


def _weight(text):
    """The length of a line whatever it is written in: a Chinese character, a
    kana or a Hangul syllable says about as much as two letters."""
    text = re.sub(r"<[^>]+>|\{[^}]*\}|\s", "", text)
    return len(text) + len(_WIDE.findall(text))


def validate_foreign(source, output, lang):
    """A line of a transcript in another language, translated into LANG. The
    answer has to be in the letters LANG is written in, and a line of speech
    must not come back as it went in. A name, a sound or a word both
    languages write the same way may."""
    source, output = _strip_tags(source), _strip_tags(output)
    target = written_in(lang)
    theirs = tuple(kind for kind in written_in(source_language()) if kind not in target)
    if theirs:
        if letters(source, theirs) < 2:
            return None   # nothing in it to translate: a name in Latin letters, a number
        if not letters(output, target):
            return "missing_target_script"
        left = letters(output, theirs)
        if left >= 2 and left * 2 >= letters(output, target + theirs):
            return "source_language_left"
        return None
    # Both are written in the same letters (Spanish into English): only a line
    # of some length that came back unchanged is turned away.
    spoken = re.sub(r"[\W\d_]+", "", source.casefold())
    if len(spoken) >= 16 and spoken == re.sub(r"[\W\d_]+", "", output.casefold()):
        return "substantial_dialogue_unchanged"
    return None


def length_misfit(source, output, lang):
    """+1 if a translation is far too long for its English, -1 if far too
    short, else 0. Limits fit Chinese and Spanish only."""
    english = len(re.sub(r"<[^>]+>|\{[^}]*\}|\s", "", source))
    length = len(re.sub(r"<[^>]+>|\{[^}]*\}|\s", "", output))
    if cantonese_source(lang):
        # Spoken Cantonese put into written Chinese keeps about its length;
        # the limits for English, where two words make a character, would
        # turn away every longer line.
        long, short = length > english * 1.6 + 6, english >= 8 and length < english * 0.4
        return 1 if long else (-1 if short else 0)
    if foreign_transcript():
        # Any language into any other: the limits are wide, and only tell a
        # line that holds its neighbour's words from one that does not.
        spoken, written = _weight(source), _weight(output)
        long, short = written > spoken * 3 + 16, spoken >= 30 and written < spoken * 0.2
        return 1 if long else (-1 if short else 0)
    if lang == "zh":
        long, short = length > english * 0.8 + 6, english >= 25 and length < english * 0.2
    elif lang.startswith("es"):
        long, short = length > english * 1.6 + 12, english >= 25 and length < english * 0.5
    else:
        return 0
    return 1 if long else (-1 if short else 0)


def looks_shifted(source, output, lang):
    """A translation far too long or short for its English usually holds a
    neighbouring cue's words."""
    return length_misfit(source, output, lang) != 0


def validate(source, output, lang):
    """Return None if the translation is acceptable, else a rejection reason."""
    output = output.strip()
    if not output:
        return "empty_output"
    if "-->" in output or re.search(r"(?im)^\s*```|</?think>|\[(?:target|previous context)", output) or is_junk(output):
        return "unexpected_formatting"
    if re.search(r"(?m)^\s*\d+\s*$", output):
        return "cue_number_in_output"
    if cantonese_source(lang):
        # A line may come back as it went in: much of what is said in
        # Cantonese is written the same way. An answer in another language
        # (a translation into English, an explanation) is not that line.
        if len(re.findall(_CJK, source)) >= 2 and not re.search(_CJK, output):
            return "missing_target_script"
        return None
    if foreign_transcript():
        return validate_foreign(source, output, lang)
    # Only treat a cue as untranslated when it is genuine English sentence
    # text. Names, acronyms, interjections and cognates legitimately survive.
    if english_markers(source) < MIN_MARKERS:
        return None
    if lang == "zh" and not re.search(_CJK, output):
        return "missing_target_script"
    src_words = re.findall(r"[a-z]+", source.casefold())
    out_words = re.findall(r"[a-z]+", output.casefold())
    if src_words == out_words:
        return "substantial_dialogue_unchanged"
    return None


def _strip_tags(text):
    return re.sub(r"\{[^}]*\}|<[^>]+>", "", text).strip()


# The watermark before the rename ("Brought to you by Fine ChAInesium"),
# whatever became of its {\an8} tag (a BEL where "\a" was, or "{n8}") or its
# words (older translations translated it). Same as subtitle_tidy.LEGACY_WATERMARK.
LEGACY_WATERMARK = re.compile(r"fine\s*chainesium", re.I)


def is_passthrough(source):
    """The PlexMind watermark cue is copied verbatim, never sent to the LLM."""
    # Same rule lib.sh uses to find an existing watermark: WATERMARK_SEARCH
    # appears in the cue, or the cue is exactly WATERMARK_TEXT. The raw cue is
    # searched too (like lib.sh's grep -F): a legacy "{\an8<i>...</i>}"
    # watermark is a single override block, so its stripped text is empty.
    text = _strip_tags(source).casefold()
    search = (os.getenv("WATERMARK_SEARCH") or "PlexMind").strip().casefold()
    watermark = _strip_tags(os.getenv("WATERMARK_TEXT", "")).casefold()
    return bool((search and (search in source.casefold() or search in text))
                or (text and text == watermark) or LEGACY_WATERMARK.search(source))


def read_cue(path):
    """Return (number, timestamp, dialogue) of a chunk file written by translate.sh."""
    with open(path, encoding="utf-8", errors="strict") as handle:
        lines = handle.read().rstrip("\n").split("\n")
    return lines[0], (lines[1] if len(lines) > 1 else ""), "\n".join(lines[2:])


def normalize_item(text):
    """Drop blank lines: inside an SRT cue they would end the cue early."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line for line in lines if line.strip())


def parse_batch(content, count):
    """Return (items, None) for a JSON array of `count` strings, else (None, reason)."""
    text = re.sub(r"(?s)^\s*<think>.*?</think>", "", content).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    try:
        items = json.loads(text)
    except ValueError:
        return None, "invalid_json"
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        return None, "not_a_string_array"
    if len(items) != count:
        return None, f"item_count_{len(items)}_of_{count}"
    return items, None


def unicode_problem(text):
    """json.loads turns a "\\ud83c" escape into a lone surrogate, which has no
    UTF-8 form; such an item is rejected rather than written as '?'."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return "invalid_unicode"
    return None


def validate_batch(sources, content, lang):
    """Return (items, reasons) with reasons[i] None for each accepted item,
    or (None, reason) when the reply cannot be used at all."""
    items, reason = parse_batch(content, len(sources))
    if reason:
        return None, reason
    items = [normalize_item(item) for item in items]
    if any(is_junk(item) for item in items):
        return None, "shifted_or_junk_items"
    # A real shift moves words between neighbours: one line too long next to
    # one too short. That condemns the whole reply. One odd or empty line on
    # its own does not: only it is redone (rejecting the batch for it threw
    # away hundreds of good translations a day).
    fits = [length_misfit(source, item, lang) for source, item in zip(sources, items)]
    if any(a and b and a != b for a, b in zip(fits, fits[1:])):
        return None, "shifted_or_junk_items"
    return items, [("length_out_of_range" if fit else None) or unicode_problem(item) or validate(source, item, lang)
                   for source, item, fit in zip(sources, items, fits)]


PAUSE_SECONDS = 2.0     # a gap this long between cues ends the thought
# Chinese full stops too: a Cantonese transcript is a source as well.
_SENTENCE_END = re.compile(r"""(?<!\.\.)[.?!♪。？！]["'”’)\]」』）]*$""")


def _seconds(stamp):
    match = re.match(r"\s*(\d+):(\d+):(\d+)[,.](\d+)", stamp)
    return (int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3]) + int(match[4]) / 1000) if match else None


def sentence_ends(cues):
    """For each (number, timestamp, dialogue): may a batch stop after this cue?
    A trailing "..." usually runs on into the next cue, so it does not count."""
    ends = []
    for index, (_, timestamp, dialogue) in enumerate(cues):
        if index + 1 == len(cues) or _SENTENCE_END.search(_strip_tags(dialogue).rstrip()):
            ends.append(True)
            continue
        finish = _seconds(timestamp.split("-->")[-1]) if "-->" in timestamp else None
        following = _seconds(cues[index + 1][1])
        ends.append(finish is not None and following is not None and following - finish >= PAUSE_SECONDS)
    return ends


def recent_pairs(temp_path, cues):
    """English and finished translation of CUES, matched by cue number."""
    finished = {}
    try:
        with open(temp_path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 8192))
            tail = handle.read().decode("utf-8", "ignore")
    except OSError:
        tail = ""
    for block in re.split(r"\n{2,}", tail.replace("\r\n", "\n")):
        lines = block.strip("\n").split("\n")
        if len(lines) >= 3 and "-->" in lines[1]:
            finished[lines[0].strip()] = " / ".join(lines[2:])
    output = []
    spoken = "Cantonese" if cantonese_source() else ("Source" if foreign_transcript() else "English")
    for number, _, dialogue in cues:
        source = " / ".join(dialogue.split("\n"))
        output.append(f"{spoken}: {source}")
        translation = finished.get(number.strip())
        if translation and translation != source:   # a line that fell back teaches nothing
            output.append(f"Translation: {translation}")
    return "\n".join(output)


def main(argv):
    if len(argv) >= 3 and argv[1] == "sentence-ends":
        for ends in sentence_ends([read_cue(path) for path in argv[2:]]):
            print(1 if ends else 0)
        return 0
    if len(argv) >= 4 and argv[1] == "recent":
        print(recent_pairs(argv[2], [read_cue(path) for path in argv[3:]]))
        return 0
    if len(argv) == 5 and argv[1] == "validate":
        with open(argv[3], encoding="utf-8", errors="strict") as handle:
            reason = validate(argv[2], handle.read(), argv[4])
        print(reason or "ok")
        return 1 if reason else 0
    if len(argv) == 3 and argv[1] == "passthrough":
        return 0 if is_passthrough(argv[2]) else 1
    if len(argv) >= 3 and argv[1] == "classify":
        for path in argv[2:]:
            print("passthrough" if is_passthrough(read_cue(path)[2]) else "translate")
        return 0
    if len(argv) >= 3 and argv[1] == "batch-sources":
        print(json.dumps([read_cue(path)[2] for path in argv[2:]], ensure_ascii=False))
        return 0
    if len(argv) >= 6 and argv[1] == "batch-validate":
        content_path, lang, out_dir = argv[2:5]
        cues = [read_cue(path) for path in argv[5:]]
        with open(content_path, encoding="utf-8", errors="strict") as handle:
            items, reasons = validate_batch([cue[2] for cue in cues], handle.read(), lang)
        if items is None:
            print(reasons)
            return 3
        rejected = []
        for index, ((number, timestamp, _), item, reason) in enumerate(zip(cues, items, reasons)):
            if reason:
                rejected.append(f"{number} ({reason})")
                continue
            # Renamed into place, so a write that fails never leaves a partial cue.
            path = os.path.join(out_dir, f"{index}.cue")
            with open(f"{path}.tmp", "w", encoding="utf-8", newline="") as handle:
                handle.write(f"{number}\n{timestamp}\n{item}\n\n")
            os.replace(f"{path}.tmp", path)
        if not rejected:
            return 0
        print(f"{len(cues) - len(rejected)}/{len(cues)} accepted; rejected cue(s) {', '.join(rejected)}")
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
