#!/usr/bin/env python3
"""
Names and made-up lines in Whisper transcripts, using the show's cast from Plex.

  subtitle_review.py prompt VIDEO [BASE_PROMPT]
      Print a Whisper initial prompt for VIDEO: the show (or movie) title and
      the names of the people in it, then BASE_PROMPT. Whisper spells names it
      has been told about. Exit 1, printing nothing, when Plex has no names.

  subtitle_review.py review SRT [--video VIDEO] [--apply] [--report DIR]
      Ask the LLM (llama.cpp) to point out, in an English Whisper transcript,
      names misheard as something else ("Portia" for Porsha), clear mishearings
      and lines Whisper made up ("Thanks for watching!"). Every proposed edit
      is checked in code. Kept (written with --apply): cast names spelled
      alike, non-words spelled almost like a real word (from English
      subtitles people wrote, in the library), and lines in another script.
      Only suggested: other fixes and drops, which were often wrong in
      trials. Swearing is never removed, changed or put in; timing never
      changes. REVIEW_VERIFY=1 asks the LLM a second time about each kept
      edit (off: in a trial it mostly doubted correct names).
      Without --apply nothing is written; with --report every proposal, kept,
      suggested or rejected and why, goes to DIR/review.jsonl and DIR/review.md.

  subtitle_review.py sample N [--report DIR]
      `review` (report only) on N PlexMind English transcripts, one per show.
"""
from __future__ import annotations

import difflib
import json
import os
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import subtitle_tidy as tidy  # noqa: E402

DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data"))
GLOSSARY_FILE = DATA_DIR / "cast_glossary.json"
GLOSSARY_TTL = 7 * 86400
GLOSSARY_VERSION = 2  # bump when names_from changes
VIDEO_EXTS = (".mkv", ".mp4", ".m4v", ".avi", ".mov", ".ts", ".wmv", ".webm")
# Roles that are not names someone says on screen.
GENERIC_ROLES = {"", "self", "himself", "herself", "themselves", "narrator", "host", "various",
                 "guest", "voice", "contestant", "judge", "presenter", "co-host", "unknown"}
PROMPT_NAMES = 20
PROMPT_MAX_CHARS = 700
CHUNK = 40
CONTEXT = 4
PROFANITY = re.compile(r"\b(fuck\w*|shit\w*|bitch\w*|damn\w*|ass(?:hole)?s?|bastard\w*|dick\w*|"
                       r"cunt\w*|piss\w*|cock\w*|motherfuck\w*|hell|goddamn\w*|pussy|whore\w*|slut\w*)\b", re.I)
MAX_DROP_WORDS = 12
MAX_WORDS_CHANGED = 2
MIN_SIMILARITY = 0.6
NAME_LENGTH_RATIO = 0.7
NON_WORD_SIMILARITY = 0.75
WORDS_FILE = DATA_DIR / "english_words-2.txt"  # new name when how it is built changes
WORDS_TTL = 30 * 86400
WORDS_SAMPLE = 3000


# --- Cast from Plex ------------------------------------------------------------

def _clean_role(role: str) -> str:
    role = re.sub(r"\s*\((?:voice|uncredited|archive footage)\)\s*", "", role or "", flags=re.I).strip()
    # "Self - Host", "Herself - Contestant"
    generic = role.casefold() in GENERIC_ROLES or role.split(" - ")[0].strip().casefold() in GENERIC_ROLES
    return "" if generic or "/" in role else role


def names_from(elements) -> list[str]:
    """Actor and character names from Plex <Role> elements, in order."""
    names = []
    for role in elements:
        for name in (role.get("tag") or "", _clean_role(role.get("role") or "")):
            name = name.strip()
            if name and name not in names:
                names.append(name)
    return names


