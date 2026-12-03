"""Sign in through Codex's stdio app server and manage its Remote Control daemon."""
from __future__ import annotations

import base64
import json
import os
import queue
import sys
import subprocess
import tempfile
import threading
import traceback
from pathlib import Path
from time import monotonic

from .keys import Refused, read_env_file
from .sessions import _write_private

CODEX = "/opt/codex/bin/codex"
DEVICE_URL = "https://auth.openai.com/codex/device"
AUTH_CLAIMS = "https://api.openai.com/auth"
DEVICE_CODE_LIFETIME = 15 * 60
CACHE_WRITE_GRACE = 60


def env(home: Path, extra: dict | None = None) -> dict:
    """Use the specified Codex home and its ChatGPT credentials."""
    inherited = {**os.environ, **(extra or {})}
    protected = ("CODEX_", "OPENAI_", "CHATGPT_")
    return {**{k: v for k, v in inherited.items() if not k.startswith(protected)}, "CODEX_HOME": str(home)}


def identity(path: Path) -> tuple[str, str] | None:
    """Read the user and workspace IDs from a cache written by native Codex login."""
    try:
        auth = json.loads(path.read_text())
        if auth["auth_mode"] != "chatgpt":
            return None
        tokens = auth["tokens"]
        _, payload, _ = tokens["id_token"].split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))[AUTH_CLAIMS]
        user = claims.get("chatgpt_user_id") or claims.get("user_id")
        workspace = claims.get("chatgpt_account_id")
        if tokens.get("account_id") != workspace:
            return None
        if all(isinstance(value, str) and value and value == value.strip() for value in (user, workspace)):
            return user, workspace
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


