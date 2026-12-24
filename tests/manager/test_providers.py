"""Exercise the provider wizard, native login protocol and browser authorization."""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

import pytest
from fake_codex_daemon import FakeDaemon
from fake_codex_daemon import thread as codex_thread
from webtest import Browser, StubRC, context_of, serve_box, sign_in

from opsbox.manager import codex, codex_threads, render, web
from opsbox.manager.config import Config
from opsbox.manager.sessions import session_id
from opsbox.manager.supervisor import Console


class StubCodex(StubRC):
    def __init__(self, home):
        super().__init__()
        self.home = home

    def pair(self):
        return "TEST-PAIR"

    def sign_out(self):
        self.stop()
        (self.home / ".codex/auth.json").unlink(missing_ok=True)


@pytest.fixture
def provider_box(tmp_path, fake_claude, monkeypatch):
    rc = StubCodex(tmp_path / "box")
    binary = tmp_path / "codex"
    binary.write_text(f"#!{sys.executable}\n" + Path(__file__).with_name("fake_codex.py").read_text())
    binary.chmod(0o755)
    for box in serve_box(tmp_path, monkeypatch, mode=None, codex_rc=rc, codex_console=Console(), codex_binary=str(binary)):
        box.codex_rc = rc
        yield box
        box.manager._clear_codex()


def pre(browser):
    browser.get("/")
    return browser.cookies[web.PRESESSION_COOKIE]


def choose(browser, mode):
    return browser.post("/setup/choose", {"csrf": pre(browser), "mode": mode})


def sign_into_codex(browser):
    token = pre(browser)
    assert browser.post("/signin/codex/start", {"csrf": token}).status == 303
    assert browser.ctx()["codex_login"]["prompt"] == [codex.DEVICE_URL, "TEST-CODE"]
    return browser.post("/signin/codex/finish", {"csrf": token})


def test_wizard_and_codex_only(provider_box, monkeypatch):
    box = provider_box
    browser = Browser(box.port)
    welcome = render.page(browser.ctx())
    assert 'href="/setup">Get started' in welcome
    assert "Sign in to Claude" not in welcome
    options = render.page(context_of(browser.get("/setup")))
    for value in ("claude", "codex", "both"):
        assert f'name="mode" value="{value}"' in options
    assert browser.post("/signin/start", {"csrf": pre(browser)}).status == 400
    assert choose(browser, "codex").status == 303
    assert "turn on device code sign-in" in render.page(browser.ctx())
    assert choose(Browser(box.port), "both").status == 400
    assert browser.get("/api/status").status == 401
    assert sign_into_codex(browser).status == 303
    assert box.manager.config.path.read_text() == "mode: codex\n"
    assert json.loads(box.manager.codex_owner_path.read_text()) == ["user-1", "workspace-1"]
    page = render.page(browser.ctx())
    assert "turn on device code sign-in" not in render.page(Browser(box.port).ctx())
    assert re.search(r'aria-controls="pane-codex"[^>]*>.*?<span class="label">Codex</span></button>', page)
    assert 'id="tab-shell"' in page
    assert 'id="tab-rc"' not in page
    assert '<p class="sub" id="rc-detail"></p>' in page
    assert box.rc.calls == []
    assert browser.get("/console").status == 404
    assert browser.post("/rc/stop", {"csrf": browser.csrf()}).status == 404
    assert browser.post("/codex/pair", {"csrf": browser.csrf()}).body == b'{"code": "TEST-PAIR"}'
    assert browser.post("/codex/stop", {"csrf": browser.csrf()}).status == 303
    assert box.codex_rc.calls == ["start", "stop"] and box.rc.calls == []
    assert browser.post("/codex/signout", {"csrf": browser.csrf()}).status == 303
    assert browser.get("/api/status").status == 401
    assert not (box.home / ".codex/auth.json").exists()
    monkeypatch.setenv("FAKE_CODEX_WORKSPACE", "workspace-2")
    assert sign_into_codex(browser).status == 403
    assert browser.get("/api/status").status == 401