def glossary(video: str, get=None, index=None) -> dict:
    """{"title", "names"} for VIDEO from Plex: the episode's own cast first,
    then the show's. Cached per Plex item for a week; {} if Plex is not set up
    or does not know the file."""
    import subtitle_inventory as inv
    if get is None and not (inv.PLEX_URL and inv.PLEX_TOKEN):
        return {}
    get = get or inv._plex_get
    try:
        key = (index if index is not None else inv.plex_index()).get(video)
    except Exception:
        return {}
    if not key:
        return {}
    cache = inv._load(GLOSSARY_FILE)
    entry = cache.get(str(key))
    if entry and entry.get("v") == GLOSSARY_VERSION and entry.get("checked", 0) > time.time() - GLOSSARY_TTL:
        return {"title": entry.get("title", ""), "names": entry.get("names", [])}
    try:
        item = get(f"/library/metadata/{key}").find("Video")
        if item is None:
            return {}
        title, names = item.get("title") or "", names_from(item.findall("Role"))
        show_key = item.get("grandparentRatingKey")
        if item.get("type") == "episode" and show_key:
            title = item.get("grandparentTitle") or title
            show = get(f"/library/metadata/{show_key}").find("Directory")
            if show is not None:
                names += [n for n in names_from(show.findall("Role")) if n not in names]
    except Exception:
        return {}
    result = {"title": title, "names": names[:60]}
    cache[str(key)] = {**result, "checked": time.time(), "v": GLOSSARY_VERSION}
    try:
        inv._save(GLOSSARY_FILE, cache)
    except OSError:
        pass
    return result


def whisper_prompt(info: dict, base: str = "") -> str:
    """Title and names, then BASE, within Whisper's prompt budget."""
    names = info.get("names") or []
    if not names:
        return ""
    picked = []
    for name in names[:PROMPT_NAMES]:
        trial = ", ".join(picked + [name])
        if len(f"{info.get('title', '')}: {trial}. {base}") > PROMPT_MAX_CHARS:
            break
        picked.append(name)
    head = f"{info['title']}: " if info.get("title") else ""
    return f"{head}{', '.join(picked)}. {base}".strip()


def name_tokens(names: list[str]) -> set[str]:
    return {t.casefold() for n in names for t in re.findall(r"[^\W\d_][\w'.-]*", n) if len(t) >= 2}


# --- LLM -----------------------------------------------------------------------

# Counter-examples are mistakes Gemma made in a 30-episode trial.
SYSTEM = (
    "You proofread English subtitles that speech recognition (Whisper) wrote for a TV show or movie. "
    "You cannot hear the audio, so report only errors you are sure of from the text itself.\n\n"
    "- name: a cast member's name spelled wrongly: the written word sounds like the cast name and is "
    "plainly meant to be that person. Use the cast list's spelling.\n"
    "  Yes: \"Portia\" -> Porsha, \"Kristen\" -> Kristin, \"Joellen\" -> Jo-Ellen, \"Ramesh\" -> Romesh.\n"
    "  No: a nickname or short form is what people call each other: never \"Rob\" -> Robyn, "
    "\"Ant\" -> Anthony, \"Dev\" -> Devin, \"Juju\" -> Jujubee.\n"
    "  No: never put a different person in: \"Sutton Brown\" -> Stracke, \"George\" -> Greg. Someone "
    "not in the cast list may be named; leave them.\n"
    "  No: a name already spelled as in the cast list is right.\n"
    "- fix: a word that is not a real word, or makes the line nonsense, written for a real word that "
    "sounds almost the same.\n"
    "  Yes: \"bobshells\" -> bombshells, \"ChatGVT\" -> ChatGPT, \"traders\" -> traitors on The Traitors.\n"
    "  No: a real word that makes sense, even if another would fit better: never \"hotel\" -> house, "
    "\"avocado\" -> advocate, \"meaning\" -> means, \"Two\" -> Too, \"sleep\" -> slept.\n"
    "- drop: a line nobody in the scene said, only: video-outro filler (\"Thanks for watching!\", "
    "\"Please subscribe\", \"Subtitles by ...\") or garbled text mixing languages.\n"
    "  No: sound captions (SIGH, (LAUGHS), CHEERING), and ordinary lines such as \"Thanks, Chief.\", "
    "\"Coming up next.\" or \"We'll be right back.\": people say those.\n\n"
    "Spoken English is often ungrammatical on purpose: never correct grammar, dialect, slang, swearing, "
    "jokes, innuendo, filler words, stutters, repetition or punctuation. Never rewrite a line. "
    "Ignore lines in context_before and context_after. Most chunks need no edits: then return an empty list. "
    "Reply with JSON only: {\"edits\": [{\"id\": <line id>, \"action\": \"name\"|\"fix\"|\"drop\", "
    "\"wrong\": <the wrong word exactly as written in the line, \"\" for drop>, "
    "\"right\": <what it should be, \"\" for drop>, "
    "\"sounds_like\": <how the wrong and right words sound alike, \"\" for drop>, "
    "\"sure\": <true only if there is no other reading>, \"reason\": <a few words>}]}"
)

