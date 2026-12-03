"""List and archive Codex's conversations for the manager page.

Codex serves its conversations ("threads") through its app server's JSON-RPC
protocol. Remote Control runs that app server as a daemon listening on a unix
socket under ~/.codex, which speaks WebSocket, and the manager talks to it
there. The daemon is what the ChatGPT app sees, so a thread it has loaded is
archived by the daemon itself, never behind its back.

While the daemon is down, nothing is listed. Codex's other way in, an app server
of the manager's own, takes seconds to start and fetches plugins from the
network each time.

What the daemon says is checked like a transcript: as untrusted. Only titles,
folders, times and states leave this module, and only an id the daemon listed
is ever sent back to it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .conversations import CONVERSATION_ID, short_title
from .keys import Refused

# Where the daemon's control socket is, under CODEX_HOME. Codex makes it a
# symlink to the real socket in /tmp.
SOCKET = Path("app-server-control/app-server-control.sock")

# The most threads asked for at once: Codex's newest first.
LIST_LIMIT = 100

# How long one exchange with the daemon may take, all of it.
TIMEOUT = 3.0

# How long a listing is reused. The page asks on every load, and a daemon that
# doesn't answer would otherwise slow each one by TIMEOUT.
CACHE_SECONDS = 10.0

# The largest message read from the daemon, and the largest response head.
MAX_MESSAGE = 8 * 1048576
MAX_HEAD = 16 * 1024

# The longest folder kept, and the latest time believed: year 9999, past which
# dates can't be shown. A daemon that says more is wrong, or hostile.
MAX_FOLDER = 4096
LATEST = 253402300799

# Where a thread came from, for every kind but subagents'. Left out, Codex lists
# only "interactive" ones, without `codex exec`'s.
SOURCE_KINDS = ["cli", "vscode", "exec", "appServer"]

# The thread states the page knows. "notLoaded" is a thread at rest on disk.
STATES = ("notLoaded", "idle", "active", "systemError")

# What a loaded thread is doing, in the words the page uses for Claude Code's
# sessions too. An active thread with either flag is waiting for its person.
ACTIVITIES = {"idle": "ready", "active": "working", "systemError": "error"}
WAITING_FLAGS = ("waitingOnApproval", "waitingOnUserInput")

_WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class Unavailable(Exception):
    """The daemon isn't running, or didn't answer as Codex's app server would."""


@dataclass(frozen=True)
class Thread:
    """One Codex conversation, as the page lists it. last_active is 0.0 when Codex gave no usable time.

    activity is None for a thread at rest on disk.
    """

    id: str
    title: str
    cwd: str | None
    last_active: float
    state: str
    activity: str | None = None