def test_both_proofs_are_required_in_the_same_browser(provider_box):
    box = provider_box
    browser, stranger = Browser(box.port), Browser(box.port)
    assert choose(browser, "both").status == 303
    assert browser.post("/signin/start", {"csrf": pre(browser)}).status == 400
    assert browser.post("/signin/codex/start", {"csrf": pre(browser)}).status == 303
    assert stranger.ctx()["codex_login"]["prompt"] is None
    assert stranger.post("/signin/codex/finish", {"csrf": pre(stranger)}).status == 400
    assert browser.post("/signin/codex/finish", {"csrf": pre(browser)}).status == 303
    assert browser.get("/api/status").status == 401
    assert browser.post("/shell/open", {"csrf": pre(browser), "cols": 80, "rows": 24}).status == 403
    assert stranger.post("/signin/start", {"csrf": pre(stranger)}).status == 400
    assert not (box.home / ".codex/auth.json").exists()
    assert sign_in(browser).status == 303
    live = box.home / ".codex/auth.json"
    assert codex.identity(live) == ("user-1", "workspace-1")
    page = render.page(browser.ctx())
    assert re.search(r'aria-controls="pane-rc"[^>]*>.*?<span class="label">Claude Code</span></button>', page)
    assert re.search(r'aria-controls="pane-codex"[^>]*>.*?<span class="label">Codex</span></button>', page)
    assert box.rc.calls == ["start"]
    stranger.cookies[web.SESSION_COOKIE] = box.manager.sessions.issue("Claude only")
    assert stranger.get("/api/status").status == 401
    assert sign_into_codex(stranger).status == 303
    assert stranger.get("/api/status").status == 401
    assert sign_in(stranger).status == 303
    assert stranger.get("/api/status").status == 200
    assert box.rc.calls == ["start"], "browser verification restarted the box"
    assert browser.post("/box/signout", {"csrf": browser.csrf()}).status == 303
    assert stranger.get("/api/status").status == 401
    assert codex.identity(live) == ("user-1", "workspace-1")


def test_dual_mode_keeps_the_device_challenge_until_the_cache_arrives(provider_box, monkeypatch):
    box = provider_box
    monkeypatch.setenv("OPSBOX_MODE", "both")
    monkeypatch.setenv("FAKE_CODEX_DEFER_CACHE", "1")
    box.manager.config = Config(box.home)
    browser = Browser(box.port)
    token = pre(browser)
    assert browser.post("/signin/codex/start", {"csrf": token}).status == 303
    flow = box.manager.codex_flow
    until(lambda: not flow.completions.empty())

    pending = browser.post("/signin/codex/finish", {"csrf": token})
    assert pending.status == 400
    assert "OpenAI approved your sign-in. Codex is still saving it." in context_of(pending)["error"]
    assert browser.ctx()["codex_login"]["prompt"] == [codex.DEVICE_URL, "TEST-CODE"]
    assert box.manager.codex_flow is flow
    assert browser.get("/api/status").status == 401

    (flow.home / "pending-auth.json").replace(flow.auth_path)
    assert browser.post("/signin/codex/finish", {"csrf": token}).status == 303
    page = render.page(browser.ctx())
    assert "Sign in to Claude" in page and "Sign in with ChatGPT" not in page
    assert browser.get("/api/status").status == 401
    assert sign_in(browser).status == 303
    assert browser.get("/api/status").status == 200
    assert box.manager.codex_signed_in()


def test_missing_codex_cache_times_out_from_approval(provider_box, monkeypatch):
    box = provider_box
    monkeypatch.setenv("FAKE_CODEX_DEFER_CACHE", "1")
    clock = 1000
    monkeypatch.setattr(codex, "monotonic", lambda: clock)
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    token = pre(browser)
    assert browser.post("/signin/codex/start", {"csrf": token}).status == 303
    flow = box.manager.codex_flow
    until(lambda: not flow.completions.empty())
    clock += 59
    pending = browser.post("/signin/codex/finish", {"csrf": token})
    assert "Codex is still saving it" in context_of(pending)["error"]
    clock += 1
    failed = browser.post("/signin/codex/finish", {"csrf": token})
    assert "Codex couldn't save it. Start sign-in again." in context_of(failed)["error"]
    assert box.manager.codex_flow is None and not flow.home.exists()
    assert browser.get("/api/status").status == 401
    assert browser.post("/signin/codex/start", {"csrf": token}).status == 303


