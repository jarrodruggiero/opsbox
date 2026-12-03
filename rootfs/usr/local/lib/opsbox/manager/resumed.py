"""Hold past conversations open in the Claude app, and open them again after a restart.

Each one is its own `claude --resume <id> --remote-control=<title>`, kept
running by the same supervisor as Remote Control, with a console of its own for
anything it asks when it starts. The title is the one the page shows: without
a name, the app titles the session after the last message in its history and
then after each new prompt, so a conversation opened again read as a new one
there. Which ones are open lives in a file in the volume, so
whatever was open when the box stopped opens again when it starts. One ends
when the page closes it, or when its process exits cleanly, which is what /exit
in the app does.

The page asks for a conversation by id; only an id the index lists, a
transcript on this box, is ever passed to claude, and always as one argument
of its own, never through a shell.
"""
from __future__ import annotations

import json
import os
import stat
import threading
import unicodedata
from pathlib import Path

from .conversations import CONVERSATION_ID, Conversation, Index
from .sessions import _write_private
from .supervisor import Console, RemoteControl


# What Claude Code says a session is doing, from the file it keeps for each
# process, ~/.claude/sessions/<pid>.json: working on a turn, ready for the
# next prompt, waiting for an answer (a permission prompt, say), or running a
# command typed after "!". `claude agents` reads the same files.
ACTIVITIES = {"busy": "working", "idle": "ready", "waiting": "waiting", "shell": "shell"}

# A session's file is a few hundred bytes; anything far bigger isn't one.
MAX_SESSION_FILE = 65536