SCHEMA = {
    "type": "object",
    "properties": {"edits": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "action": {"type": "string", "enum": ["name", "fix", "drop"]},
                       "wrong": {"type": "string"}, "right": {"type": "string"},
                       "sounds_like": {"type": "string"}, "sure": {"type": "boolean"},
                       "reason": {"type": "string"}},
        "required": ["id", "action", "wrong", "right", "sounds_like", "sure", "reason"]}}},
    "required": ["edits"],
}

# A second, separate look at each edit the checks kept.
VERIFY = (
    "Speech recognition (Whisper) wrote these English subtitles; a proofreader proposed the changes "
    "below. For each one, decide whether it is certain that the subtitle is wrong and the change is "
    "right. Say no if the original could be what was said: a real word that makes sense, a nickname, "
    "a person not in the cast list, or a line someone could have said. Reply with JSON only: "
    "{\"verdicts\": [{\"n\": <change number>, \"ok\": true|false, \"reason\": <a few words>}]}"
)

VERIFY_SCHEMA = {
    "type": "object",
    "properties": {"verdicts": {"type": "array", "items": {
        "type": "object",
        "properties": {"n": {"type": "integer"}, "ok": {"type": "boolean"}, "reason": {"type": "string"}},
        "required": ["n", "ok", "reason"]}}},
    "required": ["verdicts"],
}


def _model() -> str:
    try:
        saved = json.loads((DATA_DIR / "llm_model.json").read_text(encoding="utf-8")).get("model")
    except (OSError, ValueError, AttributeError):
        saved = None
    return saved or os.getenv("LLAMA_CPP_MODEL", "gemma-4-12b-it-Q5_K_M")


def _llama_base() -> str:
    return os.getenv("LLAMA_CPP_URL", "http://llama-cpp:8080").rstrip("/")


def _llama_up() -> bool:
    try:
        with urllib.request.urlopen(_llama_base() + "/v1/models", timeout=5) as response:
            return response.status == 200
    except Exception:
        return False


def transcription_running() -> bool:
    """Whisper holds the GPU while transcribe.sh runs: llama.cpp must not start."""
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if b"/transcribe.sh" in cmdline.read_bytes():
                return True
        except OSError:
            continue
    return False


def ensure_llama() -> bool:
    """llama.cpp answering, started through the Docker broker when it runs on
    demand (the way translate.sh starts it)."""
    if _llama_up():
        return True
    broker, token = os.getenv("DOCKER_BROKER_URL", ""), os.getenv("PLEXMIND_BROKER_TOKEN", "")
    if os.getenv("LLAMA_ON_DEMAND") != "1" or not (broker and token) or transcription_running():
        return False
    name = os.getenv("LLAMA_CPP_CONTAINER_NAME") or "llama-cpp"
    mark_llama_used()  # else the idle stopper stops it again at once
    request =urllib.request.Request(f"{broker.rstrip('/')}/containers/{name}/start", method="POST",
                                     headers={"X-Broker-Token": token})
    try:
        urllib.request.urlopen(request, timeout=60).close()
    except urllib.error.HTTPError as exc:
        if exc.code != 304:
            return False
    except Exception:
        return False
    deadline = time.time() + float(os.getenv("LLAMA_STARTUP_TIMEOUT_SECONDS", "180"))
    while time.time() < deadline:
        if _llama_up():
            return True
        mark_llama_used()
        time.sleep(3)
    return False


def mark_llama_used() -> None:
    """Start llama.cpp's shared idle countdown, as translate.sh does."""
    try:
        (DATA_DIR / "llama_last_used").touch()
    except OSError:
        pass