def test_cache_can_arrive_just_after_device_code_expiry(provider_box, monkeypatch):
    box = provider_box
    monkeypatch.setenv("FAKE_CODEX_DEFER_CACHE", "1")
    monkeypatch.setattr(codex, "DEVICE_CODE_LIFETIME", 1)
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    token = pre(browser)
    assert browser.post("/signin/codex/start", {"csrf": token}).status == 303
    flow = box.manager.codex_flow
    until(lambda: not flow.completions.empty())
    # Cross the real cleanup timer's original deadline before the first Finish click.
    time.sleep(1.1)
    (flow.home / "pending-auth.json").replace(flow.auth_path)
    assert browser.post("/signin/codex/finish", {"csrf": token}).status == 303
    assert browser.get("/api/status").status == 200


def test_cached_identity_requires_matching_approval_within_code_lifetime(tmp_path, monkeypatch):
    flow = codex.LoginFlow(tmp_path)
    flow.login_id = "current"
    monkeypatch.setattr(codex, "identity", lambda path: ("user-1", "workspace-1"))
    flow.completions.put((flow.expires - 1, {"loginId": "previous", "success": True}))
    assert flow.account() is None
    monkeypatch.setattr(codex, "monotonic", lambda: flow.expires + 1)
    flow.completions.put((flow.expires, {"loginId": "current", "success": True}))
    with pytest.raises(ValueError, match="device code expired"):
        flow.account()


def test_an_approval_in_the_codes_last_minute_outlives_it(tmp_path, monkeypatch):
    """Approved just before the code expired, Finish after: Codex is still saving it, not "expired"."""
    flow = codex.LoginFlow(tmp_path)
    flow.login_id = "current"
    flow.completions.put((flow.expires - 1, {"loginId": "current", "success": True}))
    monkeypatch.setattr(codex, "monotonic", lambda: flow.expires + 30)
    assert flow.account() is None
    monkeypatch.setattr(codex, "identity", lambda path: ("user-1", "workspace-1"))
    assert flow.account() == ("user-1", "workspace-1")


def test_a_request_from_codex_is_not_taken_for_a_reply(tmp_path):
    """Codex's own requests carry ids too: only a reply, with no method, answers ours."""
    flow = codex.LoginFlow(tmp_path)
    flow._read(iter(['{"id": 2, "method": "item/tool/requestUserInput", "params": {}}\n',
                     '{"id": 2, "result": {"loginId": "x"}}\n']))
    assert flow.replies.get_nowait() == {"id": 2, "result": {"loginId": "x"}}


def test_losing_mode_keeps_the_codex_owner_and_refuses_setup(provider_box):
    box = provider_box
    owner = Browser(box.port)
    assert choose(owner, "codex").status == 303
    assert sign_into_codex(owner).status == 303
    box.manager.config.path.write_text("# mode: both\nmanager:\n  hosts: [opsbox.home]\n")
    box.manager.config.mode = None
    stranger = Browser(box.port)
    assert box.manager.mode == "codex"
    assert choose(stranger, "claude").status == 400
    assert stranger.post("/signin/start", {"csrf": pre(stranger)}).status == 400
    assert stranger.get("/api/status").status == 401
    assert owner.get("/api/status").status == 200
    assert not box.manager.owner_path.exists()


def test_setup_refuses_unknown_claude_status(provider_box, monkeypatch):
    monkeypatch.setattr(provider_box.manager, "box_status", lambda: {"error": "not available", "loggedIn": False})
    assert choose(Browser(provider_box.port), "codex").status == 400


