"""
Plex client — per-user watch history, token management, in-progress detection.
"""
import json
import logging
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from dotenv import load_dotenv
import requests
from plexapi.server import PlexServer

load_dotenv()

PLEX_URL = os.getenv("PLEX_URL", "http://localhost:32400")
PLEX_TOKEN = os.getenv("PLEX_TOKEN", "")
MIN_WATCH_PCT = float(os.getenv("MIN_WATCH_PCT", "0.70"))
ADMIN_USERNAME_OVERRIDE = os.getenv("PLEXMIND_ADMIN_USERNAME", "").strip()
USER_CACHE_FILE = os.getenv("PLEXMIND_USERS_CACHE_FILE", "data/plex_users_cache.json")
HISTORY_LIMIT = int(os.getenv("HISTORY_LIMIT", "2000"))
log = logging.getLogger("plexmind.plex_client")


@dataclass
class WatchedItem:
    title: str
    year: int | None
    media_type: str                    # "movie" | "show"
    genres: list[str] = field(default_factory=list)
    rating: float | None = None
    tmdb_id: int | None = None
    plex_key: str = ""
    viewed_at: float | None = None     # Unix timestamp of last watch
    view_percent: float | None = None  # 0.0–1.0 if known
    plays: int = 1                     # times watched (movies)
    episodes_watched: int | None = None
    episode_total: int | None = None
    user_rating: float | None = None   # the user's own Plex star rating, out of 10


def _get_server() -> PlexServer:
    return PlexServer(PLEX_URL, PLEX_TOKEN)


def _user_cache_path() -> str:
    return USER_CACHE_FILE if os.path.isabs(USER_CACHE_FILE) else os.path.join(os.getcwd(), USER_CACHE_FILE)


def _read_cached_users() -> list[dict]:
    try:
        with open(_user_cache_path(), "r", encoding="utf-8") as fh:
            users = json.load(fh)
        return users if isinstance(users, list) else []
    except Exception:
        return []


def _write_cached_users(users: list[dict]) -> None:
    try:
        path = _user_cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(users, fh, indent=2)
    except Exception:
        pass


def _admin_username(fallback: str | None = None) -> str:
    """Return the configured or discovered Plex admin display name."""
    if ADMIN_USERNAME_OVERRIDE:
        return ADMIN_USERNAME_OVERRIDE
    if fallback:
        return fallback
    try:
        res = requests.get(
            f"{PLEX_URL.rstrip('/')}/myplex/account",
            params={"X-Plex-Token": PLEX_TOKEN},
            timeout=10,
        )
        res.raise_for_status()
        root = ET.fromstring(res.text)
        return root.attrib.get("username") or "Admin"
    except Exception:
        return "Admin"


def _local_accounts(server: PlexServer) -> list[dict]:
    """Return accounts exposed by the local Plex server without calling Plex.tv."""
    try:
        res = requests.get(
            f"{PLEX_URL.rstrip('/')}/accounts",
            params={"X-Plex-Token": PLEX_TOKEN},
            timeout=10,
        )
        res.raise_for_status()
        root = ET.fromstring(res.text)
    except Exception:
        return []

    accounts: list[dict] = []
    for account in root.findall("Account"):
        account_id = account.attrib.get("id") or account.attrib.get("key", "").split("/")[-1]
        username = account.attrib.get("name") or account.attrib.get("title") or account.attrib.get("username")
        if not account_id or not username:
            continue
        accounts.append({"id": str(account_id), "username": username, "type": "managed"})
    return accounts


def server_reachable(timeout: float = 3.0) -> tuple[bool, str]:
    """(usable, reason) for a quick authenticated request to the Plex server.
    /identity answers without a token, so it showed a revoked token as healthy."""
    try:
        res = requests.get(f"{PLEX_URL.rstrip('/')}/library/sections",
                           headers={"Accept": "application/json", "X-Plex-Token": PLEX_TOKEN}, timeout=timeout)
    except requests.RequestException as exc:
        return False, type(exc).__name__
    if res.status_code in (401, 403):
        return False, "Plex rejected PlexMind's token: sign in again or use Reconnect Plex"
    return (res.status_code == 200, "" if res.status_code == 200 else f"HTTP {res.status_code}")