def llm_post(messages: list[dict], schema: dict | None = None) -> str:
    url = _llama_base() + "/v1/chat/completions"
    body = {"model": _model(), "stream": False, "temperature": 0, "max_tokens": 2048,
            "chat_template_kwargs": {"enable_thinking": False}, "messages": messages,
            "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "schema": schema or SCHEMA}}}
    for attempt in range(2):
        request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                content = json.loads(response.read())["choices"][0]["message"]["content"] or ""
            mark_llama_used()
            return content
        except urllib.error.HTTPError as exc:
            if exc.code == 400 and attempt == 0:
                body.pop("response_format")  # an older llama.cpp without JSON schema support
                continue
            raise
    return ""


def parse_edits(content: str, key: str = "edits") -> list[dict]:
    content = re.sub(r"(?s)^\s*<think>.*?</think>", "", content or "").strip()
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content)
    try:
        data = json.loads(content)
    except ValueError:
        match = re.search(r"\{.*\}", content, re.S)
        try:
            data = json.loads(match.group(0)) if match else {}
        except ValueError:
            return []
    edits = data.get(key) if isinstance(data, dict) else None
    return [e for e in edits if isinstance(e, dict)] if isinstance(edits, list) else []


# --- Checks --------------------------------------------------------------------

# Words whose change is a grammar correction, not a mishearing.
FUNCTION_WORDS = set("""a an the is are was were be been am do does did don't doesn't didn't have has had
of to in on at for with and or but that this these those it its it's he she they we you i me my
your their his her our them him us not no yes can could would should will just so""".split())


def _words(text: str) -> list[str]:
    return re.findall(r"[\w'’-]+", text)


def _core(word: str) -> str:
    """A word without surrounding punctuation or a possessive."""
    word = word.strip(" .,!?;:\"'’()-")
    return re.sub(r"['’]s$", "", word)


def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.casefold(), b.casefold()).ratio()


def _replace(text: str, wrong: str, right: str, count: int = 0) -> str:
    pattern = r"(?<![\w'’])" + re.escape(wrong) + r"(?![\w])"
    return re.sub(pattern, lambda _m: right, text, count=count)


def _foreign(text: str) -> bool:
    """Letters from another script, or a broken character, in an English line:
    Whisper making things up, not speech."""
    return any(ord(ch) == 0xFFFD or (ch.isalpha() and not unicodedata.name(ch, "").startswith("LATIN"))
               for ch in text)


def _name_form(a: str, b: str) -> bool:
    """A nickname and a full name ("Rob", "Robyn"), not a misspelling."""
    a, b = a.casefold(), b.casefold()
    return min(len(a), len(b)) / max(len(a), len(b), 1) < NAME_LENGTH_RATIO


def _subtitle_words(text: str) -> set[str]:
    text = re.sub(r"<[^>]+>|\{[^}]*\}|^\d+$|^\d\d:\d\d:\d\d[,.]\d+ --> .*$", " ", text, flags=re.M)
    return {w for w in re.findall(r"[a-z]+", text.casefold()) if len(w) > 1 or w in ("a", "i")}


def english_words(roots: list[Path] | None = None, sample: int = WORDS_SAMPLE) -> set[str]:
    """Words in English subtitles that people wrote (not
    PlexMind's transcripts), from up to SAMPLE files in the library: real
    spoken English, slang included, without Whisper's typos. Cached for a
    month in WORDS_FILE; empty if the library has none."""
    try:
        if WORDS_FILE.stat().st_mtime > time.time() - WORDS_TTL:
            return set(WORDS_FILE.read_text(encoding="utf-8").split())
    except OSError:
        pass
    roots = roots or [Path(os.getenv("TV_DIR", "/media/tv")), Path(os.getenv("MOVIE_DIR", "/media/movies"))]
    search = (os.getenv("WATERMARK_SEARCH") or "PlexMind").strip().casefold()
    files = sorted(p for root in roots if root.is_dir() for p in root.rglob("*.en.srt"))
    random.Random(7).shuffle(files)
    seen: dict[str, int] = {}
    used = 0
    for path in files:
        if used >= sample:
            break
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if (search and search in text.casefold()) or tidy.is_legacy_watermark_text(text) \
                or re.search(r"(?i)brought to you by", text):
            continue  # a transcript: its words are what we are checking
        used += 1
        for word in _subtitle_words(text):
            seen[word] = seen.get(word, 0) + 1
    words = set(seen)  # even a word seen once is real: "logarithms" must not count as a typo
    if words:
        try:
            WORDS_FILE.write_text("\n".join(sorted(words)) + "\n", encoding="utf-8")
        except OSError:
            pass
    return words


