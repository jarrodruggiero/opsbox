"""Exercise the provider wizard, native login protocol and browser authorization."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from webtest import Browser, StubRC, context_of, serve_box, sign_in

from opsbox.manager import codex, render, web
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
    assert 'href="/setup">Get Started' in welcome
    assert "Sign in to Claude" not in welcome
    options = render.page(context_of(browser.get("/setup")))
    for value in ("claude", "codex", "both"):
        assert f'name="mode" value="{value}"' in options
    assert browser.post("/signin/start", {"csrf": pre(browser)}).status == 400
    assert choose(browser, "codex").status == 303
    assert choose(Browser(box.port), "both").status == 400
    assert browser.get("/api/status").status == 401
    assert sign_into_codex(browser).status == 303
    assert box.manager.config.path.read_text() == "mode: codex\n"
    assert json.loads(box.manager.codex_owner_path.read_text()) == ["user-1", "workspace-1"]
    page = render.page(browser.ctx())
    assert "Codex Remote Control" in page and 'id="tab-shell"' in page
    assert "Claude Code Remote Control" not in page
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
    assert "Claude Code Remote Control" in render.page(browser.ctx())
    assert "Codex Remote Control" in render.page(browser.ctx())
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


def test_a_codex_only_box_has_no_conversations(provider_box):
    """Conversations are Claude's: on a Codex box nothing lists them, and nothing can open one."""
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
    assert 'id="conversations"' not in render.page(ctx)
    for path in ("/conversations/open", "/conversations/close", "/conversations/input"):
        assert browser.post(path, {"csrf": browser.csrf(), "id": conversation}).status == 404, path
    assert box.resumed.opened == []
    assert browser.get(f"/conversations/console?id={conversation}").status == 404
    assert json.loads(browser.get("/api/status").body)["conversations"] == {}
