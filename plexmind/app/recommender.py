"""
Core recommendation engine.

  1. Candidates come from TMDB's lists around watched titles and a genre shortlist
  2. Partial-watch + in-progress exclusion from candidate pool
  3. Each candidate is scored against the watched titles it most resembles (taste.py)
  4. Thumbs-up and thumbs-down count as strong signals, by similarity
  5. The language model makes the final choice, seeing each candidate's real matches
  6. Reasons must name those matches, or are rewritten from them
  7. Re-recommendation suppression (SUPPRESSION_DAYS window)
  8. Plex collection sort by LLM rank order + IMDB rating (in plex_sync)

Metadata sources (concurrent): TMDB + TVDB + OMDB/IMDB
"""
import asyncio
import logging
import math
import os
import re
import time
from collections import Counter

from dotenv import load_dotenv

from app import cache, imdb_client, llm_client, plex_client, taste, tmdb_client, tvdb_client

load_dotenv()

MAX_RECS = int(os.getenv("MAX_RECOMMENDATIONS", "10"))
CANDIDATE_POOL_SIZE = int(os.getenv("CANDIDATE_POOL_SIZE", "40"))
RECENCY_HOT_DAYS = 90    # labelled [recent] in the prompt
RECENCY_WARM_DAYS = 180  # labelled [this year]
MAX_PICKS_PER_MATCH = 3  # picks that may share the same closest watched title
MAX_FEEDBACK_ENRICHED = 40
DEFAULT_REASON = "Selected from your highest-scoring library matches."
MAX_HISTORY_PROMPT_ITEMS = int(os.getenv("MAX_HISTORY_PROMPT_ITEMS", "25"))
MAX_CANDIDATE_PROMPT_ITEMS = int(os.getenv("MAX_CANDIDATE_PROMPT_ITEMS", "28"))
MAX_FEEDBACK_PROMPT_ITEMS = int(os.getenv("MAX_FEEDBACK_PROMPT_ITEMS", "12"))
ENRICH_PROVIDER_TIMEOUT_SECONDS = float(os.getenv("ENRICH_PROVIDER_TIMEOUT_SECONDS", "45"))
log = logging.getLogger("plexmind.recommender")

_LIBRARY_CACHE_TTL = 300  # seconds — invalidated by library.new webhook
_library_cache: list[dict] | None = None
_library_cache_ts: float = 0.0


def clear_library_cache() -> None:
    global _library_cache, _library_cache_ts
    _library_cache = None
    _library_cache_ts = 0.0

# Deep cut: a genuinely little-known title that matches the user's taste. TV
# shows gather far fewer TMDB votes than films, so each has its own limit.
DEEP_CUT_MAX_VOTES = {"movie": 1000, "show": 150}
DEEP_CUT_MIN_VOTES = 10       # fewer than this and the rating means nothing
DEEP_CUT_MIN_RATING = 6.3     # but still has to be decent
DEEP_CUT_MAX_POPULARITY = 15  # TMDB's measure of current attention
DEEP_CUT_MAX_SEASONS = 5      # a show running longer than this is not unknown

SYSTEM_PROMPT = """\
You are a personalised media recommendation engine. Select titles from an AVAILABLE
LIBRARY that a specific user will genuinely enjoy based on their personal watch history.
Match the user's ACTUAL taste — if they watch reality TV, recommend reality TV; if they
watch horror, recommend horror. Never substitute "prestige" picks for what the user
actually enjoys. Respect every genre equally.
Respond ONLY with a valid JSON array — no prose, no markdown, no explanation.
Each element must have exactly these keys:
  "title"      — exact match to the AVAILABLE LIBRARY list
  "year"       — integer or null
  "type"       — "movie" or "tv"
  "reason"     — one sentence beginning "Because you watched", naming up to three titles from that candidate's matches
  "poster_url" — null (filled in later)\
"""


# ---------------------------------------------------------------------------
# Title normalisation
# ---------------------------------------------------------------------------

def _normalise(title: str) -> str:
    """Strip region suffixes and trailing years for fuzzy dedup."""
    return taste.normalise_title(title)


def _llm_title_key(title: str) -> str:
    """Key matching an LLM-returned title to a candidate, tolerating the
    " (2019)" and " [movie]" suffixes models add despite the prompt."""
    return _normalise(re.sub(r"\s*\[(?:movie|tv|show)\]$", "", str(title).casefold().strip()))


