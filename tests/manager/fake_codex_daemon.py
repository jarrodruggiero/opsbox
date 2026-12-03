"""A stand-in for Codex's app-server daemon: its control socket, speaking WebSocket and JSON-RPC.

Real Codex was checked to behave this way (0.172.0): a unix socket under
$CODEX_HOME/app-server-control, symlinked from a short path in /tmp, that
upgrades to WebSocket and answers initialize, thread/list and thread/archive.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import tempfile
import threading
from pathlib import Path

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class FakeDaemon:
    """Serves one client at a time until stopped. Set the attributes to misbehave."""

    def __init__(self, codex_home: Path, threads: list | None = None) -> None:
        # A unix socket's path must be short (104 bytes on macOS), as Codex's are.
        self.directory = Path(tempfile.mkdtemp(prefix="cxd", dir="/tmp"))
        self.path = self.directory / "s"
        self.link = codex_home / "app-server-control/app-server-control.sock"
        self.link.parent.mkdir(parents=True, exist_ok=True)
        self.link.symlink_to(self.path)
        self.threads = threads if threads is not None else []
        self.requests: list[dict] = []
        self.connections = 0
        self.unmasked = 0
        self.pongs = 0
        # Ways to misbehave.
        self.accept_key = None       # a wrong Sec-WebSocket-Accept
        self.status_line = "HTTP/1.1 101 Switching Protocols"
        self.chatter = False         # a ping, a notification and a fragmented reply
        self.silent = False          # never answers
        self.error_for = set()       # methods answered with a JSON-RPC error
        self.huge = 0                # bytes of padding in thread/list's reply
        self.big_ping = False        # a ping longer than a control frame may be
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(self.path))
        self.server.listen(4)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.close()
        for path in (self.path, self.link):
            try:
                path.unlink()
            except OSError:
                pass
        try:
            self.directory.rmdir()
        except OSError:
            pass

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            self.connections += 1
            with client:
                try:
                    self._client(client)
                except (OSError, ValueError, ConnectionError):
                    pass

    def _client(self, client: socket.socket) -> None:
        reader = client.makefile("rb")
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            line = reader.readline()
            if not line:
                return
            head += line
        key = next(line.split(":", 1)[1].strip() for line in head.decode().split("\r\n")
                   if line.lower().startswith("sec-websocket-key:"))
        accept = self.accept_key or base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        client.sendall((f"{self.status_line}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        while True:
            frame = self._read(reader)
            if frame is None:
                return
            opcode, payload = frame
            if opcode == 0x8:
                return
            if opcode == 0xA:
                self.pongs += 1
                continue
            message = json.loads(payload)
            self.requests.append(message)
            if "id" not in message or self.silent:
                continue
            self._answer(client, message)

    def _read(self, reader) -> tuple[int, bytes] | None:
        head = reader.read(2)
        if len(head) < 2:
            return None
        opcode, length = head[0] & 0x0F, head[1] & 0x7F
        if not head[1] & 0x80:
            self.unmasked += 1
        if length == 126:
            length = struct.unpack(">H", reader.read(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", reader.read(8))[0]
        mask = reader.read(4) if head[1] & 0x80 else b"\0\0\0\0"
        payload = reader.read(length)
        return opcode, bytes(byte ^ mask[n % 4] for n, byte in enumerate(payload))

    @staticmethod
    def _frame(opcode: int, payload: bytes, final: bool = True) -> bytes:
        """A server's frame: never masked."""
        size = len(payload)
        if size < 126:
            length = bytes([size])
        elif size < 65536:
            length = bytes([126]) + struct.pack(">H", size)
        else:
            length = bytes([127]) + struct.pack(">Q", size)
        return bytes([(0x80 if final else 0) | opcode]) + length + payload

    def _answer(self, client: socket.socket, message: dict) -> None:
        method = message.get("method")
        if method in self.error_for:
            reply = {"id": message["id"], "error": {"code": -32600, "message": "refused"}}
        elif method == "initialize":
            reply = {"id": message["id"], "result": {"userAgent": "fake"}}
        elif method == "thread/list":
            reply = {"id": message["id"], "result": {"data": self.threads, "nextCursor": None, "pad": "x" * self.huge}}
        elif method == "thread/archive":
            self.threads = [t for t in self.threads if t.get("id") != message["params"]["threadId"]]
            reply = {"id": message["id"], "result": {}}
        else:
            reply = {"id": message["id"], "error": {"code": -32601, "message": "unknown"}}
        data = json.dumps(reply).encode()
        if self.big_ping:
            client.sendall(self._frame(0x9, b"p" * 126))
        if self.chatter:
            client.sendall(self._frame(0x9, b"are you there"))
            client.sendall(self._frame(0x1, json.dumps({"method": "thread/status/changed", "params": {}}).encode()))
            # A request from the daemon with the same id as ours: not our answer.
            client.sendall(self._frame(0x1, json.dumps({"id": message["id"], "method": "item/tool/requestUserInput"}).encode()))
            half = len(data) // 2
            client.sendall(self._frame(0x1, data[:half], final=False) + self._frame(0x0, data[half:]))
        else:
            client.sendall(self._frame(0x1, data))


def thread(thread_id: str, *, name=None, preview="", cwd="/home/opsbox/workspace", updated=1_800_000_000,
           state="notLoaded", **extra) -> dict:
    """A thread as thread/list returns one, with the fields the page reads."""
    return {"id": thread_id, "name": name, "preview": preview, "cwd": cwd, "updatedAt": updated,
            "status": {"type": state}, "parentThreadId": None, "ephemeral": False, **extra}
