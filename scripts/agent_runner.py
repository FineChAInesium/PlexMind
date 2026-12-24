#!/usr/bin/env python3
"""
PlexMind agent runner: the only program in the agent companion container.

PlexMind writes task folders into the folder both containers share
(DATA_DIR/agent, mounted here as /work). This program hands them, one at a
time, to Google's Antigravity CLI (agy) in headless mode, and keeps a status
file there so PlexMind knows how the agent is doing. See scripts/agent_task.py
for the files of a task.

What it does and does not do, on purpose:

- It runs the unmodified CLI with a fixed command and a fixed prompt. PlexMind
  supplies files and a model name, never a command line.
- It never touches the CLI's sign-in. The server's owner signs in once
  (`agy login --no-browser` inside this container); the CLI keeps that in
  its own home, which PlexMind's container does not mount.
- One task at a time, with a pause after each, and none while the allowance
  is under the share its owner wants left alone. A task is a whole file.
- The CLI is not in the image. At first start it is fetched from Google with
  Google's own installer, into this container's home.

Settings (environment):
  AGENT_WORK_DIR              the shared folder (/work)
  AGENT_CLI                   the CLI's name or path (agy)
  AGENT_INSTALL_CLI           0 to never fetch the CLI (1)
  AGENT_TASK_PAUSE_SECONDS    rest after each task (30)
  AGENT_RESERVE_PCT           allowance to leave alone when a task names none (25)
  AGENT_TASK_MAX_AGE_HOURS    a task older than this is dropped unstarted (6)
  PUID, PGID                  the user this runs as when started as root (1000, 1000);
                              PUID=0 stays root, which is best avoided
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

PROTOCOL = 1
PROMPT = "Read TASK.md in this folder and carry it out."
OUTPUT = {"translation": "translated.json"}
INSTALLER = "https://antigravity.google/cli/install.sh"
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
SIGN_IN_HINT = "Sign in inside the agent container: agy login --no-browser"


def setting(name: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(os.getenv(name, str(default)))))
    except ValueError:
        return default


WORK = Path(os.getenv("AGENT_WORK_DIR", "/work"))
CLI = os.getenv("AGENT_CLI", "agy")
PAUSE = setting("AGENT_TASK_PAUSE_SECONDS", 30, 0, 3600)
RESERVE = setting("AGENT_RESERVE_PCT", 25, 0, 95)
MAX_AGE = setting("AGENT_TASK_MAX_AGE_HOURS", 6, 1, 168) * 3600
HEARTBEAT = setting("AGENT_HEARTBEAT_SECONDS", 20, 1, 60)

_lock = threading.Lock()
_status: dict = {"protocol": PROTOCOL, "cli": "", "signed_in": False, "state": "setup", "task": "", "note": "",
                 "models": [], "allowance": []}
_stop = threading.Event()
_child: subprocess.Popen | None = None


def say(message: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {scrub(message)}", flush=True)


def scrub(text: str, limit: int = 300) -> str:
    """Printable, short, and without an account's address in it."""
    text = EMAIL.sub("<email>", text)
    return "".join(ch if ch.isprintable() else " " for ch in text).strip()[:limit]


def write_json(path: Path, data: dict) -> None:
    """Whole or not at all: PlexMind reads these while they are written."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except OSError:
        Path(temporary).unlink(missing_ok=True)
        raise


def update(**changes) -> None:
    """Change what PlexMind is told, and tell it now."""
    with _lock:
        _status.update(changes)
        snapshot = {**_status, "updated": int(time.time())}
    try:
        write_json(WORK / "status.json", snapshot)
    except OSError as exc:
        say(f"Cannot write {WORK / 'status.json'}: {exc}")


def heartbeat() -> None:
    while not _stop.wait(HEARTBEAT):
        update()


def drop_privileges() -> None:
    """Started as root (the usual way), become PUID:PGID after making the
    shared folder and the home its own. Started as another user, stay it."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    if os.getenv("PUID", "").strip() == "0":
        say("PUID=0: staying root. The agent is safer as a plain user.")
        return
    uid, gid = setting("PUID", 1000, 1, 65534), setting("PGID", 1000, 1, 65534)
    home = Path(os.environ.get("HOME", "/home/agent"))
    for top in (WORK, WORK / "tasks", home):
        top.mkdir(parents=True, exist_ok=True)
    for top in (WORK, WORK / "tasks"):
        os.chown(top, uid, gid)
    if home.stat().st_uid != uid:
        for folder, names, files in os.walk(home):
            for name in (".", *names, *files):
                try:
                    os.chown(os.path.join(folder, name), uid, gid, follow_symlinks=False)
                except OSError:
                    pass
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    # As its owner now: root here has no right to change a mode it does not own.
    try:
        os.chmod(home, 0o700)
    except OSError as exc:
        say(f"Could not close {home} to other users: {exc}")


