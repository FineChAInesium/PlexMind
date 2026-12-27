#!/usr/bin/env python3
"""
Post-processing for Whisper transcripts, between Whisper and the readability
formatter.

  whisper_cues.py resegment SRT
      Whisper cuts its subtitle every few seconds wherever it likes, so one
      line can hold two people ("Hey. How's he doing? Well, he was admitted
      ... but his white") and a sentence can break across lines. Rebuild the
      lines from the text instead: join continuous speech, cut it at sentence
      ends, and give each sentence the part of the time its share of the text
      takes. Speakers change at a sentence end or a pause almost always, so
      this separates most conversations. A line in a script written without
      spaces (Chinese, Japanese, Thai) stays as the speech model cut it.
      Prints how many stretches of speech were rebuilt.

  whisper_cues.py marks SRT
      A speech model can fall into a loop and write one mark hundreds of
      times. Take every run of ten or more marks out of its line, and drop a
      line that has no letter or digit left. Prints how many lines changed.

  whisper_cues.py foreign SRT VIDEO AUDIO_MAP WHISPER_URL
      An English transcript of an English dub can keep lines spoken in
      another language as they were said (Carla's Spanish in Scrubs). Find
      those lines and have Whisper translate that stretch of audio into
      English, keeping the timing. Prints how many lines were translated.

  whisper_cues.py stuck SRT [SECONDS]
      Whisper can get stuck: it hears music where the file begins, writes a
      stock line ("Thank you for watching"), and because each stretch of
      audio is given the text before it, writes that line to the end. Prints
      the length in seconds of the longest stretch in which three or more
      lines in a row say the same thing for SECONDS (default 120) or longer;
      0 when there is none. Changes nothing.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import unicodedata
import urllib.request
import uuid

GAP = 0.5                 # seconds of silence that end a stretch of speech
ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "st", "jr", "sr", "vs", "prof", "lt", "sgt", "capt", "mt", "no"}


# --- SRT ---------------------------------------------------------------------

def _seconds(stamp: str) -> float:
    h, m, s = stamp.strip().replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def _stamp(value: float) -> str:
    ms = max(0, int(round(value * 1000)))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def parse(text: str) -> list[dict]:
    cues = []
    for block in re.split(r"\n{2,}", text.replace("\r\n", "\n").replace("\r", "\n").strip()):
        lines = block.strip().split("\n")
        at = next((i for i, line in enumerate(lines) if " --> " in line), None)
        if at is None:
            continue
        try:
            start, end = (_seconds(p.split()[0]) for p in lines[at].split(" --> ", 1))
        except (ValueError, IndexError):
            continue
        body = " ".join(line.strip() for line in lines[at + 1:] if line.strip())
        if body:
            cues.append({"start": start, "end": max(end, start + 0.001), "text": body})
    return cues


def render(cues: list[dict]) -> str:
    return "".join(f"{n}\n{_stamp(c['start'])} --> {_stamp(c['end'])}\n{c['text']}\n\n" for n, c in enumerate(cues, 1))


# --- sentences ---------------------------------------------------------------

_END = re.compile(r"""([.?!…♪؟।]+["'”’)\]»]*)\s+""")
_OPENERS = "-\"'“‘(«♪"


def _begins_sentence(rest: str) -> bool:
    """Whether REST reads like the start of a sentence: after any quote marks
    comes a capital letter, a digit, or a letter of a script that has no
    capitals (Arabic, Korean, Hindi). A small letter goes on with the sentence
    before it ("etc. and so on"). The rule used to know A to Z and the Spanish
    capitals only, so in every other script a whole stretch of speech was one
    sentence."""
    for ch in rest:
        if ch in "¿¡":
            return True
        if ch not in _OPENERS:
            return ch.isdigit() or (ch.isalpha() and not ch.islower())
    return False


def sentences(text: str) -> list[tuple[int, int]]:
    """(start, end) character spans of the sentences in TEXT."""
    spans, begin = [], 0
    for match in _END.finditer(text):
        if not _begins_sentence(text[match.end():]):
            continue
        word = re.findall(r"([A-Za-z]+)\.$", text[begin:match.end(1)])
        if word and word[-1].lower() in ABBREVIATIONS:
            continue  # "Dr. Cox" is one sentence
        spans.append((begin, match.end(1)))
        begin = match.end()
    if begin < len(text):
        spans.append((begin, len(text)))
    return [(a, b) for a, b in spans if text[a:b].strip()]


# Scripts written without spaces between words: Thai and Lao, Burmese, Khmer,
# Japanese kana, Chinese characters.
_NO_SPACE = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff"
                       "\uf900-\ufaff\uff66-\uff9f\U00020000-\U0002fa1f]")