class _Connection:
    """One WebSocket connection to the daemon, used for a few requests and closed."""

    def __init__(self, path: Path, deadline: float) -> None:
        self.deadline = deadline
        self.buffer = b""
        self.next_id = 0
        # Resolved first: a unix socket's path has a length limit, and Codex's
        # name is a symlink to the real socket. Connecting to anything else fails.
        target = os.path.realpath(path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self._timeout()
            self.sock.connect(target)
            self._handshake()
        except (OSError, ValueError, Unavailable):
            self.sock.close()
            raise Unavailable from None

    def _timeout(self) -> None:
        """What's left of the exchange's time, for the next socket call."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise Unavailable
        self.sock.settimeout(left)

    def _handshake(self) -> None:
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            "GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        while b"\r\n\r\n" not in self.buffer:
            if len(self.buffer) > MAX_HEAD:
                raise ValueError("response head too long")
            self._receive()
        head, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        if not lines[0].startswith("HTTP/1.1 101 "):
            raise ValueError("not upgraded")
        expected = base64.b64encode(hashlib.sha1((key + _WEBSOCKET_GUID).encode()).digest()).decode()
        accepts = [line.split(":", 1)[1].strip() for line in lines[1:]
                   if line.lower().startswith("sec-websocket-accept:")]
        if accepts != [expected]:
            raise ValueError("wrong accept key")

    def _receive(self) -> None:
        self._timeout()
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ValueError("connection closed")
        self.buffer += chunk

    def _take(self, size: int) -> bytes:
        while len(self.buffer) < size:
            self._receive()
        taken, self.buffer = self.buffer[:size], self.buffer[size:]
        return taken

    def _frame(self, opcode: int, payload: bytes) -> None:
        """Send one frame. A client masks everything it sends (RFC 6455)."""
        mask = os.urandom(4)
        size = len(payload)
        if size < 126:
            length = bytes([0x80 | size])
        elif size < 65536:
            length = bytes([0x80 | 126]) + struct.pack(">H", size)
        else:
            length = bytes([0x80 | 127]) + struct.pack(">Q", size)
        masked = bytes(byte ^ mask[n % 4] for n, byte in enumerate(payload))
        self._timeout()
        self.sock.sendall(bytes([0x80 | opcode]) + length + mask + masked)

    def _message(self) -> object:
        """The next whole text message, parsed; pings are answered on the way."""
        parts: list[bytes] = []
        size = 0
        while True:
            first, second = self._take(2)
            opcode, final = first & 0x0F, first & 0x80
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._take(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._take(8))[0]
            mask = self._take(4) if second & 0x80 else None
            if size + length > MAX_MESSAGE or (opcode >= 0x8 and length > 125):
                # A control frame is 125 bytes at most (RFC 6455).
                raise ValueError("message too long")
            payload = self._take(length)
            if mask:
                payload = bytes(byte ^ mask[n % 4] for n, byte in enumerate(payload))
            if opcode == 0x8:
                raise ValueError("closed by the daemon")
            if opcode == 0x9:
                self._frame(0xA, payload)
                continue
            if opcode in (0x1, 0x2, 0x0):
                parts.append(payload)
                size += length
                if final:
                    return json.loads(b"".join(parts))
            # Anything else (a pong) carries nothing for us.

    def notify(self, method: str) -> None:
        self._frame(0x1, json.dumps({"method": method}).encode())

    def call(self, method: str, params: dict) -> dict:
        """Send one request and return its result; Refused with the daemon's error."""
        self.next_id += 1
        request_id = self.next_id
        self._frame(0x1, json.dumps({"method": method, "id": request_id, "params": params}).encode())
        while True:
            message = self._message()
            # Notifications, and requests from the daemon, are not ours to answer.
            if not isinstance(message, dict) or message.get("id") != request_id or "method" in message:
                continue
            if isinstance(result := message.get("result"), dict):
                return result
            raise Refused("Codex refused that. Reload the page and try again.")

    def close(self) -> None:
        try:
            self._frame(0x8, b"")
        except (OSError, Unavailable):
            pass
        self.sock.close()


def _thread(entry: object) -> Thread | None:
    """One entry of thread/list, checked; None to leave it out."""
    if not isinstance(entry, dict):
        return None
    thread_id = entry.get("id")
    if not isinstance(thread_id, str) or not CONVERSATION_ID.fullmatch(thread_id):
        return None
    # A subagent's thread belongs to its parent, and an ephemeral one is never kept.
    if entry.get("parentThreadId") is not None or entry.get("ephemeral") is True:
        return None
    title = ""
    for source in (entry.get("name"), entry.get("preview")):
        if isinstance(source, str) and (title := short_title(source)):
            break
    cwd = entry.get("cwd")
    if not isinstance(cwd, str) or len(cwd) > MAX_FOLDER:
        cwd = None
    updated = entry.get("updatedAt")
    status = entry.get("status")
    state = status.get("type") if isinstance(status, dict) else None
    state = state if state in STATES else "notLoaded"
    activity = ACTIVITIES.get(state)
    flags = status.get("activeFlags") if isinstance(status, dict) else None
    if state == "active" and isinstance(flags, list) and any(flag in WAITING_FLAGS for flag in flags):
        activity = "waiting"
    return Thread(
        id=thread_id,
        title=title,
        cwd=cwd or None,
        last_active=float(updated) if type(updated) is int and 0 <= updated <= LATEST else 0.0,
        state=state,
        activity=activity,
    )


class Threads:
    """Codex's conversations, through the Remote Control daemon. Safe to call from several threads."""

    def __init__(self, codex_home: Path) -> None:
        self.socket = codex_home / SOCKET
        self._lock = threading.Lock()
        self._cached: tuple[float, list[Thread] | None] | None = None
        self._listed: set[str] = set()

    def _connect(self) -> _Connection:
        connection = _Connection(self.socket, time.monotonic() + TIMEOUT)
        try:
            connection.call("initialize", {"clientInfo": {"name": "opsbox", "version": "1"}})
            connection.notify("initialized")
        except (OSError, ValueError, RecursionError, Refused, Unavailable):
            connection.close()
            raise Unavailable from None
        return connection

    def list(self, *, fresh: bool = False) -> list[Thread] | None:
        """Codex's conversations, most recently active first; None while the daemon isn't there.

        *fresh* asks the daemon now, rather than taking a listing up to CACHE_SECONDS old.
        """
        with self._lock:
            now = time.monotonic()
            if not fresh and self._cached is not None and now - self._cached[0] < CACHE_SECONDS:
                return self._cached[1]
            threads = None
            try:
                connection = self._connect()
                try:
                    result = connection.call("thread/list", {"limit": LIST_LIMIT, "sortKey": "updated_at",
                                                             "sourceKinds": SOURCE_KINDS})
                finally:
                    connection.close()
                data = result.get("data")
                if isinstance(data, list):
                    # No more than asked for, and each id once, whatever the daemon says.
                    threads = list({thread.id: thread for entry in data[:LIST_LIMIT]
                                    if (thread := _thread(entry)) is not None}.values())
                    threads.sort(key=lambda t: (-t.last_active, t.id))
            except (Unavailable, OSError, ValueError, RecursionError, OverflowError, Refused):
                threads = None
            # A failure is reused only when it was slow: a daemon not running yet
            # fails at once, and Start should show its conversations on the next load.
            self._cached = (now, threads) if threads is not None or time.monotonic() - now >= TIMEOUT / 2 else None
            # Only what this listing said can be archived: not an id from a daemon since replaced.
            self._listed = {thread.id for thread in threads} if threads is not None else set()
            return threads

    def find(self, thread_id: str, *, fresh: bool = False) -> Thread | None:
        """The listed thread with this id; None if Codex doesn't list it, or its daemon isn't there."""
        for thread in self.list(fresh=fresh) or []:
            if thread.id == thread_id:
                return thread
        return None

    def archive(self, thread_id: str) -> None:
        """Move one listed thread to Codex's archive; Refused says why not."""
        with self._lock:
            if thread_id not in self._listed:
                raise Refused("That conversation isn't on this box.")
            try:
                connection = self._connect()
                try:
                    connection.call("thread/archive", {"threadId": thread_id})
                finally:
                    connection.close()
            except Refused:
                # The daemon's own answer: Refused is a ValueError, so before the next line.
                raise
            except (Unavailable, OSError, ValueError, RecursionError, OverflowError):
                raise Refused("Couldn't reach Codex. Check that Codex Remote Control is running.") from None
            finally:
                self._cached = None
            self._listed.discard(thread_id)
