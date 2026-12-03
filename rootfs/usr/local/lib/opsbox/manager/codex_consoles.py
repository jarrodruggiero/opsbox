"""Codex's own terminal for one of its conversations, in a tab of the page's console.

Codex's conversations live in Remote Control's daemon, which the ChatGPT app
talks to as well. A console here is Codex's terminal UI attached to that daemon,
so it shows the conversation the app does, and a prompt typed in either goes to
the same conversation. Closing the console ends only the terminal UI: the
daemon keeps the conversation.

Each browser gets its own, sized to its own screen, as with the shell. One
nobody has viewed for an hour is closed: opening it again loses nothing but a
prompt typed and not sent. Signing a browser out closes its consoles.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from . import codex
from .codex_threads import Thread
from .keys import Refused, read_env_file
from .shell import Shell


def command(binary: str, thread_id: str) -> list[str]:
    """Codex's terminal UI for one conversation, attached to the Remote Control daemon."""
    # `unix://` alone is the daemon's socket under CODEX_HOME. With it Codex
    # stops if the socket isn't there. If it is but the daemon doesn't answer,
    # Codex asks, and offers to run without it, which the page's opening check
    # makes unlikely: see web.py.
    # Inline rather than full screen, so what it printed stays in the terminal's
    # scrollback, to scroll back through and to copy, as Claude Code's does.
    return [binary, "resume", "--remote", "unix://", "--no-alt-screen", thread_id]


class CodexConsoles:
    """The open Codex consoles, one per browser and conversation."""

    def __init__(
        self,
        *,
        home: Path,
        workdir: str,
        env_file: Path,
        binary: str = codex.CODEX,
        base_env: dict[str, str] | None = None,
        limit: int = 8,
        idle_seconds: float = 3600,
    ) -> None:
        self.home = home
        self.workdir = workdir
        self.env_file = env_file
        self.binary = binary
        self.base_env = base_env or {}
        self.limit = limit
        self.idle_seconds = idle_seconds
        self._consoles: dict[tuple[str, str], Shell] = {}
        self._lock = threading.Lock()
        threading.Thread(target=self._reap_loop, daemon=True).start()

    def open(self, owner: str, thread: Thread, cols: int, rows: int) -> Shell:
        """This browser's console for this conversation: the one it has, or a new one."""
        key = (owner, thread.id)
        settings = {**self.base_env, **os.environ, **read_env_file(self.env_file)}
        env = {**codex.env(self.home, settings), "TERM": "xterm-256color", "COLORTERM": "truecolor"}
        # In the conversation's own folder: anywhere else, Codex first asks which
        # of the two to use. Looked at before the lock: a folder on a mount that
        # has stopped answering would otherwise hold up every console.
        cwd = thread.cwd if thread.cwd and os.path.isdir(thread.cwd) else self.workdir
        with self._lock:
            current = self._consoles.get(key)
            if current is not None and current.running():
                return current
            self._drop_ended()
            if len(self._consoles) >= self.limit:
                raise Refused("Too many Codex consoles are open on the box. Close a tab first.")
            console = Shell(command(self.binary, thread.id), env=env, cwd=cwd, cols=cols, rows=rows)
            try:
                # A session may have deleted the workspace since the box started.
                os.makedirs(self.workdir, exist_ok=True)
                console.start()
            except (OSError, ValueError) as failed:
                # ValueError: a NUL in the environment.
                raise Refused(f"Codex couldn't start: {getattr(failed, 'strerror', None) or failed}.") from None
            self._consoles[key] = console
        return console

    def get(self, owner: str, thread_id: str) -> Shell | None:
        """This browser's console for this conversation, if it has one (ended or not: its last output still shows)."""
        with self._lock:
            return self._consoles.get((owner, thread_id))

    def close(self, owner: str, thread_id: str) -> None:
        """Close this browser's console for this conversation, if it has one."""
        with self._lock:
            console = self._consoles.pop((owner, thread_id), None)
        if console is not None:
            console.close()

    def close_owner(self, owner: str) -> None:
        """Close every console this browser has: it has been signed out."""
        self._close(lambda key: key[0] == owner)

    def close_thread(self, thread_id: str) -> None:
        """Close every browser's console for this conversation: it has been archived."""
        self._close(lambda key: key[1] == thread_id)

    def close_all(self) -> None:
        """Close every console: every browser has been signed out, or Codex has."""
        self._close(lambda key: True)

    def _close(self, chosen) -> None:
        with self._lock:
            keys = [key for key in self._consoles if chosen(key)]
            consoles = [self._consoles.pop(key) for key in keys]
        for console in consoles:
            console.close()

    def _drop_ended(self) -> None:
        """Forget consoles that have exited. The caller holds the lock."""
        for key in [k for k, c in self._consoles.items() if not c.running()]:
            del self._consoles[key]

    def reap(self) -> None:
        """Close consoles nobody has viewed for the idle limit, and forget ended ones."""
        with self._lock:
            idle = [key for key, console in self._consoles.items() if console.idle_for() > self.idle_seconds]
            consoles = [self._consoles.pop(key) for key in idle]
            self._drop_ended()
        for console in consoles:
            console.close()

    def _reap_loop(self) -> None:
        while True:
            time.sleep(60)
            self.reap()
