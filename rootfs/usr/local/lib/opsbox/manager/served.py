"""Remember which conversations Remote Control is serving, to reopen them after a long outage.

Remote Control brings its sessions back by itself when it starts again within
four hours. Its pointer file, bridge-pointer.json in the working directory's
project folder, names the environment to reuse, and the running server
rewrites it every hour. Once the pointer is older than four hours, Remote
Control clears it and starts afresh, and the sessions it was serving drop out
of the Claude app.

So every few minutes the manager notes which conversations Remote Control's
session processes hold. Each one is a child of `claude remote-control`, and
`claude agents --json` names its conversation, which is its transcript's id.
When the manager starts and finds the pointer gone or stale, it opens those
conversations itself (see resumed.py), and they stay open from then on.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import claude as claude_cli
from .conversations import CONVERSATION_ID
from .sessions import _write_private

# Remote Control's own limit (BRIDGE_POINTER_TTL_MS, 14,400,000 in Claude Code
# 2.1.311): a pointer older than this is cleared, and its sessions go with it.
WINDOW = 4 * 3600

# How often to note what's served. A conversation opened in the last few
# minutes before an outage may be missed; it's still listed on the page.
EVERY = 300

# Just after a start, Remote Control may not have brought every session back
# yet, and an empty list then would forget them all.
SETTLE = 900


def project_folder(projects: Path, workdir: str) -> Path:
    """The folder Claude Code keeps *workdir*'s transcripts in: every character
    but letters and digits becomes a hyphen, as it names them."""
    return projects / re.sub(r"[^A-Za-z0-9]", "-", workdir)


def reconnects(projects: Path, workdir: str, now: float | None = None) -> bool:
    """Whether Remote Control will bring its sessions back: its pointer is there, and younger than WINDOW."""
    pointer = project_folder(projects, workdir) / "bridge-pointer.json"
    try:
        age = (time.time() if now is None else now) - pointer.stat().st_mtime
    except OSError:
        return False
    return age <= WINDOW


def to_reopen(noted: Served, projects: Path, workdir: str, now: float | None = None) -> list[str]:
    """What the manager opens at a start: the last note, when Remote Control won't bring those back itself.

    Called before Remote Control starts, which clears a stale pointer itself.
    """
    return [] if reconnects(projects, workdir, now) else noted.last()


def parent(pid: int) -> int | None:
    """A process's parent, from /proc; None if it's gone or unreadable."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        # The name in brackets may hold spaces and brackets of its own.
        return int(stat.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def _running(claude: str | None) -> list[tuple[int, str]] | None:
    """Every Claude Code session running on the box, as (pid, conversation id); None if that can't be told."""
    try:
        done = subprocess.run(
            [claude or claude_cli.CLAUDE, "agents", "--json"],
            capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
        )
        if done.returncode != 0:
            return None
        listed = json.loads(done.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        return None
    if not isinstance(listed, list):
        return None
    return [
        (entry["pid"], entry["sessionId"])
        for entry in listed
        if isinstance(entry, dict) and isinstance(entry.get("pid"), int)
        and isinstance(entry.get("sessionId"), str) and CONVERSATION_ID.fullmatch(entry["sessionId"])
    ]


def serving(rc_pid: int, *, claude: str | None = None, parent_of: Callable[[int], int | None] = parent) -> list[str] | None:
    """The conversations Remote Control's session processes hold now; None if that can't be told."""
    running = _running(claude)
    if running is None:
        return None
    # Its own children only: the conversations the manager holds open are
    # its children, not Remote Control's, and reopen anyway.
    return sorted({conversation_id for pid, conversation_id in running if parent_of(pid) == rc_pid})


def live(*, claude: str | None = None) -> set[str] | None:
    """Every conversation some process is running now, Remote Control's, a shell's or the manager's; None if unknown.

    Two processes appending to one transcript would interleave it, so a
    conversation running anywhere isn't opened again.
    """
    running = _running(claude)
    return None if running is None else {conversation_id for _pid, conversation_id in running}


class Served:
    """The last note of what Remote Control was serving, and the loop that keeps it current."""

    def __init__(self, path: Path, rc, *, claude: str | None = None, every: float = EVERY, settle: float = SETTLE,
                 parent_of: Callable[[int], int | None] = parent) -> None:
        self.path = path
        self.rc = rc
        self.claude = claude
        self.every = every
        self.settle = settle
        self.parent_of = parent_of
        self._stop = threading.Event()

    def last(self) -> list[str]:
        """The conversations in the last note; none if there isn't a readable one."""
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError, RecursionError):
            return []
        ids = data.get("open") if isinstance(data, dict) else None
        if not isinstance(ids, list):
            return []
        return [i for i in ids if isinstance(i, str) and CONVERSATION_ID.fullmatch(i)]

    def clear(self, now: float | None = None) -> None:
        """Note nothing: once the noted ones are open, resumed.py keeps them, and a
        later start mustn't reopen any the person has closed since."""
        _write_private(self.path, json.dumps({"at": time.time() if now is None else now, "open": []}))

    def record(self, now: float | None = None) -> bool:
        """Note what Remote Control serves now; False, keeping the last note, when it can't be told."""
        status = self.rc.status()
        now = time.time() if now is None else now
        # Not running means nothing can be told, and that's not the same as
        # serving nothing. Waiting at a question, it serves nothing either.
        if status.get("state") != "running" or not status.get("pid"):
            return False
        if now - (status.get("started_at") or now) < self.settle:
            return False
        ids = serving(status["pid"], claude=self.claude, parent_of=self.parent_of)
        if ids is None:
            return False
        # Restarted while claude was asked, its children went with it: that
        # empty answer isn't one.
        after = self.rc.status()
        if (after.get("pid"), after.get("started_at")) != (status["pid"], status.get("started_at")):
            return False
        _write_private(self.path, json.dumps({"at": now, "open": ids}))
        return True

    def start(self) -> None:
        """Note what's served every EVERY seconds, until stop()."""
        def loop() -> None:
            while not self._stop.wait(self.every):
                try:
                    self.record()
                except OSError as failed:
                    # A full or read-only volume: try again next time, rather
                    # than let this thread end and note nothing from then on.
                    print(f"opsbox-manager: couldn't note what Remote Control serves: {failed}", file=sys.stderr, flush=True)
        threading.Thread(target=loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