def _feedback_excluded(feedback: list[dict]) -> set[str]:
    """Lowercase titles the user marked watched or disliked: never recommended."""
    return {fb["title"].lower() for fb in feedback if fb.get("rating") in ("watched", "dislike")}


# ---------------------------------------------------------------------------
# Library helpers
# ---------------------------------------------------------------------------

def _fetch_full_library() -> list[dict]:
    """Fetch all library items from Plex. Result is cached at module level."""
    global _library_cache, _library_cache_ts
    if _library_cache is not None and (time.time() - _library_cache_ts) < _LIBRARY_CACHE_TTL:
        return _library_cache
    from plexapi.server import PlexServer
    server = PlexServer(plex_client.PLEX_URL, plex_client.PLEX_TOKEN)
    items: list[dict] = []
    for section in server.library.sections():
        media_type = {"movie": "movie", "show": "show"}.get(getattr(section, "type", ""))
        if not media_type:
            continue
        try:
            for item in section.all():
                items.append({
                    "title": item.title,
                    "year": getattr(item, "year", None),
                    "media_type": media_type,
                    "rating_key": str(getattr(item, "ratingKey", "") or ""),
                    "plex_genres": [g.tag for g in getattr(item, "genres", [])],
                })
        except Exception as exc:
            log.warning("Could not read Plex section %s: %s", getattr(section, "title", "unknown"), exc)
    _library_cache = items
    _library_cache_ts = time.time()
    return items


def _get_unwatched_library(
    watched_titles: set[str],
    in_progress: set[str],
    watched_keys: set[str] = frozenset(),
) -> list[dict]:
    """
    Return dicts with title, year, media_type, and plex_genres for library items
    the user hasn't watched and isn't currently in the middle of watching.
    WATCHED_KEYS are rating keys Plex marks as watched for this user.
    Plex genres are used for the lightweight pre-score before API enrichment.
    """
    normalised_watched = {_normalise(t) for t in watched_titles | in_progress}
    return [
        item for item in _fetch_full_library()
        if _normalise(item["title"]) not in normalised_watched
        and item.get("rating_key") not in watched_keys
    ]


# ---------------------------------------------------------------------------
# Metadata enrichment
# ---------------------------------------------------------------------------

async def _provider_results(name: str, awaitable, fallback_len: int) -> list:
    """Run one metadata provider with a bounded budget and list-shaped fallback."""
    try:
        result = await asyncio.wait_for(awaitable, timeout=ENRICH_PROVIDER_TIMEOUT_SECONDS)
        return result if isinstance(result, list) else [None] * fallback_len
    except asyncio.TimeoutError:
        log.warning("%s enrichment timed out after %.1fs; continuing without it", name, ENRICH_PROVIDER_TIMEOUT_SECONDS)
    except Exception as exc:
        log.warning("%s enrichment failed; continuing without it: %s", name, exc)
    return [None] * fallback_len


async def _enrich_all(items: list[tuple[str, int | None, str]], plex_genres: list | None = None) -> list[dict]:
    """Enrich (title, year, media_type) list from TMDB + TVDB + OMDB concurrently.
    PLEX_GENRES (one list per item) fill in when no provider answers, so
    matching still works without a TMDB key."""
    if not items:
        return []

    tv_items = [(t, y) for t, y, mt in items if mt in ("show", "tv")]

    tmdb_metas, tvdb_metas, omdb_metas = await asyncio.gather(
        _provider_results("TMDB", tmdb_client.enrich_batch(items), len(items)),
        _provider_results(
            "TVDB",
            tvdb_client.enrich_batch_tv(tv_items) if tv_items else asyncio.sleep(0, result=[]),
            len(tv_items),
        ),
        _provider_results("OMDB", imdb_client.enrich_batch([(t, y, mt) for t, y, mt in items]), len(items)),
    )

    tvdb_by_title: dict[str, dict] = {}
    for (t, _), meta in zip(tv_items, tvdb_metas or []):
        if meta:
            tvdb_by_title[t.lower()] = meta

    merged: list[dict] = []
    for i, (title, year, media_type) in enumerate(items):
        tmdb = tmdb_metas[i] if i < len(tmdb_metas) else None
        omdb = omdb_metas[i] if i < len(omdb_metas) else None
        tvdb = tvdb_by_title.get(title.lower()) if media_type in ("show", "tv") else None

        genres: list[str] = []
        if tmdb:
            genres += tmdb.genres
        if tvdb and tvdb.get("genres"):
            genres += tvdb["genres"]
        if omdb and omdb.get("genre_tags"):
            genres += omdb["genre_tags"]
        if not genres and plex_genres and i < len(plex_genres) and plex_genres[i]:
            genres += list(plex_genres[i])

        entry: dict = {
            "title": title,
            "year": year,
            "media_type": media_type,
            "poster_url": tmdb.poster_url if tmdb else None,
            "genres": list(dict.fromkeys(genres)),
            "keywords": tmdb.keywords if tmdb else [],
            "cast": tmdb.cast[:5] if tmdb else [],
            "director": tmdb.director if tmdb else None,
            "original_language": tmdb.original_language if tmdb else None,
            "tmdb_rating": tmdb.vote_average if tmdb else None,
            "vote_count": tmdb.vote_count if tmdb else None,
            "popularity": tmdb.popularity if tmdb else None,
            "seasons": tmdb.seasons if tmdb else None,
            "in_collection": tmdb.in_collection if tmdb else False,
            "collection_id": tmdb.collection_id if tmdb else None,
            "imdb_rating": omdb.get("imdb_rating") if omdb else None,
            "metascore": omdb.get("metascore") if omdb else None,
            "rt_score": omdb.get("rt_score") if omdb else None,
            "awards": omdb.get("awards") if omdb else None,
            "overview": (tmdb.overview if tmdb else None) or (omdb.get("plot") if omdb else None) or "",
            "related": tmdb.related if tmdb else [],
            "tv_status": tvdb.get("status") if tvdb else None,
            "network": tvdb.get("network") if tvdb else None,
        }
        merged.append(entry)

    return merged


