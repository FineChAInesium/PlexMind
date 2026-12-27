"""
Subtitle lines from timed words, and the answer formats of the Whisper web
service PlexMind calls.

Cohere Transcribe 2 and Qwen3-ASR (with its aligner) return a text and a time
for each word or character, but no subtitle lines. build_lines() cuts the text
into lines at sentence ends, at pauses and before a line grows too long, and
keeps the punctuation the model wrote.

Pure Python: no model and no GPU, so it is tested on its own.
"""
from __future__ import annotations

import json
import re
import unicodedata

# Written without spaces between words (Whisper's own list).
NO_SPACE = {"ja", "zh", "yue", "th", "lo", "my"}

# The JSON answer names the language in full, the way Whisper does.
LANGUAGE_NAMES = {
    "en": "english", "zh": "chinese", "de": "german", "es": "spanish", "ru": "russian", "ko": "korean",
    "fr": "french", "ja": "japanese", "pt": "portuguese", "tr": "turkish", "pl": "polish", "ca": "catalan",
    "nl": "dutch", "ar": "arabic", "sv": "swedish", "it": "italian", "id": "indonesian", "hi": "hindi",
    "fi": "finnish", "vi": "vietnamese", "he": "hebrew", "uk": "ukrainian", "el": "greek", "ms": "malay",
    "cs": "czech", "ro": "romanian", "da": "danish", "hu": "hungarian", "ta": "tamil", "no": "norwegian",
    "th": "thai", "ur": "urdu", "hr": "croatian", "bg": "bulgarian", "lt": "lithuanian", "la": "latin",
    "mi": "maori", "ml": "malayalam", "cy": "welsh", "sk": "slovak", "te": "telugu", "fa": "persian",
    "lv": "latvian", "bn": "bengali", "sr": "serbian", "az": "azerbaijani", "sl": "slovenian", "kn": "kannada",
    "et": "estonian", "mk": "macedonian", "br": "breton", "eu": "basque", "is": "icelandic", "hy": "armenian",
    "ne": "nepali", "mn": "mongolian", "bs": "bosnian", "kk": "kazakh", "sq": "albanian", "sw": "swahili",
    "gl": "galician", "mr": "marathi", "pa": "punjabi", "si": "sinhala", "km": "khmer", "sn": "shona",
    "yo": "yoruba", "so": "somali", "af": "afrikaans", "oc": "occitan", "ka": "georgian", "be": "belarusian",
    "tg": "tajik", "sd": "sindhi", "gu": "gujarati", "am": "amharic", "yi": "yiddish", "lo": "lao",
    "uz": "uzbek", "fo": "faroese", "ht": "haitian creole", "ps": "pashto", "tk": "turkmen", "nn": "nynorsk",
    "mt": "maltese", "sa": "sanskrit", "lb": "luxembourgish", "my": "myanmar", "bo": "tibetan", "tl": "tagalog",
    "mg": "malagasy", "as": "assamese", "tt": "tatar", "haw": "hawaiian", "ln": "lingala", "ha": "hausa",
    "ba": "bashkir", "jw": "javanese", "su": "sundanese", "yue": "cantonese",
}

SENTENCE_END = ".!?…。！？"
CLAUSE_END = ",;:，、；：—"
CLOSERS = "\"'”’」』）)]》"
ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "st", "jr", "sr", "vs", "prof", "lt", "sgt", "capt", "mt", "no"}

# Where a line is cut. "pause" ends a line whatever the text says; a clause
# end (a comma) ends one only once the line is "clause_chars" long.
# "max_word" is the longest one word (or one Chinese character) is believed
# to last; a longer one is an aligner's slip and is given the "usual" length.
RULES = {
    True: {"max_chars": 84, "max_seconds": 7.0, "pause": 0.8, "clause_chars": 60, "window": 80,    # words with spaces
           "max_word": 3.0, "usual": 0.4},
    False: {"max_chars": 22, "max_seconds": 6.0, "pause": 0.6, "clause_chars": 7, "window": 16,    # Chinese, Japanese
            "max_word": 1.5, "usual": 0.3},
}
ADJOINING = 0.3   # seconds: two words this close were timed as one run of speech
LINGER = 0.2      # seconds a line stays up after its last word, when the next line leaves room
MIN_GAP = 0.04    # seconds kept between two lines

