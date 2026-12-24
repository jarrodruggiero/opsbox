"""The manager's HTTP server: routes, security headers, browser sign-in, the
actions, a JSON status endpoint, and the live console stream.

The page has no accounts of its own. A browser proves the owner accounts for
each configured provider before it earns a session. For Claude:
  - while the box is signed out, that sign-in IS the box's sign-in;
  - once it's signed in, a new browser signs in with a throwaway
    CLAUDE_CONFIG_DIR. It gets a session only if that account (email and
    orgId) is the box's. The throwaway sign-in is then logged out and deleted.
The box's own sign-in, and its Remote Control session, are never touched by a
browser's check.

The box belongs to the account of its first sign-in, recorded in
~/.config/opsbox/manager/owner (or adopted from a box already signed in). After
that, a sign-in as any other Claude account is refused, even while the box is signed
out, so signing the box out never hands it and its keys to the next visitor.
Changing the account means signing the box out, then deleting that file from a
shell on the box. And a
status that can't be read is never taken for "signed out".

Codex uses native device authorization in a throwaway CODEX_HOME. The box
pins the verified ChatGPT user and workspace; browser verification leaves the
box's live credentials intact. In dual mode the same browser then verifies
Claude before either proof can grant it a session.

A sign-in belongs to the browser that started it. Only that browser sees its
link and can finish or cancel it. Otherwise, during first setup, anyone on the
LAN who loaded the page could open the link, sign in with their own account,
and claim the box. Starting a new sign-in still cancels any other one, so
whoever finishes first setup owns the box: finish it promptly.

Plain HTTP, port 8080, by design. Anyone exposing it beyond the LAN puts HTTPS
in front of it.

Host check: a request whose Host is neither an IP address nor a name in
OPSBOX_MANAGER_HOSTS is refused. That defeats DNS rebinding, where another
site's name is pointed at this address.

CSRF: every state-changing request carries a CSRF token. Before there's a
session, a random pre-session cookie and a matching form field stand in for
it, so another site can't start or finish a sign-in on this box.

Never echo a request's text back unescaped, and never show a hidden setting's
value or a file's contents. Without a session the page learns nothing about the
box beyond whether it's signed in.

A session is the box's own user: it can open a shell and write files. That's what
it's for, and why everything above guards who gets one.
The separate provisioning bearer token grants administrative access to the box
and its credentials. Signing out of the page or the box does not revoke it.
"""
from __future__ import annotations

import base64
import email
import email.policy
import hmac
import http.server
import ipaddress
import json
import queue
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
from pathlib import Path

from . import api, claude, codex, files, keys, served
from .config import MODES, Config
from .render import conversation_status, conversations_version
from .sessions import _write_private, session_id
from .supervisor import STATE_LABELS, detail_line

MAX_BODY = 131072
MAX_INPUT = 4096
# A multipart body's parts (csrf, path, folder, file and room to spare), and the most any
# one's headers need: parsing costs time before the csrf can even be checked.
MAX_PARTS = 8
MAX_PART_HEADERS = 4096
# A thread each, and parked headers can hold megabytes. Per address, so that one
# host can only crowd out itself; and in all, as a floor under everything else.
MAX_CONNECTIONS_PER_CLIENT = 24
MAX_CONNECTIONS = 256
LOG_LINE_LIMIT = 200
SESSION_COOKIE = "opsbox_session"
PRESESSION_COOKIE = "opsbox_presession"
FLASH_COOKIE = "opsbox_flash"
SESSION_MAX_AGE = 2592000

STATIC = {
    "manager.css": "text/css",
    "manager.js": "text/javascript",
    "xterm.js": "text/javascript",
    "xterm.css": "text/css",
    "xterm-addon-fit.js": "text/javascript",
    "icon.svg": "image/svg+xml",
}

MESSAGES = {
    "signed-in": "Signed in.",
    "browser-signed-out": "This browser is signed out.",
    "all-signed-out": "Every browser is signed out.",
    "box-signed-out": "The box is signed out of Claude.",
    "codex-signed-out": "The box is signed out of ChatGPT.",
    "other-signed-out": "That browser is signed out.",
    "saved": "Saved.",
    "uploaded": "Uploaded.",
    "removed": "Removed.",
    "generated": "Generated.",
    "answered": "Answered.",
    "started": "Started.",
    "stopped": "Stopped.",
    "restarted": "Restarted.",
    "opened": "Opened. It's in the Claude app.",
    "closed": "Closed.",
    "archived": "Archived. Codex keeps it in its archive.",
}

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; style-src-elem 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}

# style-src-elem allows the <style> elements xterm.js writes for its theme and
# cell sizes; without them the console has no colours and its columns drift.
# Style attributes and every script stay 'self' only.

# What secrets.token_urlsafe(32) makes. Anything else in the cookie is
# replaced rather than echoed back in Set-Cookie.
PRESESSION_SHAPE = re.compile(r"[A-Za-z0-9_-]{43}")
# Keystrokes and terminal sizes: a line per key in the container's log would
# bury everything else, and keystrokes are never its business.
QUIET_ROUTES = {"/console/input", "/console/resize", "/shell/input", "/shell/resize", "/conversations/input", "/conversations/resize",
                "/codex/conversations/input", "/codex/conversations/resize"}

# How many conversations the page lists before "Show all": the newest are the
# ones worth reopening, and a box collects hundreds.
CONVERSATIONS_SHOWN = 20
WRONG_HOST = b"Use this box's address, or add the name to OPSBOX_MANAGER_HOSTS."


class WrongAccount(ValueError):
    """A browser signed in to a different Claude account from the box's."""


def _same(a: str, b: str) -> bool:
    """Constant-time comparison of two strings of any characters."""
    # As bytes: compare_digest raises on a str with any non-ASCII character.
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def _multipart(content_type: str, body: bytes) -> dict[str, bytes] | None:
    """A multipart/form-data body's fields, byte for byte, or None if it isn't a whole one.

    Split by hand rather than handed to email's parser, which rewrites line
    endings it finds in a part. A file has to arrive exactly as it was, and an
    upload without its closing boundary was cut short: saving it would replace a
    good file with part of one.
    """
    if len(content_type) > MAX_PART_HEADERS:
        return None
    head = email.message_from_string(f"Content-Type: {content_type}\n\n", policy=email.policy.HTTP)
    boundary = head.get_param("boundary") if head.get_content_type() == "multipart/form-data" else None
    if not isinstance(boundary, str) or not boundary:
        return None
    fields: dict[str, bytes] = {}
    for part in body.split(b"--" + boundary.encode("latin-1", "replace"), MAX_PARTS + 1)[1:]:
        if part.startswith(b"--"):
            return fields
        headers, separator, payload = part.partition(b"\r\n\r\n")
        if not separator or len(headers) > MAX_PART_HEADERS:
            return None
        disposition = email.message_from_bytes(headers.lstrip() + b"\r\n\r\n", policy=email.policy.HTTP)
        name = disposition.get_param("name", header="content-disposition")
        if isinstance(name, str):
            fields.setdefault(name, payload.removesuffix(b"\r\n"))
    return None