def no_space(text: str) -> bool:
    """True for a line in a script written without spaces: half its letters
    or more are of such a script."""
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and 2 * sum(1 for ch in letters if _NO_SPACE.match(ch)) >= len(letters)


def resegment(cues: list[dict]) -> tuple[list[dict], int]:
    """Cut continuous speech at sentence ends instead of Whisper's cut points.

    A line in a script written without spaces stays as it is. Joining such
    lines with a space and looking for ". Capital" found no sentence end in
    them, so a whole stretch of Chinese or Japanese became one line, which
    the readability step then cut by length: lines of 80 characters with
    spaces inside them, on screen for 15 seconds. The speech model's own
    lines are short and timed to the words."""
    out, changed, i = [], 0, 0
    kept = set()             # lines passed on as they came: their times are not touched either
    # Watermark, positioned or styled lines, and lines written without spaces.
    styled = lambda cue: "{\\" in cue["text"] or "<" in cue["text"] or no_space(cue["text"])
    while i < len(cues):
        stretch = [cues[i]]
        if styled(cues[i]):
            out.append(dict(cues[i]))
            kept.add(id(out[-1]))
            i += 1
            continue
        while i + 1 < len(cues) and not styled(cues[i + 1]) and cues[i + 1]["start"] - stretch[-1]["end"] <= GAP:
            i += 1
            stretch.append(cues[i])
        i += 1
        # Join the text, remembering where in time each character was said.
        text, anchors = "", []   # anchors: (char offset, time)
        for cue in stretch:
            if text:
                text += " "
            anchors.append((len(text), cue["start"]))
            text += cue["text"]
            anchors.append((len(text), cue["end"]))

        def time_at(pos: int) -> float:
            for (p0, t0), (p1, t1) in zip(anchors, anchors[1:]):
                if p0 <= pos <= p1:
                    return t0 if p1 == p0 else t0 + (t1 - t0) * (pos - p0) / (p1 - p0)
            return anchors[-1][1]

        pieces = [{"start": time_at(a), "end": time_at(b), "text": text[a:b].strip()} for a, b in sentences(text)]
        if [p["text"] for p in pieces] != [c["text"] for c in stretch]:
            changed += 1
        out.extend(p for p in pieces if p["text"])
    # Keep a hair of space between neighbours so no two lines overlap.
    for a, b in zip(out, out[1:]):
        if id(a) not in kept and b["start"] - a["end"] < 0.04:
            a["end"] = max(a["start"] + 0.2, b["start"] - 0.04)
    return out, changed


# --- one mark hundreds of times -------------------------------------------------

MARK_RUN = 10             # this many marks in a row are not something a person wrote


def _mark(ch: str) -> bool:
    """Punctuation or a symbol: not a letter, a digit, a space, or a sign that
    belongs to the letter before it (Thai and Hindi vowel signs)."""
    return not (ch.isalnum() or ch.isspace() or unicodedata.category(ch).startswith("M"))


def without_mark_runs(text: str) -> str:
    """TEXT without its runs of MARK_RUN or more marks (spaces between the
    marks do not end a run). A speech model can fall into a loop: one line of
    a Japanese episode was two characters and then "》《" 250 times, shown
    for a third of a second. Six dots or "?!?!" are left alone."""
    out, i, found = [], 0, False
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
        if count >= MARK_RUN:
            found = True
            out.append("" if no_space(text) else " ")
        else:
            out.append(text[i:last + 1])
        i = last + 1
    return re.sub(r"\s+", " ", "".join(out)).strip() if found else text