class LoginFlow:
    """One device authorization using an isolated, private CODEX_HOME."""

    def __init__(self, home: Path, binary: str = CODEX) -> None:
        self.home = home
        self.auth_path = home / "auth.json"
        self.binary = binary
        self.process = None
        self.replies: queue.Queue[dict | None] = queue.Queue()
        self.completions: queue.Queue[tuple[float, dict] | None] = queue.Queue()
        self.login_id = None
        self.expires = monotonic() + DEVICE_CODE_LIFETIME
        self.approved_at: float | None = None
        self.output_closed = False

    def _read(self, stdout) -> None:
        try:
            for line in stdout:
                message = json.loads(line)
                if not isinstance(message, dict):
                    continue
                if message.get("method") == "account/login/completed" and isinstance(params := message.get("params"), dict):
                    # The grace period starts at approval, even if Finish is clicked much later.
                    self.completions.put((monotonic(), params))
                # A request from Codex has an id too, but it's not the reply to ours.
                elif "id" in message and "method" not in message:
                    self.replies.put(message)
        except (OSError, ValueError):
            pass
        finally:
            self.replies.put(None)
            self.completions.put(None)

    def _send(self, method: str, params: dict | None = None, request_id: int | None = None) -> None:
        message = {"method": method}
        if params is not None:
            message["params"] = params
        if request_id is not None:
            message["id"] = request_id
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def _reply(self, request_id: int) -> dict:
        deadline = monotonic() + 12
        while monotonic() < deadline:
            message = self.replies.get(timeout=max(0, deadline - monotonic()))
            if message is None:
                break
            if message.get("id") == request_id:
                if isinstance(result := message.get("result"), dict):
                    return result
                break
        raise ValueError("Codex couldn't start device sign-in. Check that device code login is enabled in ChatGPT.")

    def start(self) -> tuple[str, str]:
        try:
            # A fresh home and cwd prevent browser verification from touching the
            # box's project config, tokens, daemon or MCP servers.
            self.process = subprocess.Popen(
                [self.binary, "app-server", "--listen", "stdio://",
                 "-c", 'cli_auth_credentials_store="file"', "-c", 'forced_login_method="chatgpt"'],
                env=env(self.home), cwd=self.home, text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            threading.Thread(target=self._read, args=(self.process.stdout,), daemon=True).start()
            self._send("initialize", {"clientInfo": {"name": "opsbox", "version": "1"}}, 1)
            self._reply(1)
            self._send("initialized")
            self._send("account/login/start", {"type": "chatgptDeviceCode"}, 2)
            reply = self._reply(2)
        except (OSError, queue.Empty):
            raise ValueError("Codex couldn't start device sign-in. Check that device code login is enabled in ChatGPT.") from None
        url, code, login_id = (reply.get(key) for key in ("verificationUrl", "userCode", "loginId"))
        if url != DEVICE_URL or not all(isinstance(value, str) and 0 < len(value) <= 128 for value in (code, login_id)):
            raise ValueError("Codex gave an unexpected device sign-in response. Start again.")
        self.login_id = login_id
        return url, code

    def account(self) -> tuple[str, str] | None:
        """Return a verified identity, or None while confirmation or its cache is pending."""
        while True:
            try:
                completion = self.completions.get_nowait()
            except queue.Empty:
                break
            if completion is None:
                self.output_closed = True
                break
            received_at, params = completion
            if params.get("loginId") == self.login_id and self.approved_at is None and received_at < self.expires:
                if params.get("success") is not True:
                    raise ValueError("OpenAI couldn't approve this device code. Start sign-in again.")
                self.approved_at = received_at
        if self.approved_at is not None:
            if account := identity(self.auth_path):
                return account
            if monotonic() >= self.approved_at + CACHE_WRITE_GRACE:
                raise ValueError("OpenAI approved your sign-in, but Codex couldn't save it. Start sign-in again.")
        elif monotonic() >= self.expires:
            raise ValueError("The Codex device code expired. Start sign-in again.")
        if self.output_closed:
            raise ValueError("Codex device sign-in ended before the account was ready. Start sign-in again.")
        return None

    def close(self) -> None:
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
            self.process = None


class RemoteControl:
    """Keep the Codex daemon connected and report its lifecycle in its console."""

    def __init__(self, console, *, home: Path, workdir: str, env_file: Path, owner, binary: str = CODEX,
                 base_env: dict[str, str] | None = None) -> None:
        self.console = console
        self.home = home
        self.workdir = workdir
        self.env_file = env_file
        self.owner = owner
        self.binary = binary
        self.base_env = base_env or {}
        self._lock = threading.Lock()
        self._command_lock = threading.Lock()
        self._wake = threading.Event()
        self._stopped = threading.Event()
        self._stopped.set()
        self._active_command = None
        self._thread = None
        self._wanted = False
        self._reset = False
        self._daemon_started = False
        self._state = "stopped"
        self._detail = ""

    def _note(self, state: str, detail: str = "") -> None:
        with self._lock:
            if (state, detail) != (self._state, self._detail):
                self._state, self._detail = state, detail
                if detail:
                    self.console.note(detail)

    def status(self) -> dict:
        with self._lock:
            return {"state": self._state, "detail": self._detail}

    def _package(self) -> None:
        """Use the image's pinned package for the daemon as well as the CLI."""
        if self.binary != CODEX:
            return
        package = Path(CODEX).parents[1]
        directory = self.home
        for component in ("", "packages", "app-server-daemon"):
            if component:
                directory /= component
            if directory.is_symlink():
                raise ValueError("Codex package directories must not be symlinks.")
            directory.mkdir(mode=0o700, exist_ok=True)
        current = directory / "current"
        if current.is_symlink() and current.readlink() == package:
            return
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            stage = Path(staging)
            link = stage / "current"
            link.symlink_to(package, target_is_directory=True)
            old = stage / "previous"
            if not current.is_symlink() and current.is_dir():
                current.rename(old)
            try:
                link.replace(current)
            except OSError:
                if old.exists() and not current.exists():
                    old.rename(current)
                raise

    def start(self) -> None:
        """Wake the supervisor, starting a fresh worker if necessary."""
        with self._lock:
            self._wanted = True
            self._stopped.clear()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, daemon=True)
                self._thread.start()
            self._wake.set()

    def stop(self) -> None:
        """Cancel a pending connection and wait briefly for the daemon to stop."""
        with self._lock:
            self._wanted = False
            if self._active_command is not None:
                self._active_command.kill()
            self._wake.set()
        self._stopped.wait(timeout=8)

    def restart(self) -> bool:
        with self._lock:
            if not self._wanted or self._state == "signed-out":
                return False
            self._reset = True
            self._wake.set()
            return True

    def sign_out(self) -> None:
        """Stop the daemon before removing its credentials, including any refresh in flight."""
        self.stop()
        try:
            with self._command_lock:
                if self._daemon_started:
                    self._stop_daemon()
                    self._daemon_started = False
                (self.home / "auth.json").unlink(missing_ok=True)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Refused("Couldn't stop Codex and clear its sign-in. Try again.") from None

    def _run(self, *args: str, timeout: int = 15, interruptible: bool = False, json_output: bool = True) -> dict:
        """Run a bounded Codex command and validate its JSON response."""
        settings = {**self.base_env, **os.environ, **read_env_file(self.env_file)}
        report_stderr = args[:2] != ("remote-control", "pair")
        with subprocess.Popen(
            [self.binary, *args], cwd=self.workdir, env=env(self.home, settings),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            if interruptible:
                with self._lock:
                    self._active_command = process
                    if not self._wanted:
                        process.kill()
            try:
                try:
                    stdout, stderr = process.communicate(timeout=timeout)
                except subprocess.TimeoutExpired as failed:
                    process.kill()
                    if report_stderr:
                        self._report_stderr((failed.stderr or b"").decode(errors="replace"))
                    raise
                if process.returncode:
                    if report_stderr:
                        self._report_stderr(stderr)
                    raise subprocess.CalledProcessError(process.returncode, args)
            finally:
                if interruptible:
                    with self._lock:
                        self._active_command = None
        result = json.loads(stdout) if json_output else {}
        if not isinstance(result, dict):
            raise ValueError("Codex returned a non-object response.")
        return result

    def _report_stderr(self, stderr: str) -> None:
        """Keep a short printable tail of daemon failures in the console."""
        tail = "".join(ch for ch in stderr.strip()[-600:] if ch == "\n" or ch.isprintable())
        if tail:
            self.console.note(f"Codex: {tail}")

    def _stop_daemon(self) -> None:
        # Persist the disabled setting so a later interactive Codex invocation
        # cannot re-enable the relay just by auto-starting the daemon.
        try:
            self._run("app-server", "daemon", "disable-remote-control", timeout=3, json_output=False)
        finally:
            self._run("remote-control", "stop", "--json", timeout=3)

    def _loop(self) -> None:
        """Reconcile the desired daemon state, backing off when a command fails."""
        retry = 1
        while True:
            delay = 15
            try:
                with self._command_lock:
                    with self._lock:
                        wanted, reset = self._wanted, self._reset
                        self._reset = False
                        self._wake.clear()
                    owner = self.owner()
                    authorized = wanted and owner is not None and identity(self.home / "auth.json") == owner
                    if self._daemon_started and (reset or not authorized):
                        self._stop_daemon()
                        self._daemon_started = False
                    if authorized:
                        self._package()
                        self._daemon_started = True
                        if self._state == "stopped" or self._state == "signed-out":
                            self._note("starting", "Connecting Codex Remote Control…")
                        result = self._run("remote-control", "start", "--json", interruptible=True)
                        if result.get("status") == "connected":
                            self._note("running", "Codex Remote Control connected.")
                        else:
                            self._note("backing-off", "Waiting for Codex Remote Control to connect…")
                    elif wanted:
                        self._note("signed-out", "Sign in to ChatGPT to start Codex Remote Control.")
                    else:
                        self._note("stopped", "Codex Remote Control stopped.")
                        with self._lock:
                            if not self._wanted:
                                self._stopped.set()
                retry = 1
            except Exception:
                traceback.print_exc(file=sys.stderr)
                self._note("backing-off", "Couldn't reach the Codex Remote Control daemon. Retrying…")
                delay, retry = retry, min(retry * 2, 60)
            self._wake.wait(timeout=delay)

    def pair(self) -> str:
        """Return a short-lived code only to the authenticated requesting browser."""
        if self.status()["state"] != "running":
            raise Refused("Start Codex Remote Control before pairing a device.")
        try:
            with self._command_lock:
                result = self._run("remote-control", "pair", "--json", timeout=8, interruptible=True)
            if isinstance(code := result.get("manualPairingCode"), str) and 0 < len(code) <= 128:
                return code
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        raise Refused("Codex couldn't create a pairing code. Try again.")


def install_login(source: Path, home: Path) -> None:
    """Promote the verified cache to the box's Codex home."""
    _write_private(home / "auth.json", source.read_bytes())