def activity(sessions: Path, pid: int | None) -> str | None:
    """What the claude process *pid* is doing, by its session file; None if that can't be told."""
    if pid is None:
        return None
    try:
        # Never through a link, and never waiting: a pipe or a device at that
        # name would otherwise hang every page load and status poll.
        fd = os.open(sessions / f"{pid}.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            raw = file.read(MAX_SESSION_FILE + 1)
        if len(raw) > MAX_SESSION_FILE:
            return None
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    status = data.get("status") if isinstance(data, dict) else None
    return ACTIVITIES.get(status) if isinstance(status, str) else None


def _remote_control(title: str) -> str:
    """The flag that names the session in the app after *title*, or leaves it to the app if there's none.

    With "=", one argument: a title that begins with "-" can't be read as an
    option. No control or formatting characters, as Claude Code cleans names
    itself: a NUL would stop claude starting at all, an escape would reach the
    console, and a direction override would garble it. Anything else stays,
    even a character this Python doesn't know yet, such as a new emoji.
    """
    name = "".join(character for character in title
                   if unicodedata.category(character) not in ("Cc", "Cf", "Cs")).strip()
    return f"--remote-control={name}" if name else "--remote-control"


class Resumed:
    """The conversations the manager holds open, by id."""

    def __init__(
        self,
        *,
        state: Path,
        home: Path,
        workdir: str,
        index: Index,
        env_file: Path,
        owner_file: Path | None = None,
        claude: str | None = None,
        base_env: dict[str, str] | None = None,
    ) -> None:
        self.path = state / "conversations.json"
        self.home = home
        self.workdir = workdir
        self.index = index
        self.env_file = env_file
        self.owner_file = owner_file
        self.claude = claude
        # The configuration's environment defaults, as Remote Control gets them.
        self.base_env = base_env or {}
        self._held: dict[str, RemoteControl] = {}
        self._lock = threading.Lock()

    def start(self) -> None:
        """Open everything that was open when the manager last stopped."""
        # Its transcript gone, claude would only fail, again and again, so a
        # missing one is dropped from the list.
        found = [c for c in map(self.index.get, self._saved()) if c is not None]
        with self._lock:
            # It runs again at each sign-in: one still held keeps its process.
            runners = [self._hold(c) for c in found if not (c.id in self._held and self._held[c.id].active)]
            self._save()
        for runner in runners:
            runner.start()

    def open(self, conversation: Conversation) -> RemoteControl:
        """Hold *conversation* open in the app; the one already holding it, if any."""
        with self._lock:
            held = self._held.get(conversation.id)
            # One that has just ended (its on_end not run yet) is replaced, not handed back.
            if held is not None and held.active:
                return held
            runner = self._hold(conversation)
            try:
                self._save()
            except OSError:
                del self._held[conversation.id]
                raise
        runner.start()
        return runner

    def _hold(self, conversation: Conversation) -> RemoteControl:
        """A supervisor for *conversation*, not yet started. Called with the lock held."""
        runner = RemoteControl(
            Console(),
            workdir=self._folder(conversation),
            args=[],
            env_file=self.env_file,
            claude=self.claude,
            owner_file=self.owner_file,
            base_env=self.base_env,
            command=["--resume", conversation.id, _remote_control(conversation.title)],
            name="the conversation",
            questions=False,
        )
        # Bound to this runner, so a late on_end can't drop a newer one.
        runner.on_end = lambda: self._ended(conversation.id, runner)
        self._held[conversation.id] = runner
        return runner

    def close(self, conversation_id: str) -> bool:
        """Stop holding a conversation open; False if it wasn't."""
        with self._lock:
            runner = self._held.pop(conversation_id, None)
            if runner is None:
                return False
            self._save()
        runner.stop()
        runner.console.close()
        return True

    def suspend(self) -> None:
        """Stop every one and let go of them, keeping the list: the box is signing out,
        and start() opens them again at the next sign-in."""
        with self._lock:
            runners = list(self._held.values())
            self._held.clear()
        self._stop(runners)
        for runner in runners:
            runner.console.close()

    def stop_all(self) -> None:
        """End every process at shutdown, and keep the list: they open again at the next start."""
        with self._lock:
            runners = list(self._held.values())
        self._stop(runners)

    @staticmethod
    def _stop(runners: list[RemoteControl]) -> None:
        """Stop them all at once: each may take seconds to exit, and Docker kills
        the lot ten seconds after asking."""
        stopping = [threading.Thread(target=runner.stop) for runner in runners]
        for thread in stopping:
            thread.start()
        for thread in stopping:
            thread.join()

    def runner(self, conversation_id: str) -> RemoteControl | None:
        """The supervisor holding this conversation, or None."""
        with self._lock:
            return self._held.get(conversation_id)

    def status(self) -> dict[str, dict]:
        """Each held conversation's supervisor status, by id, with what its session is doing."""
        with self._lock:
            held = dict(self._held)
        sessions = self.home / ".claude" / "sessions"
        result = {}
        for conversation_id, runner in held.items():
            status = runner.status()
            # Only while it runs: a file left by a process that has gone names its pid, not this one.
            pid = status["pid"] if status["state"] == "running" else None
            result[conversation_id] = {**status, "activity": activity(sessions, pid)}
        return result

    def _folder(self, conversation: Conversation) -> str:
        """Where to resume it: the folder it began in, if that's still a folder under the box's home."""
        started = conversation.started_in
        if not started or not Path(started).is_absolute():
            return self.workdir
        try:
            folder = Path(started).resolve()
            home = self.home.resolve()
            # Only somewhere under the box's own home, never home itself, where
            # Claude Code never keeps a trust answer: a transcript is data a
            # session wrote, and it decides where claude runs. Resolved, so a
            # link swapped in later can't move it.
            if folder.is_dir() and folder != home and folder.is_relative_to(home):
                return str(folder)
        except (OSError, ValueError):
            # ValueError: a name that can't be a path, a NUL or a lone surrogate.
            pass
        return self.workdir

    def _ended(self, conversation_id: str, runner: RemoteControl) -> None:
        """Its process exited cleanly: the person ended it in the app."""
        with self._lock:
            if self._held.get(conversation_id) is runner:
                del self._held[conversation_id]
                self._save()
        # A console open on the page hears that it's over.
        runner.console.close()

    def _saved(self) -> list[str]:
        """The ids in the file: well-formed ones only, in order, once each."""
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError, RecursionError):
            return []
        ids = data.get("open") if isinstance(data, dict) else None
        if not isinstance(ids, list):
            return []
        return list(dict.fromkeys(i for i in ids if isinstance(i, str) and CONVERSATION_ID.fullmatch(i)))

    def _save(self) -> None:
        """Write the held ids. Called with the lock held."""
        _write_private(self.path, json.dumps({"open": sorted(self._held)}))