# A "lone" line: one word, or up to three characters where words have no
# spaces. One that stands ALONE seconds from the lines on both sides, with no
# voice at its moment, is a word the aligner timed apart from its sentence,
# and settle() puts it back. No voice is not enough by itself: a voice
# detector misses some short, quiet words that were really said, and those sit
# close to other speech.
LONE = {True: 1, False: 3}
ALONE = 1.5
LEAD = 0.2        # seconds before the first heard word that a line may start
# Sounds a person makes that are not words. People who write subtitles leave
# them out; a lone one with no voice at its moment is left out here too.
SOUNDS = frozenset("嗯啊哎呀哦唉呃诶哼噢呵额")


def spaced(language: str) -> bool:
    return (language or "").lower() not in NO_SPACE


# --- words and the text they belong to ----------------------------------------

FAR = 4000        # letters looked through for a word that is not where it is expected
SURE = 8          # letters that have to agree in a row before a place that far away is believed


def _low(ch: str) -> str:
    small = ch.lower()
    return small if len(small) == 1 else ch


def _letters(piece: str) -> str:
    """The letters and digits of PIECE, in lower case. An aligner times a word
    without the marks inside it: "U.S." comes back as "US", "peut-être" as
    "peutêtre". The letters are what a timed word and the text have in common."""
    return "".join(_low(ch) for ch in piece if ch.isalnum())


def _further(letters: str, timed: list[tuple], n: int, at: int) -> int:
    """Where word N stands in LETTERS when it is not where it is expected:
    the place, up to FAR letters on, where it and the words after it stand in
    a row, SURE letters of them at least. One short word would be found in
    the wrong place; -1 when the row is found nowhere."""
    row, k = "", n
    while k < len(timed) and len(row) < SURE and k < n + 8:
        row += timed[k][1]
        k += 1
    return letters.find(row, at, at + FAR) if len(row) >= SURE else -1


def _timed(words: list[dict]) -> list[tuple]:
    """(the word, its letters, start, end) for every word that has a time."""
    out = []
    for word in words or []:
        raw = str(word.get("w") or "").strip()
        try:
            start = float(word["s"])
            end = max(start, float(word.get("e", start)))
        except (KeyError, TypeError, ValueError):
            continue
        if raw:
            out.append((raw, _letters(raw), start, end))
    return out


MARK_RUN = 10     # this many marks in a row are a model caught in a loop, not something that was said


def _mark(ch: str) -> bool:
    """Punctuation or a symbol: not a letter, a digit, a space, or a sign that
    belongs to the letter before it (Thai and Hindi vowel signs)."""
    return not (ch.isalnum() or ch.isspace() or unicodedata.category(ch).startswith("M"))


def without_mark_runs(text: str, language: str = "en") -> str:
    """TEXT without its runs of MARK_RUN or more marks (spaces between the
    marks do not end a run). A model can fall into a loop: Cohere wrote two
    characters of a Japanese sentence and then "》《" 250 times, and the run
    went on screen with the word before it. Six dots or "?!?!" are left
    alone, and so is the rest of the text."""
    out, i = [], 0
    while i < len(text):
        if not _mark(text[i]):
            out.append(text[i])
            i += 1
            continue
        j, last, count = i, i, 0
        while j < len(text) and (_mark(text[j]) or text[j].isspace()):
            if _mark(text[j]):
                count, last = count + 1, j
            j += 1
        out.append((" " if spaced(language) else "") if count >= MARK_RUN else text[i:last + 1])
        i = last + 1
    return "".join(out)


def unplaced(text: str, words: list[dict], language: str = "en") -> tuple[int, int]:
    """(timed words that found no place in TEXT, timed words in all). A few
    are usual; many say the text and the times do not belong together."""
    total = len(_timed(words))
    if not (text or "").strip() or not total:
        return 0, total
    return max(0, total - len(attach(text, words, language))), total