# ---------------------------------------------------------------------------
# Recency weighting
# ---------------------------------------------------------------------------

def _recency_weight(viewed_at: float | None) -> float:
    if not viewed_at:
        return 1.0
    days_ago = (time.time() - viewed_at) / 86400
    if days_ago <= RECENCY_HOT_DAYS:
        return 3.0
    if days_ago <= RECENCY_WARM_DAYS:
        return 2.0
    return 1.0


def _build_fingerprint(
    history_meta: list[dict],
    history_items: list[plex_client.WatchedItem],
) -> tuple[Counter, Counter]:
    """Recency-weighted (genre_weights, non-English language counts)."""
    genre_weights: Counter = Counter()
    lang_counts: Counter = Counter()

    for entry, watched in zip(history_meta, history_items):
        w = _recency_weight(watched.viewed_at)
        for g in entry.get("genres", []):
            genre_weights[g.lower()] += w
        lang = entry.get("original_language")
        if lang and lang != "en":  # non-English languages are a strong signal
            lang_counts[lang] += w

    return genre_weights, lang_counts


async def _enrich_feedback(feedback: list[dict]) -> dict[str, dict]:
    """Metadata for titles the user gave a thumbs up or down, by lowercase title."""
    wanted = {fb["title"].lower() for fb in feedback[-MAX_FEEDBACK_ENRICHED:] if fb.get("rating") in ("like", "dislike")}
    if not wanted:
        return {}
    library = await asyncio.to_thread(_fetch_full_library)
    found: dict[str, tuple] = {}
    for item in library:
        if item["title"].lower() in wanted:
            found.setdefault(item["title"].lower(), (item["title"], item.get("year"), item["media_type"]))
    if not found:
        return {}
    return {meta["title"].lower(): meta for meta in await _enrich_all(list(found.values()))}


# ---------------------------------------------------------------------------
# Lightweight pre-score (Plex genres only — no API calls)
# ---------------------------------------------------------------------------

PRESCORE_POOL = int(os.getenv("PRESCORE_POOL_SIZE", "100"))


def _prescore_by_plex_genres(
    library_items: list[dict],
    history: list[plex_client.WatchedItem],
    pool_size: int = PRESCORE_POOL,
) -> list[dict]:
    """
    Fast genre-only scoring using Plex's built-in genre tags. Rare genres count
    for more, and a title gains nothing just from carrying more tags.
    Returns the top `pool_size` items.
    """
    if len(library_items) <= pool_size:
        return library_items

    genre_w: Counter = Counter()
    for item in history:
        for g in taste.genre_tokens(item.genres):
            genre_w[g] += taste.engagement(item)

    tagged = [(item, taste.genre_tokens(item.get("plex_genres"))) for item in library_items]
    frequency: Counter = Counter(g for _, genres in tagged for g in genres)

    def _score(pair: tuple[dict, frozenset]) -> float:
        genres = pair[1]
        if not genres:
            return 0.0
        fit = sum(genre_w.get(g, 0) * math.log((len(tagged) + 1) / (frequency[g] + 1)) for g in genres)
        return fit / math.sqrt(len(genres))

    return [item for item, _ in sorted(tagged, key=_score, reverse=True)[:pool_size]]


