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


def serving(rc_pid: int, *, claude: str | None = None, parent_of: Callable[[int], int | None] = parent) -> list[str] | None:
    """The conversations Remote Control's session processes hold now; None if that can't be told."""
    try:
        done = subprocess.run(
            [claude or claude_cli.CLAUDE, "agents", "--json"],
            capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
        )
        if done.returncode != 0:
            return None
        listed = json.loads(done.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(listed, list):
        return None
    found = set()
    for entry in listed:
        if not isinstance(entry, dict):
            continue
        pid, conversation_id = entry.get("pid"), entry.get("sessionId")
        # Its own children only: the conversations the manager holds open are
        # its children, not Remote Control's, and reopen anyway.
        if isinstance(pid, int) and isinstance(conversation_id, str) and CONVERSATION_ID.fullmatch(conversation_id) \
                and parent_of(pid) == rc_pid:
            found.add(conversation_id)
    return sorted(found)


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
        except (OSError, ValueError):
            return []
        ids = data.get("open") if isinstance(data, dict) else None
        if not isinstance(ids, list):
            return []
        return [i for i in ids if isinstance(i, str) and CONVERSATION_ID.fullmatch(i)]

    def record(self, now: float | None = None) -> bool:
        """Note what Remote Control serves now; False, keeping the last note, when it can't be told."""
        status = self.rc.status()
        now = time.time() if now is None else now
        # Not running means nothing can be told, and that's not the same as
        # serving nothing.
        if status.get("state") not in ("running", "asking") or not status.get("pid"):
            return False
        if now - (status.get("started_at") or now) < self.settle:
            return False
        ids = serving(status["pid"], claude=self.claude, parent_of=self.parent_of)
        if ids is None:
            return False
        _write_private(self.path, json.dumps({"at": now, "open": ids}))
        return True

    def start(self) -> None:
        """Note what's served every EVERY seconds, until stop()."""
        def loop() -> None:
            while not self._stop.wait(self.every):
                self.record()
        threading.Thread(target=loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
