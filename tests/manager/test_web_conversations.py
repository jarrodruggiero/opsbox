"""Tests for the manager's Conversations routes: listing, opening, closing and each one's console."""
from __future__ import annotations

import base64
import json

from webtest import Browser, sign_in

from opsbox.manager import web

A = "0b6f6a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
B = "1c7a7b4f-2d3e-4f60-9b0c-1d2e3f4a5b6c"


def transcript(box, conversation_id: str, title: str = "Backup job fix", cwd: str | None = None, when: str = "2026-11-20T03:04:05Z") -> None:
    """A transcript on the box, with one message and a title."""
    folder = box.home / ".claude/projects/-home-opsbox-workspace"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [
        {"type": "user", "timestamp": when, "cwd": cwd or str(box.home / "workspace/home"), "message": {"role": "user", "content": "hi"}},
        {"type": "ai-title", "aiTitle": title},
    ]
    (folder / f"{conversation_id}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))


def signed_in(box) -> Browser:
    browser = Browser(box.port)
    assert sign_in(browser).status == 303
    return browser


def test_the_page_lists_conversations_with_their_folder_under_home(box) -> None:
    """Newest first, the folder shown from ~, and whether each is held open."""
    transcript(box, A, "Older", when="2026-11-20T03:04:05Z")
    transcript(box, B, "Newer", cwd="/elsewhere", when="2026-11-21T03:04:05Z")
    browser = signed_in(box)
    rows = browser.ctx()["conversations"]["rows"]
    assert [(r["id"], r["title"], r["last_prompt"], r["folder"], r["held"]) for r in rows] == [
        (B, "Newer", "hi", "/elsewhere", None),
        (A, "Older", "hi", "~/workspace/home", None),
    ]


def test_codex_conversations_are_not_on_a_claude_box(box) -> None:
    """Neither listed nor archived: the route is Codex's, behind the same gate as Codex's other routes."""
    browser = signed_in(box)
    assert browser.ctx()["codex_conversations"] is None
    assert browser.post("/codex/conversations/archive", {"csrf": browser.csrf(), "id": A}).status == 404


def test_signed_out_the_page_lists_nothing(box) -> None:
    transcript(box, A)
    assert Browser(box.port).ctx()["conversations"] == {"rows": [], "more": 0}


def test_only_the_newest_are_shown_until_asked_for_all(box) -> None:
    """CONVERSATIONS_SHOWN at first, the rest counted; ?conversations=all shows every one."""
    for n in range(web.CONVERSATIONS_SHOWN + 3):
        transcript(box, f"0b6f6a3e-1c2d-4e5f-8a9b-{n:012x}", when=f"2026-11-20T03:{n:02d}:00Z")
    browser = signed_in(box)
    listed = browser.ctx()["conversations"]
    assert (len(listed["rows"]), listed["more"]) == (web.CONVERSATIONS_SHOWN, 3)
    assert listed["rows"][0]["id"].endswith(f"{web.CONVERSATIONS_SHOWN + 2:012x}"), "newest first"
    assert browser.ctx()["conversations_all"] is False
    page = json.loads(browser.get("/?conversations=all").body.decode()[len("<html>"):-len("</html>")])
    every = page["conversations"]
    assert (len(every["rows"]), every["more"]) == (web.CONVERSATIONS_SHOWN + 3, 0)
    assert page["conversations_all"] is True


def test_open_takes_only_a_conversation_on_this_box(box) -> None:
    """A listed id is opened; any other id, a path included, never reaches claude."""
    transcript(box, A)
    browser = signed_in(box)
    for refused in (B, "", "../../etc/passwd", f"{A}.jsonl", A.upper(), f"{A} --dangerously-skip-permissions"):
        resp = browser.post("/conversations/open", {"csrf": browser.csrf(), "id": refused})
        assert resp.status == 400, refused
        assert b"isn&#x27;t on this box" in resp.body or b"isn't on this box" in resp.body
    assert box.resumed.opened == []
    assert browser.post("/conversations/open", {"csrf": browser.csrf(), "id": A}).status == 303
    assert box.resumed.opened == [A]
    assert browser.ctx()["conversations"]["rows"][0]["held"]["state"] == "running"


def test_conversation_routes_need_a_session_and_csrf(box) -> None:
    transcript(box, A)
    browser = Browser(box.port)
    for path in ("/conversations/open", "/conversations/close", "/conversations/input"):
        assert browser.post(path, {"csrf": browser.csrf(), "id": A}).status == 403, path
    assert sign_in(browser).status == 303
    assert browser.post("/conversations/open", {"csrf": "wrong", "id": A}).status == 403
    assert box.resumed.opened == []
    assert browser.get(f"/conversations/console?id={A}").status in (401, 404)


def test_close(box) -> None:
    """Close ends a held conversation; one that isn't held says so."""
    transcript(box, A)
    browser = signed_in(box)
    assert browser.post("/conversations/close", {"csrf": browser.csrf(), "id": A}).status == 400
    browser.post("/conversations/open", {"csrf": browser.csrf(), "id": A})
    assert browser.post("/conversations/close", {"csrf": browser.csrf(), "id": A}).status == 303
    assert box.resumed.closed == [A]
    assert browser.ctx()["conversations"]["rows"][0]["held"] is None


def test_typing_and_resizing_reach_that_conversation(box) -> None:
    transcript(box, A)
    browser = signed_in(box)
    assert browser.post("/conversations/input", {"csrf": browser.csrf(), "id": A, "data": "x"}).status == 409
    browser.post("/conversations/open", {"csrf": browser.csrf(), "id": A})
    runner = box.resumed.held[A]
    assert browser.post("/conversations/input", {"csrf": browser.csrf(), "id": A, "data": "y\r"}).status == 204
    assert runner.typed == [b"y\r"]
    assert box.rc.typed == [], "Remote Control's own terminal gets none of it"
    assert browser.post("/conversations/resize", {"csrf": browser.csrf(), "id": A, "cols": "100", "rows": "30"}).status == 204
    assert runner.sizes == [(100, 30)]


def test_status_says_which_are_held_and_how(box) -> None:
    transcript(box, A)
    browser = signed_in(box)
    assert json.loads(browser.get("/api/status").body)["conversations"] == {}
    browser.post("/conversations/open", {"csrf": browser.csrf(), "id": A})
    held = json.loads(browser.get("/api/status").body)["conversations"]
    assert held == {A: {"state": "running", "symbol": "●", "word": "In the app", "activity": None}}
    # What the session is doing, for its tab in the console.
    box.resumed.activities[A] = "working"
    assert json.loads(browser.get("/api/status").body)["conversations"][A]["activity"] == "working"


def test_a_held_conversation_s_console_streams(box) -> None:
    """Its console streams like Remote Control's, and only for one that's held."""
    transcript(box, A)
    browser = signed_in(box)
    assert browser.get(f"/conversations/console?id={A}").status == 404
    browser.post("/conversations/open", {"csrf": browser.csrf(), "id": A})
    runner = box.resumed.held[A]
    from opsbox.manager.supervisor import Console
    runner.console = Console()
    runner.console.feed(b"Resume from summary?")
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", box.port, timeout=10)
    cookie = "; ".join(f"{name}={value}" for name, value in browser.cookies.items())
    conn.request("GET", f"/conversations/console?id={A}", headers={"Host": "127.0.0.1", "Cookie": cookie})
    resp = conn.getresponse()
    assert resp.status == 200 and resp.headers["Content-Type"] == "text/event-stream"
    assert resp.fp.readline() == b"event: reset\n"
    assert base64.b64decode(resp.fp.readline().decode()[len("data: "):]) == b"Resume from summary?"
    conn.close()


def test_a_held_conversation_stays_listed_however_old(box) -> None:
    """Opened from Show all, it keeps its row, with its Console and Close, on the usual page."""
    old = "0b6f6a3e-1c2d-4e5f-8a9b-ffffffffffff"
    transcript(box, old, "Old one", when="2026-01-01T00:00:00Z")
    for n in range(web.CONVERSATIONS_SHOWN):
        transcript(box, f"0b6f6a3e-1c2d-4e5f-8a9b-{n:012x}", when=f"2026-11-20T03:{n:02d}:00Z")
    browser = signed_in(box)
    assert old not in [r["id"] for r in browser.ctx()["conversations"]["rows"]]
    assert browser.post("/conversations/open", {"csrf": browser.csrf(), "id": old}).status == 303
    listed = browser.ctx()["conversations"]
    assert [r["id"] for r in listed["rows"]][-1] == old and listed["more"] == 0
    assert listed["rows"][-1]["held"]["state"] == "running"


def test_a_conversation_running_elsewhere_isnt_opened_again(box, monkeypatch) -> None:
    """Running under Remote Control or in a shell already: refused, so two processes never share a transcript."""
    transcript(box, A)
    monkeypatch.setenv("FAKE_AGENTS", json.dumps([{"pid": 62, "sessionId": A}]))
    browser = signed_in(box)
    refused = browser.post("/conversations/open", {"csrf": browser.csrf(), "id": A})
    assert refused.status == 409 and b"already running" in refused.body
    assert box.resumed.opened == []
    monkeypatch.setenv("FAKE_AGENTS_EXIT", "1")
    assert browser.post("/conversations/open", {"csrf": browser.csrf(), "id": A}).status == 303, "can't tell: open"
    assert box.resumed.opened == [A]


def test_signing_the_box_out_suspends_them_and_signing_in_reopens_them(box) -> None:
    """Each is a bridge to the app on the box's sign-in, so signing out stops them all; the list is kept."""
    transcript(box, A)
    browser = signed_in(box)
    browser.post("/conversations/open", {"csrf": browser.csrf(), "id": A})
    assert browser.post("/box/signout", {"csrf": browser.csrf()}).status == 303
    assert box.resumed.calls == ["start", "suspend"], "the first sign-in was the box's too"
    assert sign_in(Browser(box.port)).status == 303
    assert box.resumed.calls == ["start", "suspend", "start"]