def _merge_shortlist(related: list[dict], by_genre: list[dict], size: int) -> list[dict]:
    """Up to two thirds from TMDB's lists around watched titles, then genre
    matches, then any related titles left. Metadata cost stays at SIZE titles."""
    def identity(item: dict) -> tuple:
        return (item.get("rating_key") or item["title"], item.get("year"))

    chosen: dict[tuple, dict] = {}
    for items, cap in ((related, round(size * 2 / 3)), (by_genre, size), (related, size)):
        for item in items:
            if len(chosen) >= cap:
                break
            chosen.setdefault(identity(item), item)
    return list(chosen.values())


# ---------------------------------------------------------------------------
# Candidate pre-filter (full enriched metadata)
# ---------------------------------------------------------------------------

def _next_in_series(candidates: list[dict]) -> list[dict]:
    """Of each film series, only the earliest film the user has not watched:
    the next one to watch, not parts two, three and four side by side. Watched
    films are not candidates, so the earliest of CANDIDATES is that film. A
    series is one by TMDB's collection number, known for shortlisted titles."""
    def order(item: dict) -> tuple:
        return (item.get("year") or 9999, str(item.get("title", "")))

    first: dict = {}
    for item in candidates:
        series = item.get("collection_id")
        if series is not None and (series not in first or order(item) < order(first[series])):
            first[series] = item
    return [c for c in candidates if c.get("collection_id") is None or first[c["collection_id"]] is c]


def _prefilter(
    candidates: list[dict],
    history_meta: list[dict],
    history_items: list[plex_client.WatchedItem],
    user_id: str,
    trending_titles: set[str],
    shown_recs: dict[str, float],
    pool_size: int,
    n: int,
    feedback_meta: dict[str, dict] | None = None,
) -> list[dict]:
    """
    Score candidates against the watched titles each one resembles, exclude
    suppressed titles, preserve the movie/TV ratio and keep the list like the
    taste: a corner of it offers no more than its share of the `n` picks and a
    little spare (taste.py), and a film series only its next film.
    Returns up to `pool_size` items, best match first, each marked with what
    the steps after the model need to hold the picks to those shares.
    """
    _, lang_counts = _build_fingerprint(history_meta, history_items)
    dominant_langs = {lang for lang, _ in lang_counts.most_common(3)} - {"en"}

    # Titles the user marked watched or disliked are never candidates; liked
    # titles may come back. Other recently shown titles are suppressed.
    feedback = cache.get_user_feedback(user_id)
    excluded = _feedback_excluded(feedback)
    feedback_liked = {fb["title"].lower() for fb in feedback if fb["rating"] == "like"}
    suppressed = {t for t in shown_recs if t not in feedback_liked}

    # A series moves on past a film marked watched here, but not past one that
    # was only shown lately: its next film stays the next one.
    candidates = _next_in_series([c for c in candidates if c["title"].lower() not in excluded])
    active = [c for c in candidates if c["title"].lower() not in suppressed]
    if len(active) < n:
        # Too few left: bring back the longest-ago shown titles, not all of them.
        oldest_first = sorted((c for c in candidates if c["title"].lower() in suppressed),
                              key=lambda c: shown_recs.get(c["title"].lower(), 0))
        active += oldest_first[:n - len(active)]

    # The prompt shows only MAX_CANDIDATE_PROMPT_ITEMS; keep the pool within
    # it so a movie-heavy user still gets their TV picks.
    pool_size = min(pool_size, MAX_CANDIDATE_PROMPT_ITEMS)
    # Preserve proportional movie/TV ratio from history
    history_types = [h["media_type"] for h in history_meta]
    movie_ratio = history_types.count("movie") / max(len(history_types), 1)
    n_movies = max(1, round(pool_size * movie_ratio))
    n_shows = pool_size - n_movies

    watched, disliked = taste.build_profiles(history_meta, history_items, feedback, feedback_meta)
    matcher = taste.Matcher(watched, disliked, active)
    ranked = matcher.rank(active, trending_titles, dominant_langs)
    movies = matcher.varied([c for c in ranked if c["media_type"] == "movie"], n_movies, picks=n)
    shows = matcher.varied([c for c in ranked if c["media_type"] != "movie"], n_shows, picks=n, beside=movies)
    pool = sorted(movies + shows, key=lambda c: c["_score"], reverse=True)
    matcher.mark_corners(pool, n)
    return pool