def _is_word(word: str, words: set[str]) -> bool:
    parts = [p for p in re.split(r"[-’']", word.casefold()) if p]
    return bool(parts) and all(p in words for p in parts)


def check(old: str, edit: dict, cast: set[str], words: set[str] | None = None) -> tuple[str, str, str]:
    """(status, why, new text) for one proposed edit; status is "accepted"
    (applied with --apply), "suggested" (report only), "rejected" or
    "no change". WORDS, English as people write it in subtitles, lets a
    non-word become a real word ("bobshells" -> bombshells)."""
    action = edit.get("action")
    wrong = " ".join(str(edit.get("wrong") or "").split())
    right = " ".join(str(edit.get("right") or "").split())
    if action == "drop":
        if not old.strip():
            return "no change", "", old
        if tidy.is_watermark({"lines": [old]}) or re.search(r"(?i)brought to you by", old):
            return "rejected", "watermark", old
        if len(_words(old)) > MAX_DROP_WORDS:
            return "rejected", "too long to be made up", old
        if PROFANITY.search(old):
            return "rejected", "would drop swearing", old
        if _foreign(old):
            return "accepted", "drop (another script)", ""
        # "Thanks for watching" is usually made up, but "We'll be right
        # back" or a sound caption may be real: a person decides.
        return "suggested", "drop", ""
    if action not in ("name", "fix") or not wrong or not right:
        return "rejected", "not a valid edit", old
    if wrong == right:
        return "no change", "", old
    if " ".join(_words(wrong)).casefold() == " ".join(_words(right)).casefold():
        return "rejected", "punctuation or case only", old
    if _replace(old, wrong, right) == old:
        return "rejected", "the wrong word is not in the line", old
    if len(_words(wrong)) > 2 or len(_words(right)) > 2:
        return "rejected", "changes more than a word or two", old
    if len(_words(wrong)) == 1 and len(_words(right)) == 2 and cast:
        # "Caston" -> "Carlton Morton": put in only the name that was said.
        right = max(_words(right), key=lambda t: _similar(_core(wrong), _core(t)))
        right += wrong[len(wrong.rstrip(".,!?;:")):]
    new = _replace(old, wrong, right)
    if new == old:
        return "no change", "", old  # "Josh" -> "Josh Atkins" puts in only "Josh"
    lost = {w.casefold() for w in PROFANITY.findall(old)} - {w.casefold() for w in PROFANITY.findall(new)}
    if lost:
        return "rejected", f"changes swearing ({', '.join(sorted(lost))})", old
    if {w.casefold() for w in PROFANITY.findall(new)} - {w.casefold() for w in PROFANITY.findall(old)}:
        return "rejected", "puts in swearing", old
    w_core, r_core = _core(wrong), _core(right)
    r_tokens = [_core(t) for t in r_core.split()]
    if cast and r_tokens and all(t.casefold() in cast for t in r_tokens):
        w_tokens = w_core.split()
        if len(w_tokens) != len(r_tokens):
            # "Sutton Brown" -> "Stracke" swaps in someone else.
            return "rejected", "changes how many words the name has", old
        for w_t, r_t in zip(w_tokens, r_tokens):
            if w_t.casefold() == r_t.casefold():
                continue
            if w_t.casefold() in cast:
                return "rejected", "already a cast name", old
            if _name_form(w_t, r_t):
                return "rejected", "nickname or a different form of the name", old
            if _similar(w_t, r_t) < MIN_SIMILARITY:
                return "rejected", "does not sound like the cast name", old
        if len(r_tokens) == 1:
            # The cast name closest in spelling to what Whisper wrote, so
            # "Shamia" becomes Shamea, not Shamari.
            best = max(cast, key=lambda t: _similar(w_core, t))
            if r_tokens[0].casefold() != best:
                return "rejected", f"another cast name is closer ({best})", old
        return "accepted", "cast name", new
    if action == "name":
        return "rejected", "not a name from the cast", old
    if len(_words(wrong)) != 1 or len(_words(right)) != 1:
        return "rejected", "a fix replaces one word", old
    if w_core.casefold() in FUNCTION_WORDS or r_core.casefold() in FUNCTION_WORDS or len(w_core) < 3:
        return "rejected", "grammar, not a mishearing", old
    if r_core.casefold().startswith(w_core.casefold()) or w_core.casefold().startswith(r_core.casefold()):
        return "rejected", "word ending only (grammar)", old
    if _similar(w_core, r_core) < MIN_SIMILARITY:
        return "rejected", "does not sound alike", old
    # About half of these were right in the trial: "bobshells" -> bombshells,
    # but "hotel" -> house. A non-word that is spelled almost like a real one
    # is kept; a real word swapped for another is for a person to decide.
    if r_core.casefold() in w_core.casefold():
        # "nosypeacock" -> peacock loses a word: a person decides
        return "suggested", "drops part of the word", new
    if (words and not _is_word(w_core, words) and _is_word(r_core, words)
            and _similar(w_core, r_core) >= NON_WORD_SIMILARITY):
        return "accepted", "not a word", new
    return "suggested", "similar-sounding word", new