def get_users() -> list[dict]:
    """Return list of managed users + admin. Each dict has id and username."""
    server = _get_server()
    users = []
    try:
        account = server.myPlexAccount()
        users.append({"id": "admin", "username": _admin_username(account.username), "type": "admin"})
        try:
            for u in account.users():
                # Home users are managed by this account; anyone else is a friend the library is shared with.
                users.append({"id": str(u.id), "username": u.title, "type": "managed" if getattr(u, "home", False) else "shared"})
        except Exception:
            pass
        _write_cached_users(users)
    except Exception:
        users = _read_cached_users()
        if not users:
            admin_username = _admin_username()
            users.append({"id": "admin", "username": admin_username, "type": "admin"})
            for local_user in _local_accounts(server):
                if local_user.get("username", "").casefold() == admin_username.casefold():
                    continue
                users.append(local_user)

    if ADMIN_USERNAME_OVERRIDE:
        found_admin = False
        filtered = []
        for user in users:
            if user.get("type") == "admin":
                user = {**user, "id": "admin", "username": ADMIN_USERNAME_OVERRIDE}
                found_admin = True
            elif user.get("username", "").casefold() == ADMIN_USERNAME_OVERRIDE.casefold():
                continue
            filtered.append(user)
        if not found_admin:
            filtered.insert(0, {"id": "admin", "username": ADMIN_USERNAME_OVERRIDE, "type": "admin"})
        users = filtered

    seen = set()
    unique = []
    for user in users:
        key = (user.get("type"), user.get("id"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(user)
    return unique


def get_user_token(user_id: str) -> str | None:
    """
    Return a Plex auth token for a managed user, or None if unavailable.
    Admin always returns the server token.
    """
    if user_id == "admin":
        return PLEX_TOKEN
    try:
        server = _get_server()
        account = server.myPlexAccount()
        managed = {str(u.id): u for u in account.users()}
        if user_id in managed:
            return account.user(managed[user_id].title).get_token(server.machineIdentifier)
    except Exception as exc:
        log.warning("Could not obtain Plex token for managed user %s: %s", user_id, exc)
    return None


def get_watch_history(user_id: str) -> list[WatchedItem]:
    """
    Return deduplicated watch history for the given user.
    TV shows are deduplicated to one entry per show.
    Movies watched less than MIN_WATCH_PCT are excluded.
    """
    server = _get_server()

    if user_id != "admin":
        try:
            account = server.myPlexAccount()
            managed = {str(u.id): u for u in account.users()}
            if user_id not in managed:
                # Otherwise the admin token stays in use and this user gets the admin's history.
                raise LookupError("not a managed or shared user of this server")
            token = account.user(managed[user_id].title).get_token(server.machineIdentifier)
            server = PlexServer(PLEX_URL, token)
        except Exception as exc:
            raise RuntimeError(f"Cannot obtain token for user {user_id}: {exc}") from exc

    seen_shows: set[str] = set()
    items: list[WatchedItem] = []
    movie_plays: dict[str, int] = {}
    show_episodes: dict[str, set] = {}
    show_last_seen: dict[str, float] = {}

    try:
        history = server.library.history(maxresults=HISTORY_LIMIT)
    except Exception as exc:
        raise RuntimeError(f"Failed to fetch Plex history: {exc}") from exc

    for entry in history:
        media_type = entry.type

        # Skip non-video entries (music tracks, photos)
        if media_type not in ("movie", "episode"):
            continue

        # viewedAt is a datetime; convert to Unix timestamp
        viewed_at_dt = getattr(entry, "viewedAt", None)
        viewed_at = viewed_at_dt.timestamp() if viewed_at_dt else None

        if media_type == "movie":
            # Partial-watch filter using viewOffset vs duration on library item
            view_pct = None
            user_rating = None
            try:
                lib_item = server.fetchItem(entry.key)
                user_rating = getattr(lib_item, "userRating", None)
                dur = getattr(lib_item, "duration", None)
                off = getattr(lib_item, "viewOffset", None)
                if dur and dur > 0 and off is not None:
                    view_pct = (off / dur) if off > 0 else (1.0 if getattr(lib_item, "viewCount", 0) > 0 else 0.0)
                    # If currently paused mid-way AND viewCount == 0 → partial watch → skip
                    view_count = getattr(lib_item, "viewCount", 1)
                    if view_count == 0 and view_pct < MIN_WATCH_PCT:
                        continue
            except Exception:
                pass

            movie_plays[entry.title.lower()] = movie_plays.get(entry.title.lower(), 0) + 1
            items.append(WatchedItem(
                user_rating=user_rating,
                title=entry.title,
                year=getattr(entry, "year", None),
                media_type="movie",
                genres=[g.tag for g in getattr(entry, "genres", [])],
                rating=getattr(entry, "audienceRating", None),
                plex_key=entry.key,
                viewed_at=viewed_at,
                view_percent=view_pct,
            ))

        elif media_type == "episode":
            show_title = getattr(entry, "grandparentTitle", None) or entry.title
            show_episodes.setdefault(show_title, set()).add(getattr(entry, "ratingKey", None) or entry.key)
            show_last_seen[show_title] = max(show_last_seen.get(show_title, 0), viewed_at or 0)
            if show_title in seen_shows:
                continue
            seen_shows.add(show_title)
            try:
                show = entry.show() if getattr(entry, "grandparentKey", None) else None
            except Exception:
                show = None
            genres = [g.tag for g in getattr(show, "genres", [])] if show else []
            items.append(WatchedItem(
                title=show_title,
                year=getattr(show, "year", None) if show else None,
                media_type="show",
                genres=genres,
                rating=getattr(show, "audienceRating", None) if show else None,
                plex_key=getattr(show, "key", entry.key),
                viewed_at=viewed_at,
                episode_total=getattr(show, "leafCount", None) if show else None,
                user_rating=getattr(show, "userRating", None) if show else None,
            ))

    # Deduplicate movies by title (keep most recent)
    seen: dict[tuple, WatchedItem] = {}
    for item in items:
        key = (item.title.lower(), item.media_type)
        existing = seen.get(key)
        if not existing or (item.viewed_at or 0) > (existing.viewed_at or 0):
            seen[key] = item

    for item in seen.values():
        if item.media_type == "show":
            item.episodes_watched = len(show_episodes.get(item.title, ()))
            item.viewed_at = show_last_seen.get(item.title) or item.viewed_at
        else:
            item.plays = movie_plays.get(item.title.lower(), 1)
    return list(seen.values())


def get_watched_rating_keys(user_id: str) -> set[str]:
    """Rating keys of library items this user has watched, from Plex's own
    per-user play state: any view of a movie, any watched episode of a show.
    The history feed is capped at HISTORY_LIMIT entries (each episode is one),
    so a title watched long ago falls off it and was recommended again."""
    server = _get_server()
    if user_id != "admin":
        token = get_user_token(user_id)
        if not token:
            log.warning("No Plex token for user %s; watched state comes from history only", user_id)
            return set()
        server = PlexServer(PLEX_URL, token)
    keys: set[str] = set()
    for section in server.library.sections():
        kind = getattr(section, "type", "")
        if kind not in ("movie", "show"):
            continue
        try:
            for item in section.all():
                if kind == "movie":
                    watched = (getattr(item, "viewCount", 0) or 0) > 0
                else:
                    watched = (getattr(item, "viewedLeafCount", 0) or 0) > 0
                if watched:
                    keys.add(str(item.ratingKey))
        except Exception as exc:
            log.warning("Could not read watched state of section %s: %s", getattr(section, "title", "?"), exc)
    return keys


def get_in_progress_titles(user_id: str) -> set[str]:
    """
    Return lowercase titles of items currently in progress (started but not finished).
    These are excluded from the candidate pool so we don't re-recommend them.
    """
    server = _get_server()
    if user_id != "admin":
        token = get_user_token(user_id)
        if not token:
            log.warning("Skipping in-progress lookup for managed user %s because no Plex token is available", user_id)
            return set()
        try:
            server = PlexServer(PLEX_URL, token)
        except Exception as exc:
            log.warning("Skipping in-progress lookup for managed user %s: %s", user_id, exc)
            return set()
    try:
        on_deck = server.library.onDeck()
        return {getattr(i, "title", "").lower() for i in on_deck}
    except Exception:
        return set()