def test_legacy_claude_signin_is_adopted_without_yaml(provider_box):
    box = provider_box
    (Path(os.environ["FAKE_CLAUDE_HOME"]) / "signed-in").write_text("me@example.com")
    assert not box.manager.owner_path.exists()
    assert not box.manager.config.path.exists()
    box.manager.box_status()
    assert box.manager.mode == "claude"
    assert box.manager.owner() == ("me@example.com", "org-1")
    assert box.rc.calls == ["start"]

    token = box.manager.sessions.issue("pre-upgrade")
    stored = box.manager.sessions.path
    sessions = json.loads(stored.read_text())
    for session in sessions.values():
        session.pop("mode")
    stored.write_text(json.dumps(sessions))
    browser = Browser(box.port)
    browser.cookies[web.SESSION_COOKIE] = token
    assert browser.get("/api/status").status == 200


def test_unreadable_codex_owner_blocks_codex_without_blocking_claude(provider_box):
    box = provider_box
    box.manager.codex_owner_path.parent.mkdir(parents=True, exist_ok=True)
    box.manager.codex_owner_path.write_text("{unreadable")
    box.manager._codex_owner = box.manager._read_codex_owner()
    assert box.manager.mode == "codex"
    browser = Browser(box.port)
    assert browser.post("/signin/codex/start", {"csrf": pre(browser)}).status == 400
    assert choose(browser, "claude").status == 400
    box.manager.config.mode = "claude"
    assert sign_in(browser).status == 303
    assert browser.get("/api/status").status == 200


def test_codex_signout_releases_manager_lock(provider_box, monkeypatch):
    box = provider_box
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    assert sign_into_codex(browser).status == 303
    stopping, release = threading.Event(), threading.Event()

    def sign_out():
        stopping.set()
        release.wait(timeout=5)

    monkeypatch.setattr(box.codex_rc, "sign_out", sign_out)
    thread = threading.Thread(target=box.manager.sign_codex_out)
    thread.start()
    try:
        assert stopping.wait(timeout=2)
        assert box.manager.lock.acquire(timeout=1)
        box.manager.lock.release()
        assert browser.get("/api/status").status == 401
    finally:
        release.set()
        thread.join(timeout=2)