# --- Review --------------------------------------------------------------------

def _verify(pending: list[list], current: dict[int, str], names: list[str], post) -> None:
    """Ask the LLM again, about each edit the checks kept, whether it is
    certain; one it doubts becomes a suggestion."""
    kept = [p for p in pending if p[2] == "accepted"]
    if not kept:
        return
    changes = []
    for n, (cue_id, edit, _status, _why) in enumerate(kept, 1):
        change = ("remove this line" if edit.get("action") == "drop"
                  else f"{edit.get('wrong')!s} -> {edit.get('right')!s}")
        changes.append({"n": n, "before": current.get(cue_id - 1, ""), "line": current[cue_id],
                        "after": current.get(cue_id + 1, ""), "change": change})
    try:
        content = post([{"role": "system", "content": VERIFY},
                        {"role": "user", "content": json.dumps({"cast": names[:40], "changes": changes},
                                                               ensure_ascii=False)}], schema=VERIFY_SCHEMA)
        verdicts = {v.get("n"): v for v in parse_edits(content, "verdicts")}
    except Exception:
        verdicts = None
    for n, entry in enumerate(kept, 1):
        verdict = verdicts.get(n) if verdicts is not None else {"ok": False, "reason": "no answer"}
        if verdict is None or verdict.get("ok") is not True:
            reason = str((verdict or {}).get("reason") or "no verdict")[:80]
            entry[2], entry[3] = "suggested", f"{entry[3]} (second check: {reason})"