def _clear(name: str) -> str:
    """A Set-Cookie value that deletes *name*."""
    return f"{name}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"


class Manager:
    """The page's state: the box, Remote Control, browser sessions and any sign-in in progress."""

    def __init__(
        self,
        *,
        home: Path,
        rc,
        console,
        sessions,
        render,
        static_dir: Path,
        claude_path: str | None = None,
        hosts: list[str] | None = None,
        shells=None,
        index=None,
        resumed=None,
        live=None,
        codex_threads=None,
        codex_consoles=None,
        codex_rc=None,
        codex_console=None,
        codex_binary: str = codex.CODEX,
        config: Config | None = None,
    ) -> None:
        self.home = home
        self.rc = rc
        self.console = console
        self.sessions = sessions
        self.render = render
        self.static_dir = static_dir
        self.claude_path = claude_path
        self.shells = shells
        self.index = index
        self.resumed = resumed
        self.live = live or served.Live(claude=claude_path)
        self.codex_threads = codex_threads
        self.codex_consoles = codex_consoles
        # Host names compare case-insensitively, and a list typed as
        # "a.home, b.home" means two names.
        self.hosts = [h.strip().lower() for h in hosts or [] if h.strip()]
        self.login = None
        self.login_kind: str | None = None
        self.login_dir: str | None = None
        self.login_url: str | None = None
        self.login_owner: str | None = None
        self._box_cache: tuple[float, dict] | None = None
        self._box_lock = threading.Lock()
        self._box_generation = 0
        self.lock = threading.RLock()
        self.signin_dir = home / ".config/opsbox/manager/signin"
        self.owner_path = home / ".config/opsbox/manager/owner"
        self.config = config or Config(home)
        self.codex_owner_path = self.owner_path.with_name("codex-owner")
        self._codex_owner_invalid = False
        self._codex_owner = self._read_codex_owner()
        self.codex_rc = codex_rc
        self.codex_console = codex_console
        self.codex_binary = codex_binary
        self.codex_home = home / ".codex"
        self.codex_flow = None
        self.codex_actor = None
        self.codex_prompt = None
        self.codex_proof = None
        self.codex_timer = None
        self.codex_upgrade = None
        self._codex_signing_out = False

    def _read_codex_owner(self) -> tuple[str, str] | None:
        """Read the owner pin. An unreadable pin blocks Codex sign-in."""
        try:
            owner = json.loads(self.codex_owner_path.read_text())
            if not isinstance(owner, list) or len(owner) != 2 or not all(isinstance(value, str) and value for value in owner):
                raise ValueError("invalid owner record")
            return owner[0], owner[1]
        except FileNotFoundError:
            if not self.codex_owner_path.is_symlink():
                return None
        except (OSError, ValueError):
            pass
        self._codex_owner_invalid = True
        print("opsbox-manager: could not read the Codex owner record; Codex sign-in is blocked.", file=sys.stderr, flush=True)
        return None

    @property
    def mode(self) -> str | None:
        """Use the configured mode or recover it from the owner pins."""
        if self.config.mode:
            return self.config.mode
        claude_owned = self.owner_path.exists() or self.owner_path.is_symlink()
        codex_owned = self._codex_owner is not None or self._codex_owner_invalid or self.codex_owner_path.exists()
        if claude_owned and codex_owned:
            return "both"
        if codex_owned:
            return "codex"
        return "claude" if claude_owned else None

    def enabled(self, provider: str) -> bool:
        return self.mode in (provider, "both")

    def choose_mode(self, mode: str) -> None:
        """Claim a provider configuration only for a box with no existing sign-in."""
        with self.lock:
            if self.mode is not None:
                raise ValueError("This box already has a provider configuration.")
            if codex.identity(self.codex_home / "auth.json") is not None:
                raise ValueError("This box already has a Codex sign-in.")
            status = self.box_status()
            if status.get("error") or status.get("loggedIn") is not False:
                raise ValueError("Setup requires a box confirmed signed out of Claude.")
            if mode not in MODES or (mode != "claude" and self.codex_rc is None):
                raise ValueError("Choose Claude Code, Codex, or both.")
            self.config.set_mode(mode)

    def valid_session(self, token: str | None) -> bool:
        mode = self.mode
        if mode in ("codex", "both") and (self._codex_owner_invalid or self._codex_signing_out):
            return False
        return mode is not None and self.sessions.valid(token, mode=mode)

    def codex_owner(self) -> tuple[str, str] | None:
        return self._codex_owner

    def codex_signed_in(self) -> bool:
        owner = self.codex_owner()
        return owner is not None and codex.identity(self.codex_home / "auth.json") == owner

    def _clear_codex(self) -> None:
        if self.codex_timer is not None:
            self.codex_timer.cancel()
        if self.codex_flow is not None:
            self.codex_flow.close()
            shutil.rmtree(self.codex_flow.home, ignore_errors=True)
        self.codex_flow = self.codex_actor = self.codex_prompt = None
        self.codex_proof = self.codex_upgrade = self.codex_timer = None

    def _expire_codex(self, flow) -> None:
        with self.lock:
            if self.codex_flow is flow:
                if self.mode == "both":
                    self._clear_flow()
                self._clear_codex()

    def codex_login(self, actor: str | None) -> dict:
        with self.lock:
            mine = self.codex_flow is not None and _same(actor or "", self.codex_actor or "")
            return {"active": self.codex_flow is not None, "mine": mine, "first_setup": self.codex_owner() is None,
                    "prompt": self.codex_prompt if mine else None, "proved": mine and self.codex_proof is not None}

    def start_codex(self, actor: str, upgrade: str | None = None) -> None:
        with self.lock:
            if self._codex_owner_invalid:
                raise ValueError("The Codex owner record is unreadable. Recover it from the host.")
            if self._codex_signing_out:
                raise ValueError("Wait for Codex to finish signing out, then try again.")
            if upgrade:
                if self.mode != "claude" or not self.valid_session(upgrade):
                    raise ValueError("Sign in to Claude to add Codex.")
                if not self.config.can_set_mode():
                    raise ValueError("Set the provider mode to both in the opsbox config on the host.")
            elif not self.enabled("codex"):
                raise ValueError("Codex is not configured on this box.")
            if self.codex_rc is None:
                raise ValueError("Codex Remote Control is unavailable.")
            self._clear_flow()
            self._clear_codex()
            root = self.signin_dir / "codex"
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            flow = codex.LoginFlow(Path(tempfile.mkdtemp(dir=root)), self.codex_binary)
            self.codex_flow, self.codex_actor, self.codex_upgrade = flow, actor, upgrade
            try:
                self.codex_prompt = flow.start()
            except (OSError, ValueError):
                self._clear_codex()
                raise
            # A code approved just before expiry still gets the full cache-write grace period.
            self.codex_timer = threading.Timer(codex.DEVICE_CODE_LIFETIME + codex.CACHE_WRITE_GRACE,
                                               self._expire_codex, args=(flow,))
            self.codex_timer.daemon = True
            self.codex_timer.start()

    def _connect_codex(self, mode: str) -> None:
        new_signin = not self.codex_signed_in()
        enable = self.mode != mode
        if enable:
            self.config.set_mode(mode)
            self.sessions.revoke_all()
            self.close_consoles()
        if new_signin:
            codex.install_login(self.codex_flow.auth_path, self.codex_home)
        if self.codex_owner() is None:
            _write_private(self.codex_owner_path, json.dumps(self.codex_proof))
            self._codex_owner = self.codex_proof
        if new_signin or enable:
            self.codex_rc.start()

    def finish_codex(self, actor: str, label: str) -> str | None:
        with self.lock:
            if not self.codex_login(actor)["mine"] or self.codex_prompt is None:
                raise ValueError("Start signing in to Codex in this browser first.")
            try:
                proof = self.codex_flow.account()
            except ValueError:
                self._clear_codex()
                raise
            if proof is None:
                if self.codex_flow.approved_at is not None:
                    raise ValueError("OpenAI approved your sign-in. Codex is still saving it. Try again in a moment.")
                raise ValueError("Waiting for OpenAI to confirm your sign-in. Once it’s approved, try Finish signing in again.")
            try:
                if self.codex_owner() not in (None, proof):
                    raise WrongAccount("That's a different ChatGPT account or workspace from the one this box uses.")
                upgrade = self.codex_upgrade
                if upgrade and not self.valid_session(upgrade):
                    raise ValueError("Sign in to Claude again before adding Codex.")
            except ValueError:
                self._clear_codex()
                raise
            self.codex_proof = proof
            self.codex_prompt = None
            self.codex_flow.close()
            if self.mode == "both" and not upgrade:
                return None
            try:
                self._connect_codex("both" if upgrade else "codex")
            finally:
                self._clear_codex()
            return self.sessions.issue(label, mode=self.mode)

    def cancel_codex(self, actor: str) -> None:
        with self.lock:
            if self.codex_login(actor)["mine"]:
                self._clear_flow()
                self._clear_codex()

    def sign_codex_out(self) -> None:
        """Revoke browser access before stopping Codex outside the manager lock."""
        with self.lock:
            if self._codex_signing_out:
                return
            self.sessions.revoke_all()
            self._clear_flow()
            self._clear_codex()
            self._codex_signing_out = True
        try:
            self.close_consoles()
            self.codex_rc.sign_out()
        finally:
            with self.lock:
                self._codex_signing_out = False

    def owner(self) -> tuple[str, str] | None:
        """The (email, orgId) this box belongs to, or None before its first sign-in."""
        return claude.read_owner(self.owner_path)

    def _record_owner(self, account: tuple[str, str]) -> None:
        """Pin the box to *account*, unless it already belongs to one."""
        if self.owner() is None:
            _write_private(self.owner_path, json.dumps({"email": account[0], "orgId": account[1]}))

    def clear_stale_signins(self) -> None:
        """Log out and delete throwaway sign-ins a crash or restart left behind in the volume."""
        if not self.signin_dir.is_dir():
            return
        for leftover in self.signin_dir.iterdir():
            # Never follow a link out of the directory.
            if leftover.is_dir() and not leftover.is_symlink():
                if leftover.name != "codex":
                    claude.logout(config_dir=str(leftover), claude=self.claude_path)
                shutil.rmtree(leftover, ignore_errors=True)
            else:
                leftover.unlink(missing_ok=True)

    def box_status(self) -> dict:
        """The box's `claude auth status`, cached for 5 seconds: every page load and status poll asks."""
        cached = self._box_cache
        if cached is not None and time.monotonic() - cached[0] < 5:
            return cached[1]
        # One at a time: each is a process, and anyone on the LAN can ask. Others
        # get the last answer while it runs, or wait for it if there isn't one.
        if not self._box_lock.acquire(blocking=cached is None):
            return cached[1]
        try:
            cached = self._box_cache
            if cached is not None and time.monotonic() - cached[0] < 5:
                return cached[1]
            generation = self._box_generation
            status = claude.auth_status(claude=self.claude_path)
            # Not if the box's sign-in changed while that ran: it may predate it.
            if generation == self._box_generation:
                self._box_cache = (time.monotonic(), status)
        finally:
            self._box_lock.release()
        # A box signed in before the manager existed (the CLI, an older image)
        # is adopted: its account becomes the owner.
        account = claude.identity(status)
        if account is not None and self.mode != "codex" and generation == self._box_generation:
            adopt_legacy = self.mode is None
            self._record_owner(account)
            if adopt_legacy:
                self.rc.start()
        return status

    def forget_box_status(self) -> None:
        """The box's sign-in has just changed: nothing read before now counts."""
        self._box_generation += 1
        self._box_cache = None

    def box_identity(self) -> tuple[str, str] | None:
        """The box's (email, orgId), or None when it isn't signed in to claude.ai."""
        return claude.identity(self.box_status())

    def signin_mine(self, owner: str | None) -> bool:
        """Whether a sign-in is in progress and *owner* (a pre-session value) started it."""
        # Read once: another thread may clear it between the check and the use.
        started_by = self.login_owner
        return self.login is not None and started_by is not None and _same(owner or "", started_by)

    def start_signin(self, owner: str) -> str:
        """Start signing in, cancelling any other sign-in; return the claude.ai link."""
        with self.lock:
            if not self.enabled("claude"):
                raise ValueError("Choose a setup that includes Claude Code first.")
            if self.mode == "both" and not self.codex_login(owner)["proved"]:
                raise ValueError("Sign in to Codex in this browser first.")
            self._clear_flow()
            if self.box_status().get("error"):
                # Unknown is not signed out: a box sign-in now would run over
                # the box's own credentials.
                raise ValueError("Couldn't check the box's sign-in; try again.")
            if self.box_identity() is None:
                kind, config_dir = "box", None
            else:
                kind = "browser"
                self.signin_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                config_dir = tempfile.mkdtemp(dir=self.signin_dir)
            flow = claude.LoginFlow(config_dir, claude=self.claude_path)
            self.login, self.login_kind, self.login_dir, self.login_owner = flow, kind, config_dir, owner
            try:
                flow.start()
                url = flow.url(20)
            except OSError:
                url = None
            if url is None:
                self._clear_flow()
                raise ValueError("Claude didn't give a sign-in link. Try again.")
            self.login_url = url
            return url

    def finish_signin(self, code: str, label: str, owner: str) -> str:
        """Hand the code to Claude; return a new session token, or raise with what to do."""
        with self.lock:
            if not self.signin_mine(owner):
                raise ValueError("No sign-in is in progress in this browser. Start again.")
            mode = self.mode
            if mode == "both" and not self.codex_login(owner)["proved"]:
                raise ValueError("Sign in to Codex in this browser first.")
            # A malformed code raises ValueError here and leaves the sign-in
            # running, so the browser can paste it again.
            try:
                self.login.submit(code)
            except OSError:
                self._clear_flow()
                raise ValueError("That sign-in has ended. Start again.") from None
            try:
                ok = self.login.wait(60)
                if self.login_kind == "box":
                    self.forget_box_status()
                    account = claude.identity(self.box_status()) if ok else None
                    if account is None:
                        raise ValueError("Claude didn't accept that code. Start again.")
                    owner = self.owner()
                    if owner is not None and account != owner:
                        # Undo it before anything uses it; the supervisor
                        # also refuses to start Remote Control as this account.
                        claude.logout(claude=self.claude_path)
                        self.forget_box_status()
                        raise WrongAccount("That's a different Claude account from the one this box uses.")
                    self._record_owner(account)
                    # It only wakes Remote Control; it never starts a second one.
                    self.rc.start()
                    # What was open when the box was signed out opens again.
                    if self.resumed is not None:
                        self.resumed.start()
                else:
                    browser = None
                    if ok:
                        browser = claude.identity(claude.auth_status(config_dir=self.login_dir, claude=self.claude_path))
                    claude.logout(config_dir=self.login_dir, claude=self.claude_path)
                    if browser is None:
                        raise ValueError("Claude didn't accept that code. Start again.")
                    if browser != (self.owner() or self.box_identity()):
                        raise WrongAccount("That's a different Claude account from the one this box uses.")
                if mode == "both":
                    try:
                        self._connect_codex(mode)
                    finally:
                        self._clear_codex()
                return self.sessions.issue(label, mode=mode)
            finally:
                self._clear_flow()

    def cancel_signin(self, owner: str) -> None:
        """Cancel the sign-in in progress, but only for the browser that started it."""
        with self.lock:
            if self.signin_mine(owner):
                self._clear_flow()

    def close_consoles(self) -> None:
        """Close every browser's shell and Codex consoles: every browser has been signed out."""
        self.shells.close_all()
        if self.codex_consoles is not None:
            self.codex_consoles.close_all()

    def sign_box_out(self) -> None:
        """Stop Remote Control and the conversations held open, sign the box out of Claude, and end every browser's session."""
        with self.lock:
            self.sessions.revoke_all()
            self.close_consoles()
            self._clear_flow()
            self._clear_codex()
            self.rc.stop()
            # Each is a bridge to the Claude app in its own right, and would keep
            # running on the sign-in it started with.
            if self.resumed is not None:
                self.resumed.suspend()
            claude.logout(claude=self.claude_path)
            self.forget_box_status()

    def _clear_flow(self) -> None:
        """Cancel the flow, delete a browser flow's throwaway sign-in, and clear the fields."""
        if self.login is not None:
            self.login.cancel()
        if self.login_dir is not None:
            shutil.rmtree(self.login_dir, ignore_errors=True)
        self.login = self.login_kind = self.login_dir = self.login_url = self.login_owner = None