def attach(text: str, words: list[dict], language: str = "en") -> list[dict]:
    """The timed WORDS as stretches of TEXT, in order, so that each keeps the
    punctuation the model wrote around it. A word is looked for by its letters
    and digits (see _letters), so the marks inside it do not hide it. A word
    that is not in TEXT where it is expected gives its time to the word before
    it. The text is not changed, but for a run of one mark written over and
    over, which is left out (see without_mark_runs). Returns [{"text", "s", "e"}].

    A word that is missed must not cost the words after it: the place in the
    text is found again further on (see _further). Before, a word with a
    hyphen that was longer than the window (timed without its hyphen, so not
    found as it is written) left every later word looked for in the wrong
    place. In a film in Chinese and English the lines stopped after 37
    minutes, and the rest of the film's text ended up on the last word that
    was found."""
    text = without_mark_runs(text or "", language)
    spots =[i for i, ch in enumerate(text) if ch.isalnum()]     # where the text's letters and digits are
    letters = "".join(_low(text[i]) for i in spots)
    window = RULES[spaced(language)]["window"]
    timed = _timed(words)
    found, at = [], 0                     # AT counts the text's letters
    for n, (raw, kept, start, end) in enumerate(timed):
        if found:
            start = max(start, found[-1]["s"])
            end = max(end, start)
        here = spots[at] if at < len(spots) else len(text)       # the next letter of the text
        spot = -1
        if kept:
            where = letters.find(kept, at, at + window + len(kept))
            if where < 0:
                where = _further(letters, timed, n, at)
            if where >= 0:
                spot, at = spots[where], where + len(kept)
                lead = len(raw) - len(raw.lstrip("".join(ch for ch in raw if not ch.isalnum())))
                if (lead and text[max(0, spot - lead):spot] == raw[:lead]
                        and (not found or spot - lead > found[-1]["at"])):
                    spot -= lead          # a mark the word itself begins with: 'cause
        else:
            # A mark timed as a word of its own: its place is among the marks
            # between the last letter that was found and the next one.
            behind = spots[at - 1] + 1 if at else 0
            if found:
                behind = max(behind, found[-1]["at"] + 1)
            spot = text.find(raw, behind, here)
        if spot < 0:
            if found:
                found[-1]["e"] = max(found[-1]["e"], end)
            continue
        found.append({"at": spot, "s": start, "e": end})
    if not found:
        # Times without a text to put them in: the words are all there is.
        joiner = " " if spaced(language) else ""
        return [{"text": str(w.get("w") or "").strip() + joiner, "s": float(w["s"]), "e": max(float(w["s"]), float(w.get("e", w["s"])))}
                for w in words or [] if str(w.get("w") or "").strip() and "s" in w]
    out = []
    for n, item in enumerate(found):
        begin = 0 if n == 0 else item["at"]
        finish = found[n + 1]["at"] if n + 1 < len(found) else len(text)
        out.append({"text": text[begin:finish], "s": item["s"], "e": item["e"]})
    return out


def _last_mark(piece: str) -> str:
    stripped = piece.rstrip().rstrip(CLOSERS).rstrip()
    return stripped[-1] if stripped else ""


def ends_sentence(piece: str) -> bool:
    mark = _last_mark(piece)
    if not mark or mark not in SENTENCE_END:
        return False
    if mark == ".":
        word = re.findall(r"([A-Za-z]+)\.[\"'”’)\]]*\s*$", piece)
        if word and (word[-1].lower() in ABBREVIATIONS or (len(word[-1]) == 1 and word[-1].isupper())):
            return False          # "Dr. Cox", "J. D."
    return True


def ends_clause(piece: str) -> bool:
    mark = _last_mark(piece)
    return bool(mark) and mark in CLAUSE_END


def repair(tokens: list[dict], language: str, duration: float | None = None) -> list[dict]:
    """TOKENS with the aligner's slips put right. An aligner now and then
    stretches one word over the silence beside it (a single character that
    lasts ten seconds) or times the last words after the end of the audio.
    A stretched word gets a usual length, at the far end of its stretch when
    the sentence goes on straight after it, so that it stays with the words it
    belongs to. Words timed after the end follow the word before them."""
    rules = RULES[spaced(language)]

    def usual(token: dict) -> float:
        if spaced(language):
            return rules["usual"]
        return min(rules["max_word"], max(rules["usual"], 0.25 * len(re.findall(r"\w", token["text"]))))

    out = [dict(t) for t in tokens]
    lost = [False] * len(out)
    if duration and duration > 0:
        for n, t in enumerate(out):
            lost[n] = n > 0 and t["s"] >= duration
            t["s"] = max(0.0, min(t["s"], duration - 0.05))
            t["e"] = max(t["s"], min(t["e"], duration))
    for n in range(len(out) - 1, -1, -1):       # from the end: a run of stretched words moves together
        t = out[n]
        if lost[n] or t["e"] - t["s"] <= rules["max_word"]:
            continue
        after = out[n + 1] if n + 1 < len(out) and not lost[n + 1] else None
        goes_on = (after is not None and tokens[n + 1]["s"] - tokens[n]["e"] <= ADJOINING
                   and not ends_sentence(t["text"]) and not ends_clause(t["text"]))
        if goes_on:
            t["e"] = max(t["s"], after["s"] - 0.02)
            t["s"] = max(t["s"], t["e"] - usual(t))
        else:
            t["e"] = t["s"] + usual(t)
    for n, t in enumerate(out):
        if lost[n]:
            t["s"] = min(out[n - 1]["e"] + 0.02, duration - 0.05)
            t["e"] = min(t["s"] + usual(t), duration)
    return out