def review(cues: list[dict], info: dict, post=llm_post, words: set[str] | None = None,
           verify: bool = False) -> list[dict]:
    """Every proposal for CUES as {id, start, old, new, action, wrong, right,
    reason, status, why}; "new" is the line after all accepted edits so far.
    With VERIFY, the LLM looks again at each edit the checks kept."""
    names = info.get("names") or []
    cast = name_tokens(names)
    ids = [i for i, cue in enumerate(cues) if not tidy.is_watermark(cue)]
    current = {i + 1: "\n".join(cues[i]["lines"]) for i in ids}
    results = []
    for at in range(0, len(ids), CHUNK):
        chunk = ids[at:at + CHUNK]
        line = lambda i: {"id": i + 1, "text": " ".join(cues[i]["lines"])}  # noqa: E731
        payload = {"title": info.get("title", ""), "cast": names[:40],
                   "context_before": [line(i) for i in ids[max(0, at - CONTEXT):at]],
                   "lines": [line(i) for i in chunk],
                   "context_after": [line(i) for i in ids[at + CHUNK:at + CHUNK + CONTEXT]]}
        try:
            content = post([{"role": "system", "content": SYSTEM},
                            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}])
        except Exception as exc:  # a failed chunk leaves its lines as they are
            results.append({"id": None, "status": "error", "why": f"LLM request failed: {exc}"})
            if sum(r["status"] == "error" for r in results) >= 3:
                break  # llama.cpp is down: stop asking
            continue
        allowed = {i + 1 for i in chunk}
        pending = []
        for edit in parse_edits(content):
            cue_id = edit.get("id")
            if not isinstance(cue_id, int) or cue_id not in allowed:
                continue
            status, why, _new = check(current[cue_id], edit, cast, words)
            if status == "no change":
                continue
            if status == "accepted" and edit.get("sure") is False:
                status, why = "suggested", f"{why} (model unsure)"
            pending.append([cue_id, edit, status, why])
        if verify:
            _verify(pending, current, names, post)
        for cue_id, edit, status, why in pending:
            # again, on the line as earlier edits in this chunk left it
            old = current[cue_id]
            again, again_why, new = check(old, edit, cast, words)
            if again == "no change":
                continue
            if again == "rejected":
                status, why = again, again_why
            if status == "accepted":
                current[cue_id] = new
            results.append(_row(cues, cue_id, old, new, edit, status, why))
    _propagate(cues, current, results)
    # A file with many drops is more likely a model misreading than Whisper.
    drops = [r for r in results if r.get("action") == "drop" and r["status"] == "accepted"]
    if len(drops) > max(3, len(cues) // 50):
        for r in drops:
            r["status"], r["why"] = "rejected", "too many drops in one file"
    return results


def _row(cues, cue_id, old, new, edit, status, why) -> dict:
    right = str(edit.get("right") or "")
    if status in ("accepted", "suggested") and edit.get("action") != "drop":
        right = _changed_word(old, new) or right
    return {"id": cue_id, "start": tidy._stamp(cues[cue_id - 1]["start"]), "old": old,
            "new": new if status in ("accepted", "suggested") else old, "action": edit.get("action"),
            "wrong": str(edit.get("wrong") or ""), "right": right,
            "reason": str(edit.get("reason") or "")[:200], "status": status, "why": why}


def _changed_word(old: str, new: str) -> str:
    """What was put in, when an edit put in one word (for _propagate)."""
    a, b = _words(old), _words(new)
    added = [w for op, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes()
             if op != "equal" for w in b[j1:j2]]
    return added[0] if added and len(set(added)) == 1 else ""


def _propagate(cues, current, results) -> None:
    """A cast name fixed at least twice in a file is fixed in its other lines
    too: the model points out some of them, not all."""
    counts: dict[tuple[str, str], int] = {}
    for r in results:
        if r["status"] == "accepted" and r["why"] == "cast name":
            key = (_core(r["wrong"]), _core(r["right"]))
            if not all(key) or " " in key[0] or " " in key[1]:
                continue
            counts[key] = counts.get(key, 0) + 1
    for (wrong, right), n in counts.items():
        if n < 2:
            continue
        for cue_id, text in current.items():
            new = _replace(text, wrong, right)
            if new != text:
                current[cue_id] = new
                results.append(_row(cues, cue_id, text, new, {"action": "name", "wrong": wrong, "right": right,
                                    "reason": "same name fixed elsewhere in this file"}, "accepted", "cast name"))


def apply(cues: list[dict], results: list[dict]) -> list[dict]:
    """CUES with the accepted edits; timing is never changed."""
    final: dict[int, str | None] = {}
    for r in results:
        if r.get("status") == "accepted":
            final[r["id"]] = None if r["action"] == "drop" else r["new"]
    out = []
    for n, cue in enumerate(cues, 1):
        if n not in final:
            out.append(cue)
        elif final[n] is not None:
            out.append({**cue, "lines": final[n].split("\n")})
    return out

def find_video(srt: Path) -> str | None:
    stem = srt.name[:-len(".en.srt")] if srt.name.endswith(".en.srt") else srt.stem
    for ext in VIDEO_EXTS:
        candidate = srt.with_name(stem + ext)
        if candidate.exists():
            return str(candidate)
    return None


def _counts(results: list[dict]) -> dict[str, int]:
    n = {"accepted": 0, "suggested": 0, "rejected": 0}
    for r in results:
        if r["status"] in n:
            n[r["status"]] += 1
    return n


def write_report(directory: Path, rows: list[tuple[str, list[dict]]]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / "review.jsonl", "a", encoding="utf-8") as handle:
        for name, results in rows:
            for r in results:
                handle.write(json.dumps({"file": name, **r}, ensure_ascii=False) + "\n")
    md = [f"# Subtitle review ({time.strftime('%Y-%m-%d %H:%M')})", ""]
    for name, results in rows:
        n = _counts(results)
        md.append(f"## {name}: {n['accepted']} kept, {n['suggested']} suggested, {n['rejected']} rejected")
        for r in results:
            if r["status"] == "error":
                md.append(f"- ERROR {r['why']}")
                continue
            mark = {"accepted": "KEPT", "suggested": "SUGGESTED"}.get(r["status"], f"rejected ({r['why']})")
            new = "(dropped)" if r["action"] == "drop" else r["new"]
            md.append(f"- {r['start']} {r['action']} {mark}: {r['old']!r} -> {new!r}  _{r['reason']}_")
        md.append("")
    with open(directory / "review.md", "a", encoding="utf-8") as handle:
        handle.write("\n".join(md) + "\n")


def review_file(srt: Path, video: str | None, do_apply: bool, report: Path | None) -> list[dict]:
    text = srt.read_text(encoding="utf-8", errors="replace")
    cues = tidy.parse(text)
    info = glossary(video) if video else {}
    started = time.time()
    results = review(cues, info, words=english_words(), verify=os.getenv("REVIEW_VERIFY", "0") == "1")
    if report:
        write_report(report, [(srt.name, results)])
    n = _counts(results)
    print(f"{srt.name}: {len(cues)} lines, {len(info.get('names') or [])} names, "
          f"{n['accepted']} kept, {n['suggested']} suggested, {n['rejected']} rejected, "
          f"{time.time() - started:.0f}s", flush=True)
    if do_apply and n["accepted"]:
        tidy._write(str(srt), apply(cues, results))
    return results


def sample(n: int) -> list[tuple[Path, str]]:
    roots = [Path(os.getenv("TV_DIR", "/media/tv")), Path(os.getenv("MOVIE_DIR", "/media/movies"))]
    search = (os.getenv("WATERMARK_SEARCH") or "PlexMind").strip().casefold()
    by_group: dict[str, list[tuple[Path, str]]] = {}
    for root in roots:
        for srt in root.rglob("*.en.srt"):
            stem = srt.name[:-len(".en.srt")]
            if any(srt.parent.glob(f"{tidy.glob_escape(stem)}.*.temp")):
                continue
            video = find_video(srt)
            if not video:
                continue
            try:
                head = srt.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if (search and search in head.casefold()) or tidy.is_legacy_watermark_text(head):
                group = srt.relative_to(root).parts[0]
                by_group.setdefault(group, []).append((srt, video))
    rng = random.Random(7)
    groups = sorted(by_group)
    rng.shuffle(groups)
    return [rng.choice(sorted(by_group[g])) for g in groups[:n]]


def main(argv: list[str]) -> int:
    args = argv[1:]
    report = None
    if "--report" in args:
        i = args.index("--report")
        report = Path(args[i + 1])
        del args[i:i + 2]
    if len(args) in (2, 3) and args[0] == "prompt":
        prompt = whisper_prompt(glossary(args[1]), args[2] if len(args) == 3 else "")
        if not prompt:
            return 1
        print(prompt)
        return 0
    if args and args[0] in ("review", "sample") and len(args) >= 2:
        if not ensure_llama():
            print("llama.cpp is not reachable (or a transcription holds the GPU)", file=sys.stderr)
            return 1
    if args and args[0] == "review" and len(args) >= 2:
        video = None
        if "--video" in args:
            video = args[args.index("--video") + 1]
        srt = Path(args[1])
        review_file(srt, video or find_video(srt), "--apply" in args, report)
        mark_llama_used()
        return 0
    if len(args) == 2 and args[0] == "sample":
        report = report or DATA_DIR / "review-reports" / time.strftime("%Y%m%d-%H%M%S")
        for srt, video in sample(int(args[1])):
            if transcription_running():
                print("stopped: a transcription started and needs the GPU")
                break
            review_file(srt, video, False, report)
            mark_llama_used()
        print(f"report: {report}/review.md")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