class Handler(http.server.BaseHTTPRequestHandler):
    """One request to the manager page."""

    server_version = "opsbox"
    sys_version = ""
    # Seconds a connection may sit without sending or reading anything. Without
    # it, a thousand idle connections from one LAN host hold a thousand threads
    # and the page stops answering. The console's keepalive comes every 15.
    timeout = 30
    # A console message mustn't wait for the last one to be acknowledged, which a
    # client can take up to 200 ms over, or keystrokes echo late and output stutters.
    disable_nagle_algorithm = True

    # -- logging -----------------------------------------------------------

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Log changes and failures; skip what the page does constantly: its polls and keystrokes."""
        # No path at all on a request line too broken to have one.
        quiet = self.command == "GET" or getattr(self, "path", "") in QUIET_ROUTES
        if quiet and isinstance(code, int) and code < 400:
            return
        super().log_request(code, size)

    def log_message(self, format: str, *args: object) -> None:
        """One short line to stderr, without any query string: a stranger chooses the path it holds."""
        line = (format % args).split("?", 1)[0]
        # Escape sequences would drive the terminal of whoever reads the log.
        line = re.sub(r"[\x00-\x1f\x7f-\x9f]", lambda found: f"\\x{ord(found[0]):02x}", line)[:LOG_LINE_LIMIT]
        print(f"opsbox-manager: {self.address_string()} {line}", file=sys.stderr, flush=True)

    # -- request helpers -----------------------------------------------------

    @property
    def manager(self) -> Manager:
        """The Manager this server runs."""
        return self.server.manager

    def _host_ok(self) -> bool:
        """Whether the Host header is an IP address, localhost, or a configured name."""
        host = self.headers.get("Host", "")
        if host.startswith("["):
            host = host[1:].split("]", 1)[0]
        else:
            host = host.rsplit(":", 1)[0]
        host = host.lower()
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return host == "localhost" or host in self.manager.hosts

    def _cookies(self) -> dict[str, str]:
        """The request's cookies, by name."""
        cookies: dict[str, str] = {}
        for part in self.headers.get("Cookie", "").split(";"):
            name, sep, value = part.strip().partition("=")
            if sep:
                cookies.setdefault(name, value)
        return cookies

    def _presession(self) -> str | None:
        """The pre-session cookie's value, when it has the shape this server makes."""
        value = self._cookies().get(PRESESSION_COOKIE, "")
        return value if PRESESSION_SHAPE.fullmatch(value) else None

    def _session(self) -> str | None:
        """The session token, when the cookie holds a valid one."""
        token = self._cookies().get(SESSION_COOKIE)
        return token if self.manager.valid_session(token) else None

    def _box(self, session: str | None) -> dict:
        """What the page may say about the box: without a session, only whether it's signed in and has an owner."""
        if self.manager.mode == "codex":
            return {"loggedIn": self.manager.codex_signed_in(), "owned": self.manager.codex_owner() is not None}
        status = self.manager.box_status()
        if not session:
            return {"loggedIn": bool(status.get("loggedIn")), "owned": self.manager.owner() is not None}
        box = {name: status.get(name) for name in ("loggedIn", "email", "orgName", "subscriptionType")}
        if status.get("error"):
            box["unknown"] = True
        return box

    def _login(self, presession: str | None) -> dict:
        """The sign-in in progress, with its link only for the browser that started it."""
        with self.manager.lock:
            mine = self.manager.signin_mine(presession)
            return {"active": self.manager.login is not None, "mine": mine,
                    "url": self.manager.login_url if mine else None}

    # -- responses -------------------------------------------------------------

    def _headers(self, status: int, content_type: str, cookies: list[str] = (), length: int | None = None,
                 *, headers: tuple[tuple[str, str], ...] = ()) -> None:
        """Send the status line and headers, the security headers included."""
        self.send_response(status)
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self._responded = True

    def _send(self, status: int, body: bytes, content_type: str, *, cookies: list[str] = ()) -> None:
        """Send a complete response."""
        self._headers(status, content_type, cookies, len(body))
        self.wfile.write(body)

    def _text(self, status: int, body: bytes) -> None:
        """Send a plain-text response."""
        self._send(status, body, "text/plain; charset=utf-8")

    def _json(self, status: int, data: dict, *, headers: tuple[tuple[str, str], ...] = ()) -> None:
        """Send a JSON response."""
        body = json.dumps(data).encode()
        self._headers(status, "application/json", length=len(body), headers=headers)
        self.wfile.write(body)

    def _wants_fetch(self) -> bool:
        """Whether manager.js sent this: it updates the page itself, so a reload's flash would come later, out of place."""
        return self.headers.get("X-Opsbox-Fetch") == "1"

    def _no_content(self) -> None:
        """Done, and nothing to say."""
        self._headers(204, "text/plain")

    def _refuse(self, status: int, message: str) -> None:
        """Say why not: to manager.js as JSON, to a plain form as the page with an error on it."""
        if self._wants_fetch():
            self._json(status, {"error": message})
        else:
            self._page(status=status, error=message)

    def _redirect(self, flash: str | None = None, cookies: list[str] = ()) -> None:
        """A 303 back to the page, with a flash message id when there is one."""
        if self._wants_fetch() and not cookies:
            self._no_content()
            return
        cookies = list(cookies)
        if flash in MESSAGES:
            cookies.append(f"{FLASH_COOKIE}={flash}; Path=/; HttpOnly; SameSite=Strict; Max-Age=30")
        self.send_response(303)
        self.send_header("Location", "/")
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Length", "0")
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self._responded = True

    def _page(self, *, status: int = 200, error: str | None = None, cookies: list[str] = ()) -> None:
        """Render the page, with an error when an action was refused."""
        session = self._session()
        presession = self._presession()
        set_cookies = list(cookies)
        if presession is None:
            presession = secrets.token_urlsafe(32)
            set_cookies.append(f"{PRESESSION_COOKIE}={presession}; Path=/; HttpOnly; SameSite=Strict")
        flash = MESSAGES.get(self._cookies().get(FLASH_COOKIE, ""))
        if FLASH_COOKIE in self._cookies():
            set_cookies.append(_clear(FLASH_COOKIE))
        ctx = {
            "session": bool(session),
            "csrf": self.manager.sessions.csrf(session) if session else "",
            "presession": presession,
            "box": self._box(session),
            "mode": self.manager.mode,
            "setup_step": "providers" if urllib.parse.urlsplit(self.path).path in ("/setup", "/setup/choose") else "welcome",
            "rc": self.manager.rc.status() if session and self.manager.enabled("claude") else {},
            "codex_rc": self.manager.codex_rc.status() if session and self.manager.enabled("codex") else {},
            "codex_signed_in": self.manager.codex_signed_in() if session and self.manager.enabled("codex") else False,
            "can_add_codex": (self.manager.mode == "claude" and self.manager.codex_rc is not None
                              and self.manager.config.can_set_mode()),
            "codex_login": self.manager.codex_login(presession),
            "login": self._login(presession),
            "ssh": keys.describe_ssh() if session else {},
            "files": files.listing() if session else [],
            "max_file_size_bytes": self.manager.config.max_file_size_bytes,
            "env": keys.env_rows() if session else [],
            "browsers": self._browsers(session) if session else [],
            **self._conversation_lists(session, fresh=True),
            "flash": flash,
            "error": error,
        }
        self._send(status, self.manager.render(ctx).encode(), "text/html; charset=utf-8", cookies=set_cookies)

    def _browsers(self, session: str) -> list[dict]:
        """The signed-in browsers, with this one marked."""
        this = session_id(session)
        return [{**row, "current": row["id"] == this} for row in self.manager.sessions.list()]

    def _conversation_lists(self, session: str | None, *, fresh: bool) -> dict:
        """What the conversations box shows. *fresh* asks what's running now: a page being opened
        shows it as it is, and a poll can take an answer a few seconds old."""
        manager = self.manager
        return {
            "conversations": self._conversations(fresh) if session and manager.enabled("claude") else {"rows": [], "more": 0},
            "codex_conversations": self._codex_conversations() if session and manager.enabled("codex") else None,
            # Show all asked for every conversation: the past ones aren't folded away.
            "conversations_all": self._everything(),
        }

    def _conversations(self, fresh: bool) -> dict:
        """The newest conversations, or all of them on ?conversations=all, each with whether it's
        held open here, or else where it's running."""
        manager = self.manager
        if manager.index is None:
            return {"rows": [], "more": 0}
        elsewhere = manager.live.where(manager.rc.status().get("pid"), fresh=fresh)
        held = manager.resumed.status() if manager.resumed else {}
        listed = manager.index.refresh()
        # Running ones always, however old: a held one's Close, Console and question are on its row.
        shown = listed if self._everything() else [
            c for n, c in enumerate(listed) if n < CONVERSATIONS_SHOWN or c.id in held or c.id in elsewhere
        ]
        # Running ones by when they began, the newest first, and not by when they
        # were last active: busy ones would swap places under a finger.
        shown = (sorted((c for c in shown if c.id in held or c.id in elsewhere), key=lambda c: (-c.started, c.id))
                 + [c for c in shown if c.id not in held and c.id not in elsewhere])
        rows = [{"id": c.id, "title": c.title, "last_prompt": c.last_prompt, "folder": self._folder(c.cwd),
                 "last_active": c.last_active, "held": held.get(c.id),
                 "elsewhere": None if c.id in held else elsewhere.get(c.id)} for c in shown]
        return {"rows": rows, "more": len(listed) - len(shown)}

    def _codex_conversations(self) -> dict | None:
        """Codex's conversations, as _conversations lists Claude's; None while Remote Control's daemon is down."""
        threads = self.manager.codex_threads.list() if self.manager.codex_threads else None
        if threads is None:
            return None
        # Open ones always, however old, as for Claude's.
        shown = threads if self._everything() else [
            t for n, t in enumerate(threads) if n < CONVERSATIONS_SHOWN or t.state != "notLoaded"
        ]
        # Open ones in an order that activity doesn't change, as for Claude's.
        # Codex's ids begin with the time they were made, so this is newest first.
        shown = (sorted((t for t in shown if t.state != "notLoaded"), key=lambda t: t.id, reverse=True)
                 + [t for t in shown if t.state == "notLoaded"])
        rows = [{"id": t.id, "title": t.title, "folder": self._folder(t.cwd), "last_active": t.last_active,
                 "state": t.state} for t in shown]
        return {"rows": rows, "more": len(threads) - len(shown)}

    def _everything(self) -> bool:
        """Whether the page asked for every conversation, ?conversations=all, not only the newest."""
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("conversations") == ["all"]

    def _folder(self, path: str | None) -> str:
        """A conversation's folder, with the box's home as ~."""
        # As titles are: valid JSON can hold half a character, which the page can't be encoded with.
        folder = (path or "").encode("utf-8", "replace").decode("utf-8")
        home = str(self.manager.home)
        if folder == home or folder.startswith(home + "/"):
            folder = "~" + folder[len(home):]
        return folder

    def _status(self, session: str) -> dict:
        """What manager.js needs to keep the page current without reloading it."""
        rc = self.manager.rc.status() if self.manager.enabled("claude") else {}
        symbol, word = STATE_LABELS.get(rc.get("state"), ("?", "Unknown"))
        codex_rc = self.manager.codex_rc.status() if self.manager.enabled("codex") else {}
        codex_symbol, codex_word = STATE_LABELS.get(codex_rc.get("state"), ("?", "Unknown"))
        shell = self.manager.shells.get(session_id(session))
        return {
            "box": self._box(session),
            "rc": {**rc, "symbol": symbol, "word": word, "detail": detail_line(rc)},
            "codex": {**codex_rc, "symbol": codex_symbol, "word": codex_word},
            "codexSignedIn": self.manager.codex_signed_in() if codex_rc else False,
            "login": {"active": self.manager.login is not None},
            "shell": {"open": shell is not None and shell.running()},
            "codexConversations": self._codex_activity(),
            "conversationsVersion": conversations_version({
                "csrf": self.manager.sessions.csrf(session), "mode": self.manager.mode,
                **self._conversation_lists(session, fresh=False),
            }),
            "conversations": {
                conversation_id: {"state": held["state"],
                                  "symbol": conversation_status(held["state"])[0],
                                  "word": conversation_status(held["state"])[1],
                                  "activity": held.get("activity")}
                for conversation_id, held in (self.manager.resumed.status() if self.manager.resumed and self.manager.enabled("claude") else {}).items()
            },
        }

    def _codex_activity(self) -> dict:
        """What each of Codex's loaded conversations is doing, for its console tab."""
        if not self.manager.enabled("codex") or self.manager.codex_threads is None:
            return {}
        return {t.id: {"activity": t.activity} for t in self.manager.codex_threads.list() or [] if t.activity}

    def _form(self) -> dict[str, str] | None:
        """The urlencoded body, first value per field; None after sending an error."""
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._text(411, b"Send a Content-Length.")
            return None
        # A negative length would make read() wait for the connection to close.
        if length < 0 or length > MAX_BODY:
            self._text(413, b"That's too much to send.")
            return None
        raw = self.rfile.read(length)
        if len(raw) != length:
            self._text(400, b"That form arrived cut short.")
            return None
        try:
            fields = urllib.parse.parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True, max_num_fields=20)
        except ValueError:
            self._text(400, b"That form has too many fields.")
            return None
        return {name: values[0] for name, values in fields.items()}

    # -- dispatch ----------------------------------------------------------------

    def do_GET(self) -> None:
        """GET: the page, its static files, the status, and the console."""
        self._guarded(self._get)

    def do_POST(self) -> None:
        """POST: every change."""
        self._guarded(self._post)

    def do_PUT(self) -> None:
        self._guarded(self._unknown_route)

    def do_DELETE(self) -> None:
        self._guarded(self._unknown_route)

    def _unknown_route(self, path: str) -> None:
        self._text(404, b"Not found.")

    def _guarded(self, handle) -> None:
        """Run *handle*; an unexpected error gets a 500 and its traceback in the log, never the page."""
        self._responded = False
        try:
            if not self._host_ok():
                self._text(421, WRONG_HOST)
                return
            path = urllib.parse.urlsplit(self.path).path
            if path.startswith(api.PREFIX):
                api.serve(self, path)
            else:
                handle(path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc(file=sys.stderr)
            if not self._responded:
                self._text(500, b"Something went wrong; the container log has the details.")

    def _get(self, path: str) -> None:
        """Route a GET by exact path."""
        if path in ("/", "/setup"):
            self._page()
        elif path.startswith("/static/") and path[len("/static/"):] in STATIC:
            name = path[len("/static/"):]
            try:
                body = (self.manager.static_dir / name).read_bytes()
            except OSError:
                self._text(404, b"Not found.")
                return
            self._send(200, body, STATIC[name])
        elif path == "/api/status":
            session = self._session()
            if not session:
                self._json(401, {"error": "Sign in first."})
                return
            self._json(200, self._status(session))
        elif path in ("/console", "/codex/console"):
            token = self._session()
            provider = "claude" if path == "/console" else "codex"
            if not token:
                self._json(401, {"error": "Sign in first."})
            elif not self.manager.enabled(provider):
                self._text(404, b"Not found.")
            else:
                self._stream(self.manager.console if provider == "claude" else self.manager.codex_console, token)
        elif path == "/shell/stream":
            self._shell_stream()
        elif path == "/conversations/console":
            token = self._session()
            if not self.manager.enabled("claude"):
                self._text(404, b"Not found.")
                return
            if not token:
                self._json(401, {"error": "Sign in first."})
                return
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            runner = self._held((query.get("id") or [""])[0])
            if runner is None:
                self._json(404, {"error": "That conversation isn't open."})
                return
            self._stream(runner.console, token, tell_end=True)
        elif path == "/codex/conversations/console":
            self._codex_console_stream()
        else:
            self._text(404, b"Not found.")

    def _held(self, conversation_id: str):
        """The supervisor holding this conversation open, or None."""
        resumed = self.manager.resumed
        return resumed.runner(conversation_id) if resumed and conversation_id else None

    def _codex_console_stream(self) -> None:
        """This browser's console for one of Codex's conversations, as server-sent events."""
        token = self._session()
        if not self.manager.enabled("codex") or self.manager.codex_consoles is None:
            self._text(404, b"Not found.")
            return
        if not token:
            self._json(401, {"error": "Sign in first."})
            return
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        console = self.manager.codex_consoles.get(session_id(token), (query.get("id") or [""])[0])
        if console is None:
            self._json(404, {"error": "This browser has no console open for that conversation."})
            return
        console.viewer_joined()
        try:
            self._stream(console.console, token, tell_end=True)
        finally:
            console.viewer_left()

    def _shell_stream(self) -> None:
        """This browser's shell, as server-sent events."""
        token = self._session()
        if not token:
            self._json(401, {"error": "Sign in first."})
            return
        shell = self.manager.shells.get(session_id(token))
        if shell is None:
            self._json(404, {"error": "This browser has no shell open."})
            return
        shell.viewer_joined()
        try:
            self._stream(shell.console, token, tell_end=True)
        finally:
            shell.viewer_left()

    def _stream(self, console, token: str, *, tell_end: bool = False) -> None:
        """Server-sent events: everything kept so far as one "reset" event, then each chunk as it comes."""
        backlog, q = console.attach()
        checked = time.monotonic()
        try:
            # No Content-Length: the stream lasts as long as the page is open,
            # and HTTP/1.0 ends it by closing the connection.
            self._send_stream_headers()
            self.wfile.write(b"event: reset\ndata: " + base64.b64encode(backlog) + b"\n\n")
            self.wfile.flush()
            while True:
                try:
                    chunk = q.get(timeout=15)
                except queue.Empty:
                    # Closed with this viewer's queue full, the None never arrived.
                    chunk = None if console.closed else b""
                if chunk is None:
                    if tell_end:
                        self.wfile.write(b"event: end\ndata: \n\n")
                        self.wfile.flush()
                    return
                if not console.subscribed(q):
                    # Dropped for falling behind; the page reconnects.
                    return
                # Before anything is written, so a signed-out browser's open
                # console gets nothing more (checked at most once a second).
                if time.monotonic() - checked >= 1:
                    if not self.manager.valid_session(token):
                        return
                    checked = time.monotonic()
                self.wfile.write(b"data: " + base64.b64encode(chunk) + b"\n\n" if chunk else b": keepalive\n\n")
                self.wfile.flush()
        except OSError:
            pass
        finally:
            console.unsubscribe(q)

    def _send_stream_headers(self) -> None:
        """Headers for the console's event stream: no length, and no proxy buffering."""
        self.send_response(200)
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", "text/event-stream")
        # nginx would otherwise hold the stream back until a buffer fills.
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self._responded = True

    def _post(self, path: str) -> None:
        """Route a POST by exact path, after the CSRF check."""
        if path == "/files":
            self._upload()
            return
        form = self._form()
        if form is None:
            return
        if path in ("/setup/choose", "/signin/start", "/signin/code", "/signin/cancel",
                    "/signin/codex/start", "/signin/codex/finish", "/signin/codex/cancel"):
            self._signin(path, form)
            return
        session = self._session()
        if not session or not self.manager.sessions.check_csrf(session, form.get("csrf", "")):
            self._text(403, b"Sign in first, then try again.")
            return
        try:
            self._action(path, form, session)
        except keys.Refused as refused:
            self._refuse(400, str(refused))

    def _action(self, path: str, form: dict[str, str], session: str) -> None:
        """A signed-in browser's change, by exact path; keys.Refused says why not."""
        manager = self.manager
        if (path.startswith(("/rc/", "/console/", "/conversations/")) or path == "/box/signout") and not manager.enabled("claude"):
            self._text(404, b"Not found.")
        elif path.startswith("/codex/") and not manager.enabled("codex"):
            self._text(404, b"Not found.")
        elif path == "/rc/start":
            manager.rc.start()
            self._redirect("started")
        elif path == "/rc/stop":
            manager.rc.stop()
            self._redirect("stopped")
        elif path == "/rc/restart":
            if manager.rc.restart():
                self._redirect("restarted")
            else:
                self._refuse(400, "Remote Control isn't running, so there's nothing to restart.")
        elif path == "/rc/answer":
            answer = form.get("answer")
            if answer in ("yes", "no") and manager.rc.answer(answer == "yes", form.get("question", "")):
                self._redirect("answered" if answer == "yes" else "stopped")
            else:
                self._refuse(400, "Remote Control isn't asking anything.")
        elif path == "/console/input":
            self._typed(manager.rc.write, form, "Remote Control isn't running.")
        elif path == "/console/resize":
            size = self._size(form)
            if size:
                manager.rc.resize(*size)
                self._no_content()
        elif path == "/codex/conversations/archive":
            if manager.codex_threads is None:
                self._refuse(400, "That conversation isn't on this box.")
            else:
                # Only an id Codex listed ever reaches it: codex_threads checks.
                manager.codex_threads.archive(form.get("id", ""))
                if manager.codex_consoles is not None:
                    manager.codex_consoles.close_thread(form.get("id", ""))
                self._redirect("archived")
        elif path == "/codex/conversations/console/open":
            size = self._size(form)
            if size:
                # Only a conversation Codex lists ever reaches its command line,
                # and the daemon is asked now: a daemon gone since the last listing
                # leaves Codex offering to run the conversation without it, beside
                # the app's copy.
                thread = manager.codex_threads.find(form.get("id", ""), fresh=True) if manager.codex_threads else None
                if thread is None or manager.codex_consoles is None:
                    self._refuse(409, "That conversation isn't on this box, or Codex Remote Control isn't running.")
                else:
                    owner = session_id(session)
                    manager.codex_consoles.open(owner, thread, *size)
                    # Signed out while it started: its sign-out found nothing to close.
                    if not manager.valid_session(session):
                        manager.codex_consoles.close(owner, thread.id)
                    self._no_content()
        elif path == "/codex/conversations/console/close":
            if manager.codex_consoles is not None:
                manager.codex_consoles.close(session_id(session), form.get("id", ""))
            self._no_content()
        elif path == "/codex/conversations/input":
            console = self._codex_console(session, form)
            self._typed(console.write if console else None, form, "This browser has no console open for that conversation.")
        elif path == "/codex/conversations/resize":
            size = self._size(form)
            console = self._codex_console(session, form)
            if size:
                if console:
                    console.resize(*size)
                self._no_content()
        elif path == "/codex/start":
            manager.codex_rc.start()
            self._redirect("started")
        elif path == "/codex/stop":
            manager.codex_rc.stop()
            self._redirect("stopped")
        elif path == "/codex/restart":
            if manager.codex_rc.restart():
                self._redirect("restarted")
            else:
                self._refuse(400, "Codex Remote Control isn't running.")
        elif path == "/codex/pair":
            code = manager.codex_rc.pair()
            if self._session() == session:
                self._json(200, {"code": code})
            else:
                self._json(401, {"error": "Sign in first."})
        elif path == "/codex/signout":
            manager.sign_codex_out()
            self._redirect("codex-signed-out", [_clear(SESSION_COOKIE)])
        elif path == "/setup/add-codex":
            if presession := self._presession():
                try:
                    manager.start_codex(presession, upgrade=session)
                except ValueError as refused:
                    self._page(status=400, error=str(refused))
                else:
                    self._redirect()
            else:
                self._refuse(400, "Reload the page and try again.")
        elif path == "/shell/open":
            size = self._size(form)
            if size:
                manager.shells.open(session_id(session), *size)
                self._no_content()
        elif path == "/shell/restart":
            size = self._size(form)
            if size:
                manager.shells.open(session_id(session), *size, replace=True)
                self._no_content()
        elif path == "/shell/input":
            shell = manager.shells.get(session_id(session))
            self._typed(shell.write if shell else None, form, "This browser has no shell open.")
        elif path == "/shell/resize":
            size = self._size(form)
            shell = manager.shells.get(session_id(session))
            if size:
                if shell:
                    shell.resize(*size)
                self._no_content()
        elif path == "/conversations/open":
            index, resumed = manager.index, manager.resumed
            # Only a transcript the index lists ever reaches claude.
            conversation = index.get(form.get("id", "")) if index and resumed else None
            if conversation is None:
                self._refuse(400, "That conversation isn't on this box.")
            elif resumed.runner(conversation.id) is None and conversation.id in (served.live() or set()):
                # Two processes appending to one transcript would interleave it.
                self._refuse(409, "That conversation is already running, in the app or a shell.")
            else:
                resumed.open(conversation)
                self._redirect("opened")
        elif path == "/conversations/close":
            if manager.resumed and manager.resumed.close(form.get("id", "")):
                self._redirect("closed")
            else:
                self._refuse(400, "That conversation isn't open.")
        elif path == "/conversations/input":
            runner = self._held(form.get("id", ""))
            self._typed(runner.write if runner else None, form, "That conversation isn't open.")
        elif path == "/conversations/resize":
            size = self._size(form)
            runner = self._held(form.get("id", ""))
            if size:
                if runner:
                    runner.resize(*size)
                self._no_content()
        elif path == "/ssh/generate":
            keys.generate_ssh()
            self._redirect("generated")
        elif path == "/ssh/remove":
            keys.remove_ssh()
            self._redirect("removed")
        elif path == "/files/remove":
            files.remove(form.get("path", ""))
            self._redirect("removed")
        elif path == "/env":
            keys.set_env(form.get("name", ""), form.get("value", ""), hidden=form.get("hidden") == "1")
            self._redirect("saved")
        elif path == "/env/remove":
            keys.remove_env(form.get("name", ""))
            self._redirect("removed")
        elif path == "/browsers/signout":
            this = session_id(session)
            target = form.get("id") or this
            # Sessions first: closing a shell takes a moment, and a session still
            # valid during it could open another.
            if target == this:
                manager.sessions.revoke(session)
            else:
                manager.sessions.revoke_id(target)
            manager.shells.close(target)
            if manager.codex_consoles is not None:
                manager.codex_consoles.close_owner(target)
            if target == this:
                self._redirect("browser-signed-out", [_clear(SESSION_COOKIE)])
            else:
                self._redirect("other-signed-out")
        elif path == "/browsers/signout-all":
            manager.sessions.revoke_all()
            manager.close_consoles()
            self._redirect("all-signed-out", [_clear(SESSION_COOKIE)])
        elif path == "/box/signout":
            manager.sign_box_out()
            self._redirect("box-signed-out", [_clear(SESSION_COOKIE)])
        else:
            self._text(404, b"Not found.")

    def _codex_console(self, session: str, form: dict[str, str]):
        """This browser's console for the conversation the form names, or None."""
        consoles = self.manager.codex_consoles
        return consoles.get(session_id(session), form.get("id", "")) if consoles else None

    def _typed(self, write, form: dict[str, str], gone: str) -> None:
        """Hand keystrokes to a terminal."""
        data = form.get("data", "")
        if len(data) > MAX_INPUT:
            self._json(413, {"error": "That's too much to type at once."})
        elif write is not None and write(data.encode()):
            self._no_content()
        else:
            self._json(409, {"error": gone})

    def _size(self, form: dict[str, str]) -> tuple[int, int] | None:
        """A terminal's columns and rows from a form; None after refusing nonsense."""
        try:
            cols, rows = int(form.get("cols", "")), int(form.get("rows", ""))
        except ValueError:
            cols = rows = 0
        if 1 <= cols <= 1000 and 1 <= rows <= 1000:
            return cols, rows
        self._json(400, {"error": "That isn't a terminal size."})
        return None

    def _upload(self) -> None:
        """A file from the page's upload form. The session is checked before the body is even read."""
        session = self._session()
        if not session:
            self._text(403, b"Sign in first, then try again.")
            return
        if not files.UPLOAD_SLOTS.acquire(blocking=False):
            self._refuse(503, "The box is handling other uploads. Try again.")
            return
        try:
            self._upload_file(session)
        finally:
            files.UPLOAD_SLOTS.release()

    def _upload_file(self, session: str) -> None:
        """Read and verify one multipart upload while holding an upload slot."""
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._text(411, b"Send a Content-Length.")
            return
        limit = self.manager.config.max_file_size_bytes
        # The multipart body also includes headers, metadata and boundaries.
        if length < 0 or length > limit + MAX_BODY:
            self._text(413, b"That's too much to send.")
            return
        body = self.rfile.read(length)
        fields = _multipart(self.headers.get("Content-Type", ""), body)
        if fields is None:
            self._text(400, b"That isn't an upload.")
            return
        csrf = fields.get("csrf", b"").decode("utf-8", errors="replace")
        if not self.manager.sessions.check_csrf(session, csrf):
            self._text(403, b"Sign in first, then try again.")
            return
        # With its file, or a request with nothing in it could empty one.
        from_folder = fields.get("folder") == b"1" and "file" in fields
        try:
            files.save(
                fields.get("path", b"").decode("utf-8", errors="replace"),
                fields.get("file", b""),
                from_folder=from_folder,
                max_file_size=limit,
            )
        except keys.Refused as refused:
            self._refuse(400, str(refused))
            return
        self._redirect("uploaded")

    def _signin(self, path: str, form: dict[str, str]) -> None:
        """The sign-in routes, which work before there's a session, so the pre-session cookie guards them."""
        presession = self._presession()
        if presession is None or not _same(presession, form.get("csrf", "")):
            self._text(403, b"This form has expired. Reload the page.")
            return
        manager = self.manager
        try:
            if path == "/setup/choose":
                manager.choose_mode(form.get("mode", ""))
                self._redirect()
            elif path == "/signin/start":
                manager.start_signin(owner=presession)
                self._redirect()
            elif path == "/signin/code":
                label = self.headers.get("User-Agent", "a browser")[:120]
                token = manager.finish_signin(form.get("code", ""), label=label, owner=presession)
                self._session_started(token)
            elif path == "/signin/cancel":
                manager.cancel_signin(owner=presession)
                self._redirect()
            elif path == "/signin/codex/start":
                manager.start_codex(presession)
                self._redirect()
            elif path == "/signin/codex/cancel":
                manager.cancel_codex(presession)
                self._redirect()
            elif path == "/signin/codex/finish":
                label = self.headers.get("User-Agent", "a browser")[:120]
                if token := manager.finish_codex(presession, label):
                    self._session_started(token)
                else:
                    self._redirect()
        except WrongAccount as refused:
            self._page(status=403, error=str(refused))
        except ValueError as refused:
            self._page(status=400, error=str(refused))

    def _session_started(self, token: str) -> None:
        self._redirect("signed-in", [f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_MAX_AGE}"])


class Server(http.server.ThreadingHTTPServer):
    """A thread per connection, with a limit on how many one address can hold."""

    daemon_threads = True
    # socketserver's default of 5 resets connections in a burst, and a page load
    # is one: the page, its stylesheets, its scripts.
    request_queue_size = 128

    def __init__(self, *args, **kwargs) -> None:
        self._connections: dict[object, str] = {}
        self._connections_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def verify_request(self, request, client_address) -> bool:
        """Whether to take this connection: a False closes it, unanswered."""
        address = client_address[0]
        with self._connections_lock:
            held = sum(1 for other in self._connections.values() if other == address)
            if held >= MAX_CONNECTIONS_PER_CLIENT or len(self._connections) >= MAX_CONNECTIONS:
                return False
            self._connections[request] = address
        return True

    def shutdown_request(self, request) -> None:
        """A connection has ended, one way or the other."""
        with self._connections_lock:
            self._connections.pop(request, None)
        super().shutdown_request(request)


def serve(manager: Manager, host: str = "0.0.0.0", port: int = 8080) -> Server:
    """Create the server (the caller runs serve_forever)."""
    server = Server((host, port), Handler)
    server.manager = manager
    return server