def drop_mark_runs(cues: list[dict]) -> tuple[list[dict], int]:
    """The cues without their runs of marks; a line with no letter or digit
    left is dropped. Returns the cues and how many lines changed."""
    out, changed = [], 0
    for cue in cues:
        text = without_mark_runs(cue["text"])
        if text == cue["text"]:
            out.append(cue)
            continue
        changed += 1
        if any(ch.isalnum() for ch in text):
            out.append({**cue, "text": text})
    return out, changed


# --- the same line over and over ----------------------------------------------

STUCK_LINES = 3           # this many lines in a row with the same words ...
STUCK_SECONDS = 120.0     # ... from the start of the first to the end of the last


def _words(text: str) -> str:
    """What a line says, for telling a repeat: no case, spaces or punctuation.
    Empty for a line with no words in it (a row of music notes)."""
    return re.sub(r"[\W_]+", "", text.lower())


def stuck_seconds(cues: list[dict], seconds: float = STUCK_SECONDS, lines: int = STUCK_LINES) -> float:
    """The length of the longest stretch in which the same line follows itself
    LINES times or more for SECONDS or longer; 0.0 when there is none. People
    do repeat themselves ("No! No! No!"), but not for two minutes."""
    worst, i = 0.0, 0
    while i < len(cues):
        said, j = _words(cues[i]["text"]), i
        while j + 1 < len(cues) and _words(cues[j + 1]["text"]) == said:
            j += 1
        span = cues[j]["end"] - cues[i]["start"]
        if said and j - i + 1 >= lines and span >= seconds:
            worst = max(worst, span)
        i = j + 1
    return worst


# --- lines in another language ------------------------------------------------

ENGLISH = set("""the and you your are is was were be been what this that these those with have has had
it its of to for not do does did we they them their there here about would could should will just know
think want from my our his her him she who why how when where which can i im ive ill id youre theyre
thats whats lets get got go going come okay yes yeah well right really very much sure please thank
thanks sorry hey oh no so if but all one me us an a on at in up out like now""".split())
FOREIGN = {
    "es": set("""que de el la los las y en un una por con es lo se mi tu me te pero más mas muy qué cómo
dónde donde estoy eres está esta estás tengo tienes quieres puedo puedes gracias señor señora señorita
hola sí bueno vamos mira oye para del al este eso todo nada porque también ahora aquí casado casada
hijo hija mamá papá mami papi dios ay usted ustedes nosotros ellos soy son hay fue tiene ese esa
cállate perdón lo siento amor corazón niño niña pasa muchachos chicos hombre mujer quién cuándo
sabes creo quiero bien mal tiempo dinero trabajo casa vida""".split()),
    "fr": set("""le la les des est je tu il elle nous vous pas que qui avec pour une mais oui non merci
bonjour cest très ça suis sont mon ma mes ton ta tes au aux ce cette où comment pourquoi""".split()),
    "de": set("""der die das und ist nicht ich du er sie wir ein eine mit auf für ja nein danke bitte
was wie warum wo bin bist sind mein dein hier jetzt auch aber noch schon""".split()),
    "it": set("""il lo la gli le che di è non sono sei per con una ciao grazie prego perché come dove
questo questa anche ma molto bene allora io tu lui lei noi voi""".split()),
    "pt": set("""que não você eu ele ela nós com para uma um obrigado obrigada sim olá então muito bem
está estou isso aqui agora também mas porque como onde""".split()),
}