def until(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "Codex supervisor did not reach the expected state"
        time.sleep(0.02)


def test_real_codex_supervisor_recovers_pairs_and_stops(provider_box, monkeypatch):
    box = provider_box
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    assert sign_into_codex(browser).status == 303
    console = Console()
    rc = codex.RemoteControl(console, home=box.manager.codex_home, workdir=str(box.home),
                             env_file=box.home / "unused", owner=box.manager.codex_owner, binary=box.manager.codex_binary)
    commands = box.home / "commands"
    monkeypatch.setenv("FAKE_CODEX_COMMAND_LOG", str(commands))
    monkeypatch.setenv("FAKE_CODEX_BAD_START", "1")
    rc.start()
    try:
        until(lambda: b"temporary connection failure" in console.output())
        monkeypatch.delenv("FAKE_CODEX_BAD_START")
        monkeypatch.setenv("FAKE_CODEX_BAD_JSON", "1")
        until(lambda: commands.read_text().count("remote-control start") >= 2)
        monkeypatch.delenv("FAKE_CODEX_BAD_JSON")
        until(lambda: rc.status()["state"] == "running")
        assert rc.pair() == "TEST-PAIR"
        monkeypatch.setenv("FAKE_CODEX_BAD_PAIR", "1")
        with pytest.raises(ValueError, match="pairing code"):
            rc.pair()
        assert b"TEST-PRIVATE-PAIR" not in console.output()
        monkeypatch.setenv("FAKE_CODEX_SLOW_START", "1")
        assert rc.restart()
        until(lambda: commands.read_text().count("remote-control start") >= 4)
        rc.stop()
        assert rc.status()["state"] == "stopped"
        assert "disable-remote-control\nremote-control stop --json\n" in commands.read_text()
        rc.sign_out()
        assert not (box.manager.codex_home / "auth.json").exists()
    finally:
        rc.stop()


def test_codex_supervisor_replaces_an_unpinned_package(tmp_path):
    home = tmp_path / "codex"
    current = home / "packages/app-server-daemon/current"
    current.mkdir(parents=True)
    (current / "untrusted").touch()
    rc = codex.RemoteControl(Console(), home=home, workdir=str(tmp_path), env_file=tmp_path / "unused", owner=lambda: None)
    rc._package()
    assert current.readlink() == Path(codex.CODEX).parents[1]



def test_existing_claude_browser_can_add_codex_and_other_sessions_must_reauthenticate(provider_box):
    box = provider_box
    first, second = Browser(box.port), Browser(box.port)
    assert choose(first, "claude").status == 303
    assert sign_in(first).status == 303
    assert sign_in(second).status == 303
    assert first.post("/setup/add-codex", {"csrf": first.csrf()}).status == 303
    assert first.post("/signin/codex/finish", {"csrf": pre(first)}).status == 303
    assert first.get("/api/status").status == 200
    assert second.get("/api/status").status == 401
    assert box.manager.mode == "both"
    assert box.rc.calls == ["start"]


def test_shell_restart_replaces_only_its_browser_shell(provider_box):
    box = provider_box
    first, second = Browser(box.port), Browser(box.port)
    assert choose(first, "claude").status == 303
    for browser in (first, second):
        assert sign_in(browser).status == 303
        assert browser.post("/shell/open", {"csrf": browser.csrf(), "cols": 80, "rows": 24}).status == 204
    first_id, second_id = (session_id(browser.cookies[web.SESSION_COOKIE]) for browser in (first, second))
    old_first, old_second = box.manager.shells.get(first_id), box.manager.shells.get(second_id)
    html = render.page(first.ctx())
    assert 'id="shell-restart">Restart' in html
    assert first.post("/shell/restart", {"csrf": first.csrf(), "cols": 95, "rows": 36}).status == 204
    assert box.manager.shells.get(first_id) is not old_first
    assert box.manager.shells.get(second_id) is old_second
    assert box.rc.calls == ["start"]


def test_codex_conversations_are_listed_and_archived_from_the_page(provider_box):
    """Through the daemon's socket: the page lists them, and archives only one it listed, with the page's token."""
    box = provider_box
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    assert sign_into_codex(browser).status == 303
    first, second, never = (f"01a23725-8241-7223-a1c4-0eddf6b6185{n}" for n in range(3))
    daemon = FakeDaemon(box.manager.codex_home, [
        codex_thread(first, name="Fix the alert", cwd=str(box.home / "workspace"), state="idle", updated=200),
        codex_thread(second, preview="older one", cwd="/elsewhere", updated=100),
    ])
    try:
        box.manager.codex_threads = codex_threads.Threads(box.manager.codex_home)
        assert browser.ctx()["codex_conversations"] == {"rows": [
            {"id": first, "title": "Fix the alert", "folder": "~/workspace", "last_active": 200.0, "state": "idle"},
            {"id": second, "title": "older one", "folder": "/elsewhere", "last_active": 100.0, "state": "notLoaded"},
        ], "more": 0}
        assert browser.post("/codex/conversations/archive", {"csrf": "wrong", "id": first}).status == 403
        assert browser.post("/codex/conversations/archive", {"csrf": browser.csrf(), "id": never}).status == 400
        assert browser.post("/codex/conversations/archive", {"csrf": browser.csrf(), "id": first}).status == 303
        archived = [r["params"] for r in daemon.requests if r.get("method") == "thread/archive"]
        assert archived == [{"threadId": first}]
        assert [r["id"] for r in browser.ctx()["codex_conversations"]["rows"]] == [second]
    finally:
        daemon.stop()


def test_only_the_newest_codex_conversations_are_shown_until_asked_for_all(provider_box):
    """As for Claude's: CONVERSATIONS_SHOWN at first, and an open one however old."""
    box = provider_box
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    assert sign_into_codex(browser).status == 303
    count = web.CONVERSATIONS_SHOWN + 3
    ids = [f"01a23725-8241-7223-a1c4-{n:012x}" for n in range(count)]
    # The oldest is the open one.
    daemon = FakeDaemon(box.manager.codex_home, [
        codex_thread(thread_id, name=f"n{n}", updated=1000 + n, state="idle" if n == 0 else "notLoaded")
        for n, thread_id in enumerate(ids)
    ])
    try:
        box.manager.codex_threads = codex_threads.Threads(box.manager.codex_home)
        listed = browser.ctx()["codex_conversations"]
        assert (len(listed["rows"]), listed["more"]) == (web.CONVERSATIONS_SHOWN + 1, 2)
        assert [r["id"] for r in listed["rows"]][:2] == [ids[0], ids[-1]]
        every = json.loads(browser.get("/?conversations=all").body.decode()[len("<html>"):-len("</html>")])
        assert (len(every["codex_conversations"]["rows"]), every["codex_conversations"]["more"]) == (count, 0)
    finally:
        daemon.stop()


def test_a_codex_only_box_lists_only_codex_conversations(provider_box):
    """Claude's conversations: on a Codex box nothing lists them, and nothing can open one. Codex's are listed instead."""
    box = provider_box
    folder = box.home / ".claude/projects/-home-opsbox-workspace"
    folder.mkdir(parents=True)
    conversation = "0b6f6a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
    (folder / f"{conversation}.jsonl").write_text(
        '{"type": "user", "timestamp": "2026-11-20T03:04:05Z", "message": {"role": "user", "content": "hi"}}\n')
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    assert sign_into_codex(browser).status == 303
    ctx = browser.ctx()
    assert ctx["conversations"] == {"rows": [], "more": 0}
    page = render.page(ctx)
    assert 'id="conversations-claude"' not in page and "data-console=" not in page
    # No Remote Control daemon in the test, so nothing to list: it says why.
    assert 'id="conversations-codex"' in page and "while Codex Remote Control is running" in page
    assert 'role="tablist" aria-label="Conversations"' not in page
    for path in ("/conversations/open", "/conversations/close", "/conversations/input"):
        assert browser.post(path, {"csrf": browser.csrf(), "id": conversation}).status == 404, path
    assert box.resumed.opened == []
    assert browser.get(f"/conversations/console?id={conversation}").status == 404
    assert json.loads(browser.get("/api/status").body)["conversations"] == {}


def test_codex_s_open_conversations_keep_their_order_however_busy(provider_box) -> None:
    """The newest made first, as their ids tell, whichever was active last. The rest go by activity."""
    from types import SimpleNamespace
    box = provider_box
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    assert sign_into_codex(browser).status == 303
    ids = [f"01a23725-8241-7223-a1c4-0eddf6b6185{n}" for n in range(4)]

    def order(*active: int) -> list[int]:
        # As Threads lists them: the last active first. The first two are open.
        threads = [codex_threads.Thread(id=ids[n], title="", cwd=None, last_active=100.0 - at,
                                        state="active" if n < 2 else "notLoaded") for at, n in enumerate(active)]
        box.manager.codex_threads = SimpleNamespace(list=lambda: threads)
        return [ids.index(r["id"]) for r in browser.ctx()["codex_conversations"]["rows"]]
    assert order(3, 1, 0, 2) == [1, 0, 3, 2]
    assert order(0, 2, 1, 3) == [1, 0, 2, 3]


def test_a_codex_conversations_console(provider_box, tmp_path):
    """Opened only for a conversation Codex lists, and only in this browser: typed into, streamed, resized,
    closed; closed for every browser when the conversation is archived, and for one when it's signed out."""
    from test_web import open_stream, read_event

    from opsbox.manager import keys
    from opsbox.manager.codex_consoles import CodexConsoles
    box = provider_box
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    assert sign_into_codex(browser).status == 303
    listed, waiting, never = (f"01a23725-8241-7223-a1c4-0eddf6b6185{n}" for n in range(3))
    daemon = FakeDaemon(box.manager.codex_home, [
        codex_thread(listed, name="Fix the alert", cwd=str(box.home / "workspace"), state="active", updated=200),
        codex_thread(waiting, name="Plex", status={"type": "active", "activeFlags": ["waitingOnApproval"]}, updated=100),
    ])
    consoles = CodexConsoles(home=box.manager.codex_home, workdir=str(box.home / "workspace"),
                             env_file=keys.env_path(), binary=str(tmp_path / "codex"))
    try:
        box.manager.codex_threads = codex_threads.Threads(box.manager.codex_home)
        box.manager.codex_consoles = consoles
        token = browser.csrf()
        # What each is doing, for its tab.
        assert json.loads(browser.get("/api/status").body)["codexConversations"] == {
            listed: {"activity": "working"}, waiting: {"activity": "waiting"}}
        size = {"csrf": token, "cols": "90", "rows": "30"}
        assert browser.post("/codex/conversations/console/open", {**size, "id": never}).status == 409
        assert consoles.get(session_id(browser.cookies[web.SESSION_COOKIE]), never) is None
        assert browser.post("/codex/conversations/console/open", {**size, "csrf": "wrong", "id": listed}).status == 403
        assert browser.get(f"/codex/conversations/console?id={listed}").status == 404
        assert browser.post("/codex/conversations/console/open", {**size, "id": listed}).status == 204
        conn, resp = open_stream(browser, f"/codex/conversations/console?id={listed}")
        try:
            assert resp.status == 200 and resp.headers["Content-Type"] == "text/event-stream"
            assert read_event(resp)[0] == "event: reset"
            assert browser.post("/codex/conversations/input", {"csrf": token, "id": listed, "data": "hello\r"}).status == 204
            seen = b""
            while b"typed: hello" not in seen:
                seen += base64.b64decode(read_event(resp)[-1][len("data: "):])
        finally:
            conn.close()
        assert browser.post("/codex/conversations/resize", {"csrf": token, "id": listed, "cols": "100", "rows": "40"}).status == 204
        # Another browser has none of its own, and can't type into this one.
        other = Browser(box.port)
        assert sign_into_codex(other).status == 303
        assert other.get(f"/codex/conversations/console?id={listed}").status == 404
        assert other.post("/codex/conversations/input", {"csrf": other.csrf(), "id": listed, "data": "x"}).status == 409
        # Closed with its tab.
        mine = consoles.get(session_id(browser.cookies[web.SESSION_COOKIE]), listed)
        assert browser.post("/codex/conversations/console/close", {"csrf": token, "id": listed}).status == 204
        assert consoles.get(session_id(browser.cookies[web.SESSION_COOKIE]), listed) is None
        assert browser.post("/codex/conversations/input", {"csrf": token, "id": listed, "data": "x"}).status == 409
        # Archived: every browser's console for it closes.
        assert browser.post("/codex/conversations/console/open", {**size, "id": listed}).status == 204
        assert other.post("/codex/conversations/console/open", {**size, "csrf": other.csrf(), "id": listed}).status == 204
        assert browser.post("/codex/conversations/archive", {"csrf": token, "id": listed}).status == 303
        assert all(consoles.get(session_id(b.cookies[web.SESSION_COOKIE]), listed) is None for b in (browser, other))
        # Signed out: that browser's consoles close, and only its.
        assert browser.post("/codex/conversations/console/open", {**size, "id": waiting}).status == 204
        assert other.post("/codex/conversations/console/open", {**size, "csrf": other.csrf(), "id": waiting}).status == 204
        other_id = session_id(other.cookies[web.SESSION_COOKIE])
        assert other.post("/browsers/signout", {"csrf": other.csrf()}).status == 303
        assert consoles.get(other_id, waiting) is None
        assert consoles.get(session_id(browser.cookies[web.SESSION_COOKIE]), waiting) is not None
        assert not mine.running()
    finally:
        consoles.close_all()
        daemon.stop()


def test_codex_consoles_are_not_on_a_claude_box(box):
    """Behind the same gate as Codex's other routes, and no activity in the status, whatever Codex would say."""
    from types import SimpleNamespace

    from opsbox.manager.codex_threads import Thread
    thread = Thread(id="01a23725-8241-7223-a1c4-0eddf6b61851", title="", cwd=None, last_active=0.0,
                    state="active", activity="working")
    box.manager.codex_threads = SimpleNamespace(list=lambda **_: [thread], find=lambda *_, **__: thread)
    browser = Browser(box.port)
    assert sign_in(browser).status == 303
    token, thread_id = browser.csrf(), thread.id
    # A console of this browser's own, so that only the gate keeps it out.
    box.manager.codex_consoles = SimpleNamespace(get=lambda owner, wanted: object(), close=lambda *_: None)
    for path in ("/codex/conversations/console/open", "/codex/conversations/console/close",
                 "/codex/conversations/input", "/codex/conversations/resize"):
        assert browser.post(path, {"csrf": token, "id": thread_id, "cols": "80", "rows": "24"}).status == 404, path
    assert browser.get(f"/codex/conversations/console?id={thread_id}").status == 404
    assert json.loads(browser.get("/api/status").body)["codexConversations"] == {}


def codex_consoles_box(box, tmp_path):
    """A signed-in browser on a Codex box, a daemon listing one conversation, and consoles that run the fake codex."""
    from opsbox.manager import keys
    from opsbox.manager.codex_consoles import CodexConsoles
    browser = Browser(box.port)
    assert choose(browser, "codex").status == 303
    assert sign_into_codex(browser).status == 303
    listed = "01a23725-8241-7223-a1c4-0eddf6b61850"
    daemon = FakeDaemon(box.manager.codex_home, [codex_thread(listed, name="Fix the alert", state="idle")])
    consoles = CodexConsoles(home=box.manager.codex_home, workdir=str(box.home / "workspace"),
                             env_file=keys.env_path(), binary=str(tmp_path / "codex"))
    box.manager.codex_threads = codex_threads.Threads(box.manager.codex_home)
    box.manager.codex_consoles = consoles
    return browser, daemon, consoles, listed


def open_console(browser, thread_id):
    return browser.post("/codex/conversations/console/open",
                        {"csrf": browser.csrf(), "id": thread_id, "cols": "80", "rows": "24"})


def test_a_codex_console_needs_the_daemon_there_now(provider_box, tmp_path):
    """Listed a moment ago isn't enough: a daemon gone since leaves Codex offering to run without it."""
    browser, daemon, consoles, listed = codex_consoles_box(provider_box, tmp_path)
    try:
        assert json.loads(browser.get("/api/status").body)["codexConversations"] == {listed: {"activity": "ready"}}
        daemon.stop()
        assert open_console(browser, listed).status == 409
        assert consoles.get(session_id(browser.cookies[web.SESSION_COOKIE]), listed) is None
    finally:
        consoles.close_all()
        daemon.stop()


def test_a_codex_console_opened_as_its_browser_is_signed_out_is_closed(provider_box, tmp_path):
    """The sign-out's close came first and found nothing: the open closes what it started."""
    browser, daemon, consoles, listed = codex_consoles_box(provider_box, tmp_path)
    started = []
    real_open = consoles.open

    def open_during_a_sign_out(owner, thread, cols, rows):
        provider_box.manager.sessions.revoke_all()
        started.append(real_open(owner, thread, cols, rows))
        return started[-1]

    consoles.open = open_during_a_sign_out
    try:
        assert open_console(browser, listed).status == 204
        assert consoles.get(session_id(browser.cookies[web.SESSION_COOKIE]), listed) is None
        deadline = time.monotonic() + 5
        while started[0].running() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not started[0].running()
    finally:
        consoles.close_all()
        daemon.stop()


@pytest.mark.parametrize("path", ["/browsers/signout-all", "/codex/signout"])
def test_signing_out_closes_codex_consoles(provider_box, tmp_path, path):
    """Every browser's, as with shells."""
    browser, daemon, consoles, listed = codex_consoles_box(provider_box, tmp_path)
    try:
        assert open_console(browser, listed).status == 204
        owner = session_id(browser.cookies[web.SESSION_COOKIE])
        console = consoles.get(owner, listed)
        assert console is not None
        assert browser.post(path, {"csrf": browser.csrf()}).status == 303
        assert consoles.get(owner, listed) is None
        deadline = time.monotonic() + 5
        while console.running() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not console.running()
    finally:
        consoles.close_all()
        daemon.stop()