# ---------------------------------------------------------------------------
# How alike a finished list is
# ---------------------------------------------------------------------------

_last_variety: dict[str, dict] = {}


def _variety(chosen: list[dict]) -> dict:
    """{"picks", "alike"}: how many picks, and the most of them that stand for
    one corner of the taste (1 when no two do)."""
    alike = max((1 + sum(1 for other in chosen if id(other) in (meta.get("_corner") or ()))
                 for meta in chosen), default=0)
    return {"picks": len(chosen), "alike": alike}


def variety_of(user_id: str) -> dict | None:
    """The figure for the list last made for USER_ID by this process, if any."""
    return _last_variety.get(str(user_id))


# ---------------------------------------------------------------------------
# Deep cut (hidden gem) picker
# ---------------------------------------------------------------------------

def _pick_deep_cut(library_meta: list[dict], exclude_titles: set[str]) -> dict | None:
    """
    Find one 'deep cut': a library item that matches titles the user watched
    but is largely unknown (low TMDB vote_count). Needs the scores _prefilter
    set. Returns a rec dict with deep_cut=True, or None if nothing qualifies.
    """
    def qualifies(item: dict) -> bool:
        vote_count = item.get("vote_count")
        rating = float(item.get("tmdb_rating") or item.get("imdb_rating") or 0)
        max_votes = DEEP_CUT_MAX_VOTES["movie" if item.get("media_type") == "movie" else "show"]
        return (item["title"].lower() not in exclude_titles and bool(item.get("_matches"))
                and vote_count is not None and DEEP_CUT_MIN_VOTES <= vote_count <= max_votes
                and rating >= DEEP_CUT_MIN_RATING
                and (item.get("popularity") or 0) <= DEEP_CUT_MAX_POPULARITY
                and (item.get("seasons") or 0) <= DEEP_CUT_MAX_SEASONS
                and not item.get("in_collection"))

    best = max(filter(qualifies, library_meta), key=lambda item: item["_score"], default=None)
    if best is None:
        return None

    names = " and ".join(best["_matches"][:2])
    reason = (
        f"A deep cut: only {best.get('vote_count', '?')} ratings on TMDB, "
        f"but it closely matches {names} — a hidden gem worth discovering."
    )

    return {
        "title": best["title"],
        "year": best.get("year"),
        "type": "movie" if best.get("media_type") == "movie" else "tv",
        "reason": reason,
        "poster_url": best.get("poster_url"),
        "deep_cut": True,
        "_imdb_rating": best.get("imdb_rating"),
        "_tmdb_rating": best.get("tmdb_rating"),
    }

# ---------------------------------------------------------------------------
# Prompt formatting
# ---------------------------------------------------------------------------

def _fmt_meta(entry: dict, weight: float = 1.0) -> str:
    recency = " [recent]" if weight >= 3.0 else (" [this year]" if weight >= 2.0 else "")
    parts = [f"- {entry['title']} ({entry['year'] or '?'}) [{entry['media_type']}]{recency}"]
    if entry.get("genres"):
        parts.append(f"genres: {', '.join(entry['genres'][:5])}")
    if entry.get("keywords"):
        parts.append(f"themes: {', '.join(entry['keywords'][:6])}")
    if entry.get("cast"):
        parts.append(f"cast: {', '.join(entry['cast'])}")
    if entry.get("director"):
        parts.append(f"director/creator: {entry['director']}")
    if entry.get("original_language") and entry["original_language"] != "en":
        parts.append(f"language: {entry['original_language']}")

    ratings = []
    if entry.get("imdb_rating"):
        ratings.append(f"IMDB {entry['imdb_rating']}/10")
    if entry.get("tmdb_rating"):
        ratings.append(f"TMDB {entry['tmdb_rating']:.1f}/10")
    if entry.get("metascore"):
        ratings.append(f"Metascore {int(entry['metascore'])}")
    if entry.get("rt_score"):
        ratings.append(f"RT {entry['rt_score']}")
    if ratings:
        parts.append(f"ratings: {' | '.join(ratings)}")

    if entry.get("tv_status"):
        status = entry["tv_status"]
        if entry.get("network"):
            status = f"{entry['network']} ({status})"
        parts.append(f"status: {status}")
    if entry.get("awards"):
        parts.append(f"awards: {entry['awards'][:80]}")
    return " | ".join(parts)