def ensure_settings() -> None:
    """The CLI's settings for unattended work, written once and then left to
    the owner: no shell commands, nothing read from or written to its own
    home (where the sign-in is), and no paid credits once the plan's
    allowance is gone."""
    home = Path.home()
    path = home / ".gemini" / "antigravity-cli" / "settings.json"
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    work = str(WORK)
    path.write_text(json.dumps({
        "useG1Credits": False,
        "permissions": {
            "allow": [f"read_file({work})", f"write_file({work})"],
            "deny": ["command(*)", f"read_file({home})", f"write_file({home})"],
        },
    }, indent=2) + "\n", encoding="utf-8")
    say(f"Wrote the CLI's settings for unattended work to {path}")


def run_cli(*args: str, timeout: int = 90) -> tuple[int, str]:
    """(exit code, output) of a short CLI call; (-1, why) when it cannot run."""
    try:
        done = subprocess.run([CLI, *args], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, type(exc).__name__
    return done.returncode, done.stdout + done.stderr


def install_cli() -> None:
    """Fetch the CLI with Google's installer when it is not here yet."""
    if shutil.which(CLI):
        return
    if os.getenv("AGENT_INSTALL_CLI", "1") == "0":
        update(state="setup", note="The Antigravity CLI is not installed, and AGENT_INSTALL_CLI=0 says not to fetch it")
        return
    update(state="setup", note="Fetching the Antigravity CLI from Google")
    say(f"The Antigravity CLI is not installed; fetching Google's installer from {INSTALLER}")
    try:
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "install.sh"
            with urllib.request.urlopen(INSTALLER, timeout=60) as reply:
                script.write_bytes(reply.read(1_000_000))
            done = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=1200,
                                  stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
        for line in (done.stdout + done.stderr).splitlines()[-12:]:
            say(f"installer: {line}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        say(f"The installer could not be run: {type(exc).__name__}: {exc}")
    if not shutil.which(CLI):
        update(note="The Antigravity CLI could not be installed; see this container's log")


def cli_version() -> str:
    code, output = run_cli("--version")
    return scrub(output.splitlines()[0], 40) if code == 0 and output.strip() else ""


def signed_in() -> bool:
    return run_cli("login", "--status")[0] == 0


def read_models() -> list:
    code, output = run_cli("models")
    models = []
    for line in output.splitlines() if code == 0 else []:
        name, _, label = line.partition("\t")
        if MODEL.fullmatch(name.strip()) and label.strip():
            models.append({"id": name.strip(), "name": scrub(label, 80)})
    return models


def read_allowance() -> list:
    """What is left of the plan's allowance, per model group and window."""
    code, output = run_cli("usage", "--json")
    try:
        groups = json.loads(output[output.index("{"):])["command"]["data"]["groups"] if code == 0 else []
    except (ValueError, KeyError, TypeError):
        groups = []
    left = []
    for group in groups if isinstance(groups, list) else []:
        for bucket in (group.get("buckets") or []) if isinstance(group, dict) else []:
            share = bucket.get("remaining_fraction") if isinstance(bucket, dict) else None
            if isinstance(share, (int, float)) and not isinstance(share, bool) and 0 <= share <= 1:
                left.append({"group": scrub(str(group.get("name", "")), 60), "window": scrub(str(bucket.get("window", "")), 20),
                             "remaining_pct": int(share * 100), "resets": scrub(str(bucket.get("reset_time", "")), 40)})
    return left


def short_of_allowance(allowance: list, model: str, reserve: int) -> str:
    """Why a task must wait for the allowance, or "" when it need not. The
    model's own group counts; an unknown model answers to every group."""
    family = "claude" if model.lower().startswith(("claude", "gpt")) else "gemini"
    mine = [item for item in allowance if family in item["group"].lower()] or allowance
    low = [item for item in mine if item["remaining_pct"] < reserve]
    if not low:
        return ""
    worst = min(low, key=lambda item: item["remaining_pct"])
    until = f"; it refills by {worst['resets']}" if worst["resets"] else ""
    return (f"{worst['remaining_pct']}% of the {worst['window']} allowance is left ({worst['group']}), "
            f"under the {reserve}% kept free{until}")


def read_request(folder: Path) -> dict | None:
    path = folder / "request.json"
    try:
        if path.is_symlink() or path.stat().st_size > 20_000:
            return None
        request = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return request if isinstance(request, dict) else None


def pending() -> list[Path]:
    """Task folders with a request and no result, oldest first."""
    found = []
    try:
        folders = list((WORK / "tasks").iterdir())
    except OSError:
        return []
    for folder in folders:
        if not TASK_ID.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        request = folder / "request.json"
        if request.is_file() and not (folder / "result.json").exists():
            try:
                found.append((request.stat().st_mtime, folder))
            except OSError:
                pass
    return [folder for _, folder in sorted(found)]


def finish(folder: Path, ok: bool, reason: str = "", detail: str = "", **more) -> None:
    try:
        write_json(folder / "result.json", {"protocol": PROTOCOL, "id": folder.name, "ok": ok, "reason": reason,
                                            "detail": scrub(detail), "finished": int(time.time()), **more})
    except OSError as exc:
        say(f"Cannot write the result of {folder.name}: {exc}")
    say(f"Task {folder.name}: {'done' if ok else 'failed (' + reason + ')'}"
        + (f" in {int(more['seconds'])} s" if "seconds" in more else ""))


def why_failed(code: int, envelope: dict, notes: str) -> tuple[str, str]:
    said = f"{envelope.get('error') or ''} {notes}".strip()
    lowered = said.lower()
    if "authentication" in lowered or "not signed in" in lowered or "logged in" in lowered:
        return "signed_out", SIGN_IN_HINT
    if any(word in lowered for word in ("quota", "resource_exhausted", "rate limit", "limit reached", "exhausted")):
        return "allowance", said
    return "agent_error", said or f"the CLI exited {code}"


def run_task(folder: Path, request: dict) -> None:
    """One headless run of the CLI in FOLDER; result.json says how it went."""
    global _child
    kind = request.get("kind")
    if kind not in OUTPUT:
        return finish(folder, False, "agent_error", f"this runner does not know the task kind {kind!r}")
    model = request.get("model") if isinstance(request.get("model"), str) else ""
    if model and not MODEL.fullmatch(model):
        return finish(folder, False, "agent_error", "the model name is not a plain model name")
    minutes = request.get("timeout_minutes")
    minutes = max(1, min(120, minutes)) if isinstance(minutes, int) and not isinstance(minutes, bool) else 30
    wanted = folder / OUTPUT[kind]
    try:
        wanted.unlink(missing_ok=True)
    except OSError:
        pass
    command = [CLI, "-p", PROMPT, "--mode", "accept-edits", "--output-format", "json", "--print-timeout", f"{minutes}m"]
    if model:
        command += ["--model", model]
    update(state="working", task=folder.name, note="")
    say(f"Task {folder.name}: starting ({kind}{', model ' + model if model else ''})")
    started = time.time()
    reason = ""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            _child = subprocess.Popen(command, cwd=folder, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        except OSError as exc:
            update(state="idle", task="")
            return finish(folder, False, "no_cli", f"the CLI could not be started: {type(exc).__name__}")
        while _child.poll() is None:
            if (folder / "cancel").exists():
                reason = "cancelled"
            elif time.time() - started > minutes * 60 + 120:
                reason = "timeout"
            elif _stop.is_set():
                reason = "cancelled"
            if reason:
                _child.terminate()
                try:
                    _child.wait(15)
                except subprocess.TimeoutExpired:
                    _child.kill()
                break
            time.sleep(1)
        code = _child.wait()
        _child = None
        out.seek(0)
        err.seek(0)
        printed = out.read(2_000_000).decode("utf-8", "replace")
        notes = err.read(20_000).decode("utf-8", "replace")
    try:
        envelope = json.loads(printed[printed.index("{"):])
    except ValueError:
        envelope = {}
    if not isinstance(envelope, dict):
        envelope = {}
    usage = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}
    facts = {"seconds": round(time.time() - started, 1), "model": model,
             "turns": envelope.get("num_turns") if isinstance(envelope.get("num_turns"), int) else None,
             "usage": {key: value for key, value in usage.items() if isinstance(value, int)}}
    update(state="idle", task="")
    if reason:
        return finish(folder, False, reason, "", **facts)
    if code == 0 and envelope.get("status") == "SUCCESS":
        try:
            written = wanted.is_file() and not wanted.is_symlink() and wanted.stat().st_size > 0
        except OSError:
            written = False
        if written:
            return finish(folder, True, **facts)
        return finish(folder, False, "no_output", str(envelope.get("response") or "")[:200], **facts)
    return finish(folder, False, *why_failed(code, envelope, notes), **facts)


def rest(seconds: float) -> None:
    _stop.wait(seconds)


def main() -> int:
    drop_privileges()
    try:
        (WORK / "tasks").mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        say(f"Cannot use {WORK}: {exc}. Mount PlexMind's data/agent folder there, writable.")
        return 1
    signal.signal(signal.SIGTERM, lambda *_: (_stop.set(), _child and _child.terminate()))
    signal.signal(signal.SIGINT, lambda *_: (_stop.set(), _child and _child.terminate()))
    update()
    threading.Thread(target=heartbeat, daemon=True).start()
    ensure_settings()
    install_cli()

    tried = checked = looked = listed = 0.0
    was_signed_in = None
    while not _stop.is_set():
        now = time.time()
        if not shutil.which(CLI):
            if now - tried > 3600:
                tried = now
                install_cli()
            rest(30)
            continue
        # Often while signed out, so a fresh sign-in is noticed soon.
        if now - checked > (120 if _status["signed_in"] else 20):
            checked = now
            version, inside = cli_version(), signed_in()
            if inside != was_signed_in:
                say(f"Antigravity CLI {version or '(version unknown)'}: "
                    + ("signed in" if inside else f"not signed in. {SIGN_IN_HINT}"))
                was_signed_in = inside
            update(cli=version, signed_in=inside)
            if not inside:
                update(state="idle", task="", note=SIGN_IN_HINT)
            elif _status["note"] == SIGN_IN_HINT or _status["state"] == "setup":
                update(state="idle", note="")
        if not _status["signed_in"]:
            rest(5)
            continue
        if now - listed > 6 * 3600:
            listed = now
            update(models=read_models())
        if now - looked > 600:
            looked = now
            update(allowance=read_allowance())

        tasks = pending()
        if not tasks:
            if _status["state"] != "idle" or _status["note"]:
                update(state="idle", note="")
            rest(3)
            continue
        folder = tasks[0]
        request = read_request(folder)
        if request is None:
            finish(folder, False, "agent_error", "request.json cannot be read")
            continue
        if (folder / "cancel").exists():
            finish(folder, False, "cancelled")
            continue
        created = request.get("created")
        if isinstance(created, (int, float)) and now - created > MAX_AGE:
            finish(folder, False, "expired")
            continue
        reserve = request.get("reserve_pct")
        if not isinstance(reserve, int) or isinstance(reserve, bool) or not 0 <= reserve <= 95:
            reserve = RESERVE
        model = request.get("model") if isinstance(request.get("model"), str) else ""
        if now - looked > 60:
            looked = now
            update(allowance=read_allowance())
        short = short_of_allowance(_status["allowance"], model, reserve)
        if short:
            if _status["note"] != short:
                say(f"Holding {len(tasks)} task(s): {short}")
            update(state="waiting", task="", note=short)
            rest(60)
            continue
        run_task(folder, request)
        # Look again at once: a failed run may mean the sign-in or the allowance went.
        checked = 0.0
        looked = time.time()
        update(allowance=read_allowance())
        # A rest between tasks: this is a person's plan, not a batch service.
        rest(PAUSE)
    update(state="stopped", task="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
