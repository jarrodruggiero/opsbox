"""Hold past conversations open in the Claude app, and open them again after a restart.

Each one is its own `claude --resume <id> --remote-control`, kept running by
the same supervisor as Remote Control, with a console of its own for anything
it asks when it starts. Which ones are open lives in a file in the volume, so
whatever was open when the box stopped opens again when it starts. One ends
when the page closes it, or when its process exits cleanly, which is what /exit
in the app does.

The page asks for a conversation by id; only an id the index lists, a
transcript on this box, is ever passed to claude, and always as one argument
of its own, never through a shell.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from .conversations import CONVERSATION_ID, Conversation, Index
from .sessions import _write_private
from .supervisor import Console, RemoteControl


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
    ) -> None:
        self.path = state / "conversations.json"
        self.home = home
        self.workdir = workdir
        self.index = index
        self.env_file = env_file
        self.owner_file = owner_file
        self.claude = claude
        self._held: dict[str, RemoteControl] = {}
        self._lock = threading.Lock()

    def start(self) -> None:
        """Open everything that was open when the manager last stopped."""
        # Its transcript gone, claude would only fail, again and again, so a
        # missing one is dropped from the list.
        found = [c for c in map(self.index.get, self._saved()) if c is not None]
        with self._lock:
            runners = [self._hold(conversation) for conversation in found]
            self._save()
        for runner in runners:
            runner.start()

    def open(self, conversation: Conversation) -> RemoteControl:
        """Hold *conversation* open in the app; the one already holding it, if any."""
        with self._lock:
            held = self._held.get(conversation.id)
            if held is not None:
                return held
            runner = self._hold(conversation)
            self._save()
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
            command=["--resume", conversation.id, "--remote-control"],
            name="the conversation",
            on_end=lambda: self._ended(conversation.id),
        )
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

    def stop_all(self) -> None:
        """End every process at shutdown, and keep the list: they open again at the next start."""
        with self._lock:
            runners = list(self._held.values())
        for runner in runners:
            runner.stop()

    def runner(self, conversation_id: str) -> RemoteControl | None:
        """The supervisor holding this conversation, or None."""
        with self._lock:
            return self._held.get(conversation_id)

    def status(self) -> dict[str, dict]:
        """Each held conversation's supervisor status, by id."""
        with self._lock:
            held = dict(self._held)
        return {conversation_id: runner.status() for conversation_id, runner in held.items()}

    def _folder(self, conversation: Conversation) -> str:
        """Where to resume it: the folder it began in, if that's still a folder in the box's home."""
        started = conversation.started_in
        if started:
            folder = Path(started)
            # Only somewhere the box's own files are: a transcript is data a
            # session wrote, and it decides where claude runs.
            if folder.is_absolute() and folder.is_dir() and folder.resolve().is_relative_to(self.home.resolve()):
                return str(folder)
        return self.workdir

    def _ended(self, conversation_id: str) -> None:
        """Its process exited cleanly: the person ended it in the app."""
        with self._lock:
            runner = self._held.pop(conversation_id, None)
            if runner is not None:
                self._save()

    def _saved(self) -> list[str]:
        """The ids in the file: well-formed ones only, in order, once each."""
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return []
        ids = data.get("open") if isinstance(data, dict) else None
        if not isinstance(ids, list):
            return []
        return list(dict.fromkeys(i for i in ids if isinstance(i, str) and CONVERSATION_ID.fullmatch(i)))

    def _save(self) -> None:
        """Write the held ids. Called with the lock held."""
        _write_private(self.path, json.dumps({"open": sorted(self._held)}))