def _text(tokens: list[dict], language: str) -> str:
    text = re.sub(r"\s+", " ", "".join(t["text"] for t in tokens)).strip()
    if not spaced(language):
        # Chinese subtitles end a line without its comma or full stop.
        text = text.rstrip("，。、；：,;: ")
    return text


def _cut(tokens: list[dict], language: str) -> list[list[dict]]:
    rules = RULES[spaced(language)]
    lines, current = [], []

    def length(items):
        return len(_text(items, language))

    for n, token in enumerate(tokens):
        current.append(token)
        if n + 1 == len(tokens):
            break
        following = tokens[n + 1]
        gap = following["s"] - token["e"]
        size = length(current)
        if gap >= rules["pause"] or ends_sentence(token["text"]):
            lines.append(current)
            current = []
        elif ends_clause(token["text"]) and size >= rules["clause_chars"]:
            lines.append(current)
            current = []
        elif (length(current + [following]) > rules["max_chars"]
              or following["e"] - current[0]["s"] > rules["max_seconds"]):
            # The line is full. Cut at its last comma if that leaves a fair
            # first half, else here.
            at = next((k for k in range(len(current) - 2, -1, -1)
                       if ends_clause(current[k]["text"]) and length(current[:k + 1]) >= 0.4 * size), None)
            if at is None:
                lines.append(current)
                current = []
            else:
                lines.append(current[:at + 1])
                current = current[at + 1:]
    if current:
        lines.append(current)
    return lines


def heard(speech: list, begin: float, finish: float) -> float:
    """Seconds of voice between BEGIN and FINISH; SPEECH is [(start, end), ...]."""
    return sum(max(0.0, min(finish, end) - max(begin, start)) for start, end in speech if end > begin and start < finish)


def _size(tokens: list[dict], language: str) -> int:
    body = "".join(t["text"] for t in tokens)
    return len(re.findall(r"\w+" if spaced(language) else r"\w", body))


def _is_lone(tokens: list[dict], language: str) -> bool:
    return 0 < _size(tokens, language) <= LONE[spaced(language)]


def _open(text: str) -> bool:
    """No mark at its end: the sentence goes on."""
    return not ends_sentence(text) and not ends_clause(text)


def _sound(tokens: list[dict]) -> bool:
    return all(ch in SOUNDS for ch in re.findall(r"\w", "".join(t["text"] for t in tokens)))


def _suspects(cut: list[list[dict]], language: str) -> dict[int, str]:
    """Which lines of CUT may be a word the aligner timed apart from its
    sentence, by what would be done with each: "ahead" (it opens the next
    line), "back" (it closes the line before) or "drop" (a sound that is a
    sentence of its own). The voice detector has the last word (see settle)."""
    found = {}
    for k, line in enumerate(cut):
        if not _is_lone(line, language):
            continue
        last = line[-1]["text"]
        before = line[0]["s"] - max(t["e"] for t in cut[k - 1]) if k else ALONE
        after = cut[k + 1][0]["s"] - max(t["e"] for t in line) if k + 1 < len(cut) else ALONE
        alone = before >= ALONE and after >= ALONE
        behind = cut[k - 1][-1]["text"] if k else "."
        if alone and _open(last):
            found[k] = "ahead"
        elif alone and ends_sentence(last) and _open(behind):
            found[k] = "back"
        elif ends_sentence(last) and not _open(behind) and _sound(line):
            found[k] = "drop"
    return found


def has_lone(text: str, words: list[dict], language: str, duration: float | None = None) -> bool:
    """Whether the lines cut from TEXT hold one that may be a word timed apart
    from its sentence: only then is the voice detector worth asking."""
    return bool(_suspects(_cut(repair(attach(text, words, language), language, duration), language), language))