def _format_history(
    history_meta: list[dict],
    history_items: list[plex_client.WatchedItem],
    matched: set[str] = frozenset(),
) -> str:
    """Titles candidates matched come first, so the prompt always shows them."""
    lines = []
    paired = sorted(
        zip(history_meta, history_items),
        key=lambda x: (x[0]["title"] in matched, _recency_weight(x[1].viewed_at)),
        reverse=True,
    )
    for meta, watched in paired[:MAX_HISTORY_PROMPT_ITEMS]:
        w = _recency_weight(watched.viewed_at)
        lines.append(_fmt_meta(meta, weight=w))
    return "\n".join(lines) if lines else "No history."


def _fmt_candidate(entry: dict) -> str:
    """
    Format a candidate for the AVAILABLE LIBRARY section.
    Title is on its own at the start so the LLM copies it exactly.
    """
    parts = [f'"{entry["title"]}" ({entry["year"] or "?"}) [{entry["media_type"]}]']
    if entry.get("genres"):
        parts.append(f"genres: {', '.join(entry['genres'][:5])}")
    if entry.get("keywords"):
        parts.append(f"themes: {', '.join(entry['keywords'][:5])}")
    ratings = []
    if entry.get("imdb_rating"):
        ratings.append(f"IMDB {entry['imdb_rating']}/10")
    if entry.get("tmdb_rating"):
        ratings.append(f"TMDB {entry['tmdb_rating']:.1f}/10")
    if ratings:
        parts.append(f"ratings: {' | '.join(ratings)}")
    if entry.get("original_language") and entry["original_language"] != "en":
        parts.append(f"language: {entry['original_language']}")
    if entry.get("_matches"):
        parts.append(f"matches: {'; '.join(entry['_matches'][:3])}")
    return " | ".join(parts)


def _format_candidates(candidates: list[dict]) -> str:
    return "\n".join(_fmt_candidate(e) for e in candidates[:MAX_CANDIDATE_PROMPT_ITEMS]) if candidates else "None."


def _format_feedback(feedback: list[dict]) -> str:
    if not feedback:
        return "No feedback recorded yet."
    lines = []
    for fb in feedback[-MAX_FEEDBACK_PROMPT_ITEMS:]:
        emoji = {"like": "👍", "dislike": "👎", "watched": "✓"}.get(fb["rating"], "?")
        note = f' — "{fb["note"]}"' if fb.get("note") else ""
        lines.append(f"  {emoji} {fb['title']}{note}")
    return "\n".join(lines)


def _build_prompt(history_text: str, candidates_text: str, feedback_text: str,
                  n: int, top_genres: str = "") -> str:
    genre_line = f"\nUSER'S TOP GENRES (by watch frequency): {top_genres}\n" if top_genres else ""
    return f"""\
USER WATCH HISTORY ([recent] = watched within 90 days):
{history_text}
{genre_line}
USER FEEDBACK ON PAST RECOMMENDATIONS:
{feedback_text}

AVAILABLE LIBRARY — select ONLY from these titles the user has not yet watched.
Listed best match first; "matches" names the watched titles each one most resembles:
{candidates_text}

TASK:
Choose exactly {n} titles from AVAILABLE LIBRARY that best match this user's taste.
Prefer titles supported by several matches, and cover the user's different tastes rather than one.
Weight: fit with its matches, tone, then critical ratings.
Do NOT invent titles. Match movie/TV ratio to the user's viewing habits.

Return a JSON array of exactly {n} objects. Each object must be wrapped in curly braces {{}}.
Example format (DO NOT copy these titles — use only titles from AVAILABLE LIBRARY):
[
  {{"title": "Example Movie", "year": 2024, "type": "movie", "reason": "Because you watched X and Y, ...", "poster_url": null}},
  {{"title": "Example Show", "year": 2023, "type": "tv", "reason": "Because you watched Z, ...", "poster_url": null}}
]

Rules:
- "title": exact match from AVAILABLE LIBRARY — no year, no [type] suffix
- "year": integer or null
- "type": "movie" or "tv"
- "reason": one sentence starting with "Because you watched", naming only titles from that candidate's matches
- "poster_url": always null

Raw JSON array only. No variable names, no prose, no markdown.\
"""


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