def foreign_language(text: str) -> str | None:
    """The language of a line that is clearly not English, else None."""
    if re.search(r"[぀-ヿ㐀-鿿가-힯Ѐ-ӿ؀-ۿ]", text):
        return None  # other scripts: leave to the bilingual handling
    words = re.findall(r"[a-záéíóúñüàèìòùâêîôûçäöß']+", text.lower().replace("’", "'"))
    words = [w.replace("'", "") for w in words]
    if not words:
        return None
    english = sum(w in ENGLISH for w in words)
    best, score = None, 0
    for lang, vocabulary in FOREIGN.items():
        hits = sum(w in vocabulary for w in words)
        if hits > score:
            best, score = lang, hits
    marked = bool(re.search(r"[¿¡ñ]", text))
    share = 0.3 if marked else 0.4   # ¿ ¡ ñ are strong signs on their own
    if best and (score >= 2 or (marked and score >= 1 and len(words) >= 3)) and score > english * 1.5 and score >= len(words) * share:
        return best
    return None


def translate_slice(video: str, audio_map: str, start: float, end: float, lang: str, url: str) -> str:
    begin = max(0.0, start - 0.25)
    wav = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{begin:.2f}", "-t", f"{end - begin + 0.5:.2f}",
                          "-i", video, "-map", audio_map, "-ac", "1", "-ar", "16000", "-f", "wav", "-"],
                         capture_output=True, timeout=120).stdout
    if not wav:
        return ""
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio_file\"; filename=\"s.wav\"\r\n"
            "Content-Type: audio/wav\r\n\r\n").encode() + wav + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(f"{url}?task=translate&output=json&encode=true&language={lang}", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(request, timeout=300) as response:
        data = json.load(response)
    return " ".join(s.get("text", "").strip() for s in data.get("segments") or []).strip() or str(data.get("text", "")).strip()


def translate_foreign(cues: list[dict], translate) -> int:
    """Replace runs of non-English lines with TRANSLATE(start, end, lang)."""
    done, i = 0, 0
    while i < len(cues):
        lang = foreign_language(cues[i]["text"])
        if not lang:
            i += 1
            continue
        j = i
        while j + 1 < len(cues) and cues[j + 1]["start"] - cues[j]["end"] <= 2.0 and foreign_language(cues[j + 1]["text"]) == lang:
            j += 1
        try:
            english = translate(cues[i]["start"], cues[j]["end"], lang)
        except Exception:
            english = ""
        english = re.sub(r"\s+", " ", english).strip()
        if english and not foreign_language(english) and english.lower() != " ".join(c["text"] for c in cues[i:j + 1]).lower():
            run = cues[i:j + 1]
            parts = [english[a:b].strip() for a, b in sentences(english)] or [english]
            if len(parts) == len(run):
                for cue, part in zip(run, parts):
                    cue["text"] = part
            else:  # one line for the run; the readability step splits a long one
                cues[i:j + 1] = [{"start": run[0]["start"], "end": run[-1]["end"], "text": english}]
                j = i
            done += j - i + 1
        i = j + 1
    return done


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "resegment":
        with open(argv[2], encoding="utf-8", errors="replace") as handle:
            cues = parse(handle.read())
        new, changed = resegment(cues)
        if changed and new:
            with open(argv[2], "w", encoding="utf-8") as handle:
                handle.write(render(new))
        print(changed)
        return 0
    if len(argv) == 3 and argv[1] == "marks":
        with open(argv[2], encoding="utf-8", errors="replace") as handle:
            cues = parse(handle.read())
        new, changed = drop_mark_runs(cues)
        if changed and new:
            with open(argv[2], "w", encoding="utf-8") as handle:
                handle.write(render(new))
        print(changed if new else 0)
        return 0
    if len(argv) == 6 and argv[1] == "foreign":
        path, video, audio_map, url = argv[2:6]
        with open(path, encoding="utf-8", errors="replace") as handle:
            cues = parse(handle.read())
        count = translate_foreign(cues, lambda s, e, lang: translate_slice(video, audio_map, s, e, lang, url))
        if count:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(render(cues))
        print(count)
        return 0
    if len(argv) in (3, 4) and argv[1] == "stuck":
        try:
            seconds = float(argv[3]) if len(argv) == 4 else STUCK_SECONDS
        except ValueError:
            print(__doc__, file=sys.stderr)
            return 2
        with open(argv[2], encoding="utf-8", errors="replace") as handle:
            cues = parse(handle.read())
        print(int(stuck_seconds(cues, seconds)))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