def settle(cut: list[list[dict]], language: str, speech: list) -> list[list[dict]]:
    """The lines of CUT with their lone words put back. An aligner now and
    then leaves the first or the last word of a sentence in the middle of a
    pause, where it shows as a line of one character while nobody speaks.
    The order of the text is right even where a time is not. So a lone line
    that stands alone in a pause, with no voice at its moment (SPEECH is
    where a voice is heard), goes by the punctuation the model wrote:

      no mark at its end                  it opens the next line
      it ends a sentence the line
      before left with no mark            it closes the line before
      a sound (mm, ah) that is a
      sentence of its own, alone or not   it is left out

    Everything else stays where it is: a word that is a sentence or a clause
    of its own ("Fine.", "You,"), and any lone line close to other speech,
    which is more often a quiet word the voice detector missed.
    """
    usual = RULES[spaced(language)]["usual"]
    suspects = _suspects(cut, language)
    out: list[list[dict]] = []
    carry: list[dict] = []
    for k, line in enumerate(cut):
        what = suspects.get(k)
        if what and heard(speech, line[0]["s"] - 0.25, max(t["e"] for t in line) + 0.25) >= 0.1:
            what = None                 # somebody speaks there
        carried = bool(carry)
        if carry:
            first = line[0]["s"]
            floor = out[-1][-1]["e"] + MIN_GAP if out else 0.0
            begin = min(first, max(floor, first - LEAD))
            step = (first - begin) / len(carry)
            line = [dict(t, s=begin + n * step, e=begin + (n + 1) * step) for n, t in enumerate(carry)] + line
            carry = []
        if what == "ahead":
            carry = line
        elif what == "back" and out and not carried:
            at = out[-1][-1]["e"]
            out[-1] = out[-1] + [dict(t, s=at, e=at + usual) for t in line]     # a new list: CUT is left as it was
        elif what == "drop" and not carried:
            continue
        else:
            out.append(line)
    if carry:
        out.append(carry)           # nothing follows it: it stays where it was
    return out


def build_lines(text: str, words: list[dict], language: str, duration: float | None = None,
                linger: float = LINGER, speech: list | None = None) -> list[dict]:
    """Subtitle lines [{"start", "end", "text", "words"}] from a transcript
    and the time of each of its words. With SPEECH, where a voice is heard in
    the audio as [(start, end), ...], lone words are put back with their
    sentence (see settle)."""
    cut = _cut(repair(attach(text, words, language), language, duration), language)
    if speech is not None:
        cut = settle(cut, language, speech)
    segments = []
    for line in cut:
        body = _text(line, language)
        if not re.search(r"\w", body):
            continue                      # punctuation alone
        start = line[0]["s"]
        end = max(start + 0.05, max(t["e"] for t in line))
        segments.append({
            "start": start, "end": end, "text": body,
            "words": [{"word": t["text"].strip(), "start": t["s"], "end": t["e"]} for t in line if t["text"].strip()],
        })
    for here, after in zip(segments, segments[1:]):
        room = after["start"] - MIN_GAP
        if room >= here["end"]:
            here["end"] = min(here["end"] + linger, room)
        elif room > here["start"] + 0.1:
            here["end"] = room            # two lines' words overlapped
    if segments:
        last = segments[-1]["end"] + linger
        segments[-1]["end"] = min(last, max(duration, segments[-1]["end"])) if duration else last
    return segments


def gaps(segments: list[dict], duration: float, least: float) -> list[tuple[float, float]]:
    """Stretches of at least LEAST seconds with no line in them."""
    out, at = [], 0.0
    for segment in sorted(segments, key=lambda s: s["start"]):
        if segment["start"] - at >= least:
            out.append((at, segment["start"]))
        at = max(at, segment["end"])
    if duration - at >= least:
        out.append((at, duration))
    return out


def shift(segments: list[dict], by: float) -> list[dict]:
    """SEGMENTS, the lines of a piece of the audio, at their times in the whole."""
    return [{**s, "start": s["start"] + by, "end": s["end"] + by,
             "words": [{**w, "start": w["start"] + by, "end": w["end"] + by} for w in s.get("words") or []]}
            for s in segments]


def merge(segments: list[dict], extra: list[dict]) -> list[dict]:
    """SEGMENTS with the lines of EXTRA that do not run into one of them."""
    out = list(segments)
    for line in extra:
        if all(line["end"] <= s["start"] or line["start"] >= s["end"] for s in out):
            out.append(line)
    return sorted(out, key=lambda s: s["start"])