async def get_recommendations(user_id: str, force: bool = False) -> list[dict]:
    # plexapi and the flock/fsync cache helpers are synchronous; run them in a
    # worker thread so a regeneration never stalls the API event loop.
    if not force:
        cached = await asyncio.to_thread(cache.cache_get, user_id)
        if cached is not None:
            return cached

    # 1. Watch history (per-user, with timestamps)
    history = await asyncio.to_thread(plex_client.get_watch_history, user_id)
    watched_titles = {item.title.lower() for item in history}

    # 2. In-progress titles (exclude from candidates)
    in_progress = await asyncio.to_thread(plex_client.get_in_progress_titles, user_id)

    # 3. Unwatched library candidates (excludes watched + in-progress). Plex's
    # play state covers watches too old to still be in the capped history.
    try:
        watched_keys = await asyncio.to_thread(plex_client.get_watched_rating_keys, user_id)
    except Exception as exc:
        log.warning("Could not read Plex watched state for %s; using history only: %s", user_id, exc)
        watched_keys = set()
    library_items = await asyncio.to_thread(_get_unwatched_library, watched_titles, in_progress, watched_keys)
    if not library_items:
        return []

    # 4. Metadata for what the user watched and rated
    feedback = await asyncio.to_thread(cache.get_user_feedback, user_id)
    history_batch = [(i.title, i.year, i.media_type) for i in history]
    history_meta, feedback_meta = await asyncio.gather(
        _enrich_all(history_batch, [list(getattr(i, "genres", None) or []) for i in history])
        if history_batch else asyncio.sleep(0, result=[]),
        _enrich_feedback(feedback),
    )

    # 5. Shortlist: TMDB's lists around watched titles, plus a genre pre-score
    watched_profiles, _ = taste.build_profiles(history_meta, history, feedback, feedback_meta)
    shortlist = _merge_shortlist(
        taste.related_items(library_items, watched_profiles, PRESCORE_POOL),
        _prescore_by_plex_genres(library_items, history),
        PRESCORE_POOL,
    )

    async def _get_trending_titles() -> set[str]:
        try:
            trending = await tmdb_client.get_trending("all", "week")
            return {m.title.lower() for m in trending}
        except Exception:
            return set()

    enrich_batch = [(d["title"], d["year"], d["media_type"]) for d in shortlist]
    library_meta, trending_titles = await asyncio.gather(
        _enrich_all(enrich_batch, [d.get("plex_genres") or [] for d in shortlist]), _get_trending_titles())
    for meta, source in zip(library_meta, shortlist):
        meta["rating_key"] = source.get("rating_key")

    # 6. Shown-rec suppression data
    shown_recs = await asyncio.to_thread(cache.get_shown_recs, user_id)

    # 7. Pre-filter enriched candidates to focused pool
    n = min(MAX_RECS, len(shortlist))
    # Reserve one slot for the deep cut; LLM fills n-1
    llm_n = max(1, n - 1)
    candidates = _prefilter(
        library_meta, history_meta, history,
        user_id, trending_titles, shown_recs, CANDIDATE_POOL_SIZE, llm_n, feedback_meta,
    )

    # 8. Build prompt with recency-ordered history + top genres
    genre_weights, _ = _build_fingerprint(history_meta, history)
    top_genres_str = ", ".join(g for g, _ in genre_weights.most_common(8))
    matched = {title for c in candidates for title in c.get("_matches", [])[:3]}
    history_text = _format_history(history_meta, history, matched)
    candidates_text = _format_candidates(candidates)
    feedback_text = _format_feedback(feedback)
    prompt = _build_prompt(history_text, candidates_text, feedback_text, llm_n,
                           top_genres=top_genres_str)

    # 9. Call LLM
    raw_recs: list | dict = await llm_client.generate_json(prompt, system=SYSTEM_PROMPT)
    if isinstance(raw_recs, dict):
        if raw_recs.get("title"):
            raw_recs = [raw_recs]
        else:
            nested = raw_recs.get("recommendations") or raw_recs.get("items") or raw_recs.get("results")
            raw_recs = nested if isinstance(nested, list) else []

    # 10. Post-process LLM recs
    meta_by_identity = {
        (_llm_title_key(e["title"]), e.get("year"), e.get("media_type")): e
        for e in candidates
    }
    title_candidates: dict[str, list[dict]] = {}
    for candidate in candidates:
        title_candidates.setdefault(_llm_title_key(candidate["title"]), []).append(candidate)
    excluded = _feedback_excluded(feedback)
    recs: list[dict] = []
    seen: set[str] = set()
    chosen: list[dict] = []   # the candidates behind recs, in the same order
    set_aside = 0             # picks of the model's that would have made the list lopsided
    picks_per_match: Counter = Counter()
    history_titles = {item.title for item in history}

    def _reason(meta: dict, reason) -> str:
        """The model's reason if it names only this title's real matches."""
        matches = meta.get("_matches")
        if not matches:
            return str(reason or DEFAULT_REASON)[:500]
        named = taste.titles_named(str(reason or ""), history_titles)
        if named and named <= set(matches):
            return str(reason)[:500]
        return taste.explain(meta)[:500]

    def _has_room(meta: dict, extra: int | None = 0) -> bool:
        """So the list is not all one corner of the user's taste: no more from
        one corner than its share of the list (_prefilter marks it), and no more
        picks on one watched title than MAX_PICKS_PER_MATCH unless that share is
        larger. EXTRA loosens each by that many; None lifts them."""
        if extra is None:
            return True
        matches = meta.get("_matches")
        allowed = meta.get("_allowance")
        if matches and picks_per_match[matches[0]] >= max(MAX_PICKS_PER_MATCH, allowed or 0) + extra:
            return False
        if allowed is None:
            return True
        corner = meta.get("_corner") or ()
        return sum(1 for pick in chosen if id(pick) in corner) < allowed + extra

    def _canonical(meta: dict, reason) -> dict:
        if meta.get("_matches"):
            picks_per_match[meta["_matches"][0]] += 1
        chosen.append(meta)
        return {
            "title": meta["title"],
            "year": meta.get("year"),
            "type": "movie" if meta.get("media_type") == "movie" else "tv",
            "reason": _reason(meta, reason),
            "poster_url": meta.get("poster_url"),
            "_rating_key": meta.get("rating_key"),
            "_imdb_rating": meta.get("imdb_rating"),
            "_tmdb_rating": meta.get("tmdb_rating"),
        }

    for rec in raw_recs:
        if not isinstance(rec, dict):
            continue
        key = _llm_title_key(rec.get("title", ""))
        rec_type = "show" if rec.get("type") in ("tv", "show") else "movie"
        meta = meta_by_identity.get((key, rec.get("year"), rec_type))
        if meta is None:
            matches = title_candidates.get(key, [])
            meta = matches[0] if len(matches) == 1 else None
        if not meta:
            log.warning("Discarding LLM title outside candidate allowlist: %r", rec.get("title"))
            continue
        title_lower = meta["title"].lower()
        if title_lower in seen or title_lower in excluded:
            continue
        if not _has_room(meta):
            set_aside += 1
            continue
        seen.add(title_lower)
        recs.append(_canonical(meta, rec.get("reason")))
        if len(recs) >= llm_n:
            break

    # Too few usable picks (titles outside the pool, a cut-off reply, more from
    # one corner of the taste than its share): top up from the best-scoring
    # candidates rather than sync a near-empty set that would replace the
    # user's whole Plex list.
    if len(recs) < llm_n:
        # Routine when the model only leaned too far one way; worth a warning otherwise.
        log.log(logging.INFO if len(recs) + set_aside >= llm_n else logging.WARNING,
                "LLM gave %d usable picks of %d for %s (%d more set aside to keep the list varied); "
                "topping up from the best candidates", len(recs), llm_n, user_id, set_aside)
        # Each corner gets a little more room at a time, so what is short is made
        # up evenly; in the end a full list beats a varied short one. A title
        # that resembles nothing the user watched waits for the last pass: one
        # more from a full corner is the better pick.
        for extra in (*range(llm_n), None):
            for meta in candidates:
                if len(recs) >= llm_n:
                    break
                if extra is not None and not meta.get("_matches"):
                    continue
                title_lower = meta["title"].lower()
                if title_lower not in seen and title_lower not in excluded and _has_room(meta, extra):
                    seen.add(title_lower)
                    recs.append(_canonical(meta, None))
            if len(recs) >= llm_n:
                break

    _last_variety[str(user_id)] = _variety(chosen)
    log.info("Variety for %s: %d picks, at most %d from one corner of the taste",
             user_id, len(chosen), _last_variety[str(user_id)]["alike"])

    # 10b. Deep cut — pick one hidden gem the LLM wouldn't normally choose
    deep_cut = _pick_deep_cut(
        library_meta, exclude_titles=seen | set(shown_recs) | excluded | watched_titles | trending_titles,
    )
    if deep_cut:
        recs.append(deep_cut)
    if not recs:
        return []  # nothing to show: keep the previous cache and Plex set

    await asyncio.to_thread(cache.cache_set, user_id, recs)
    # Suppression (cache.mark_shown_recs) happens once picks reach Plex
    # (plex_sync.mark_delivered): generating alone, or a failed sync, used to
    # hide each user's best candidates for SUPPRESSION_DAYS.
    return recs