# --- the answer formats --------------------------------------------------------

def stamp(seconds: float, marker: str = ",", hours: bool = True) -> str:
    ms = max(0, int(round(float(seconds) * 1000.0)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    clock = f"{m:02d}:{s:02d}{marker}{ms:03d}"
    return f"{h:02d}:{clock}" if hours or h else clock


def _line(segment: dict) -> str:
    return str(segment.get("text") or "").strip().replace("-->", "->")


def to_srt(segments: list[dict]) -> str:
    return "".join(f"{n}\n{stamp(s['start'])} --> {stamp(s['end'])}\n{_line(s)}\n\n" for n, s in enumerate(segments, 1))


def to_vtt(segments: list[dict]) -> str:
    return "WEBVTT\n\n" + "".join(
        f"{stamp(s['start'], '.', False)} --> {stamp(s['end'], '.', False)}\n{_line(s)}\n\n" for s in segments)


def to_txt(segments: list[dict]) -> str:
    return "".join(f"{_line(s)}\n" for s in segments)


def to_tsv(segments: list[dict]) -> str:
    rows = (f"{round(1000 * s['start'])}\t{round(1000 * s['end'])}\t{_line(s).replace(chr(9), ' ')}\n" for s in segments)
    return "start\tend\ttext\n" + "".join(rows)


def join_text(segments: list[dict], language: str) -> str:
    return ("" if not spaced(language) else " ").join(str(s.get("text") or "").strip() for s in segments)


def to_json(result: dict) -> str:
    """The JSON the Whisper web service answers with: the segments without
    their words, and the words of all segments in one list."""
    language = result.get("language") or ""
    segments, words = [], []
    for n, segment in enumerate(result.get("segments") or []):
        segments.append({
            "id": segment.get("id", n), "seek": segment.get("seek", 0),
            "start": segment["start"], "end": segment["end"], "text": segment.get("text") or "",
            "tokens": segment.get("tokens", []), "temperature": segment.get("temperature", 0.0),
            "avg_logprob": segment.get("avg_logprob", 0.0),
            "compression_ratio": segment.get("compression_ratio", 0.0),
            "no_speech_prob": segment.get("no_speech_prob", 0.0),
        })
        last = segment["start"]
        for word in segment.get("words") or []:
            begin = word.get("start", last)
            finish = word.get("end", begin)
            words.append({"word": str(word.get("word") or "").strip(), "start": begin, "end": finish,
                          "probability": word.get("probability", 0.0)})
            last = finish
    answer = {
        "task": result.get("task") or "transcribe",
        "language": LANGUAGE_NAMES.get(language, language),
        "duration": result.get("duration") or 0.0,
        "text": join_text(result.get("segments") or [], language),
        "segments": segments,
    }
    if words:
        answer["words"] = words
    return json.dumps(answer, ensure_ascii=False)


WRITERS = {"srt": to_srt, "vtt": to_vtt, "txt": to_txt, "tsv": to_tsv}
MEDIA_TYPES = {"txt": "text/plain", "vtt": "text/vtt", "srt": "text/plain", "tsv": "text/tab-separated-values",
               "json": "application/json"}


def timed_by_words(segments: list[dict], language: str) -> list[dict]:
    """Whisper's lines the way the Whisper web service writes them when it was
    asked for word times: each line runs from its first word to its last."""
    if not segments or not segments[0].get("words"):
        return segments
    out = []
    for segment in segments:
        words = segment.get("words") or [{"word": segment.get("text") or "", "start": segment["start"], "end": segment["end"]}]
        parts = [str(w.get("word") or "") for w in words]
        if spaced(language):
            parts = [p if p.startswith(" ") else " " + p for p in parts]
        out.append({"start": words[0].get("start", segment["start"]), "end": words[-1].get("end", segment["end"]),
                    "text": "".join(parts).strip()})
    return out


def format_result(result: dict, output: str) -> str:
    """RESULT is {"task", "language", "duration", "segments"}; "whisper": True
    marks lines that are Whisper's own."""
    if output == "json":
        return to_json(result)
    segments = result.get("segments") or []
    if result.get("whisper"):
        segments = timed_by_words(segments, result.get("language") or "")
    return WRITERS[output](segments)
