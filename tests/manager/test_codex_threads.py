"""Tests for opsbox.manager.codex_threads, against a fake of Codex's daemon socket."""
from __future__ import annotations

import socket
import time
from pathlib import Path

import pytest
from fake_codex_daemon import FakeDaemon, thread

from opsbox.manager import codex_threads
from opsbox.manager.codex_threads import Threads
from opsbox.manager.keys import Refused

A = "01a23725-8241-7223-a1c4-0eddf6b61851"
B = "01a23725-8241-7223-a1c4-0eddf6b61852"
C = "01a23725-8241-7223-a1c4-0eddf6b61853"
D = "01a23725-8241-7223-a1c4-0eddf6b61854"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / ".codex"


@pytest.fixture
def daemon(home: Path):
    fake = FakeDaemon(home)
    yield fake
    fake.stop()


def test_lists_threads_newest_first_with_names_then_previews(home, daemon) -> None:
    """Named threads show their name, others their first message; subagents, ephemeral and odd ids are left out."""
    daemon.threads = [
        thread(A, name="Fix the alert", preview="the alert fires twice", updated=100, state="idle"),
        thread(B, preview="why is\n  plex slow", updated=300, state="active", cwd=None),
        thread(C, preview="", updated=200, state="somethingNew"),
        thread(D, name="a subagent", parentThreadId=A),
        thread(D, name="ephemeral", ephemeral=True),
        thread("../../etc/passwd", name="not an id"),
        "not a thread",
    ]
    listed = Threads(home).list()
    assert [(t.id, t.title, t.cwd, t.last_active, t.state) for t in listed] == [
        (B, "why is plex slow", None, 300.0, "active"),
        (C, "", "/home/opsbox/workspace", 200.0, "notLoaded"),
        (A, "Fix the alert", "/home/opsbox/workspace", 100.0, "idle"),
    ]
    initialize, initialized, listing = daemon.requests
    assert initialize["method"] == "initialize" and initialized == {"method": "initialized"}
    assert listing["method"] == "thread/list" and listing["params"]["limit"] == codex_threads.LIST_LIMIT
    # Every kind of conversation but subagents': left out, `codex exec`'s wouldn't be listed.
    assert listing["params"]["sourceKinds"] == ["cli", "vscode", "exec", "appServer"]
    # A client masks every frame it sends, or a real server drops the connection.
    assert daemon.unmasked == 0


def test_pings_notifications_daemon_requests_and_fragments(home, daemon) -> None:
    """A ping is answered, and only the reply to our own request is read as the answer."""
    daemon.threads = [thread(A, name="Kept")]
    daemon.chatter = True
    assert [t.title for t in Threads(home).list()] == ["Kept"]
    assert daemon.pongs >= 1


def test_nothing_listed_without_a_daemon(home, tmp_path) -> None:
    """No socket, a file in its place, or a socket nobody listens on: None, not an error."""
    assert Threads(home).list() is None
    link = home / codex_threads.SOCKET
    link.parent.mkdir(parents=True)
    link.write_text("not a socket")
    assert Threads(home).list() is None
    link.unlink()
    stale = socket.socket(socket.AF_UNIX)
    path = Path("/tmp") / f"cxs{time.monotonic_ns()}"
    stale.bind(str(path))
    stale.close()
    link.symlink_to(path)
    try:
        assert Threads(home).list() is None
    finally:
        path.unlink()


@pytest.mark.parametrize("misbehaviour", ["accept_key", "status_line", "error_for", "huge", "big_ping"])
def test_a_daemon_that_answers_wrongly_lists_nothing(home, daemon, monkeypatch, misbehaviour) -> None:
    """A wrong handshake, a refused upgrade, an error reply or an oversized message: None."""
    daemon.threads = [thread(A, name="x")]
    if misbehaviour == "accept_key":
        daemon.accept_key = "d3Jvbmc="
    elif misbehaviour == "big_ping":
        daemon.big_ping = True
    elif misbehaviour == "status_line":
        daemon.status_line = "HTTP/1.1 400 Bad Request"
    elif misbehaviour == "error_for":
        daemon.error_for = {"thread/list"}
    else:
        monkeypatch.setattr(codex_threads, "MAX_MESSAGE", 4096)
        daemon.huge = 5000
    assert Threads(home).list() is None


def test_a_silent_daemon_costs_one_timeout_then_the_cache_answers(home, daemon, monkeypatch) -> None:
    """The page isn't held up by a daemon that never answers, more than once per CACHE_SECONDS."""
    monkeypatch.setattr(codex_threads, "TIMEOUT", 0.3)
    daemon.silent = True
    threads = Threads(home)
    started = time.monotonic()
    assert threads.list() is None
    assert time.monotonic() - started < 2
    assert threads.list() is None
    assert daemon.connections == 1


def test_listings_are_cached_until_an_archive(home, daemon) -> None:
    daemon.threads = [thread(A, name="one"), thread(B, name="two", updated=1)]
    threads = Threads(home)
    assert len(threads.list()) == 2
    assert len(threads.list()) == 2
    assert daemon.connections == 1
    threads.archive(A)
    assert [t.id for t in threads.list()] == [B]
    assert daemon.connections == 3


def test_only_a_listed_thread_is_archived(home, daemon) -> None:
    """An id the daemon never listed never reaches it; a listed one is sent as it was listed."""
    daemon.threads = [thread(A, name="one")]
    threads = Threads(home)
    with pytest.raises(Refused, match="isn't on this box"):
        threads.archive(A)
    assert daemon.connections == 0
    threads.list()
    with pytest.raises(Refused, match="isn't on this box"):
        threads.archive(B)
    threads.archive(A)
    assert daemon.requests[-1] == {"method": "thread/archive", "id": 2, "params": {"threadId": A}}
    # Gone from the list, so a second press can't send it again.
    with pytest.raises(Refused, match="isn't on this box"):
        threads.archive(A)


def test_archive_failures_say_what_to_do(home, daemon) -> None:
    daemon.threads = [thread(A, name="one"), thread(B, name="two")]
    threads = Threads(home)
    threads.list()
    daemon.error_for = {"thread/archive"}
    with pytest.raises(Refused, match="Codex refused that"):
        threads.archive(A)
    daemon.stop()
    with pytest.raises(Refused, match="Codex Remote Control is running"):
        threads.archive(B)


def test_what_a_daemon_says_is_bounded(home, daemon, monkeypatch) -> None:
    """Times past year 9999, folders past MAX_FOLDER, more threads than asked for, and an id twice: none reach the page."""
    monkeypatch.setattr(codex_threads, "LIST_LIMIT", 3)
    daemon.threads = [
        thread(A, name="far future", updated=10**400),
        thread(B, name="past 9999", updated=10**300, cwd="/" + "x" * codex_threads.MAX_FOLDER),
        thread(A, name="the same id again", updated=5),
        thread(C, name="past the limit"),
    ]
    listed = Threads(home).list()
    assert [(t.id, t.title, t.cwd, t.last_active) for t in listed] == [
        (A, "the same id again", "/home/opsbox/workspace", 5.0),
        (B, "past 9999", None, 0.0),
    ]


def test_a_failed_listing_forgets_what_could_be_archived(home, daemon) -> None:
    """An id from an earlier daemon is never sent to whatever answers next."""
    daemon.threads = [thread(A, name="one")]
    threads = Threads(home)
    threads.list()
    daemon.error_for = {"thread/list"}
    threads._cached = None
    assert threads.list() is None
    daemon.error_for = set()
    with pytest.raises(Refused, match="isn't on this box"):
        threads.archive(A)


def test_a_daemon_not_running_yet_is_asked_again_on_the_next_load(home) -> None:
    """Failing at once costs nothing, so it isn't kept: after Start, the next load lists the conversations."""
    threads = Threads(home)
    assert threads.list() is None
    fake = FakeDaemon(home, [thread(A, name="one")])
    try:
        assert [t.id for t in threads.list()] == [A]
    finally:
        fake.stop()


@pytest.mark.parametrize("status, activity", [
    ({"type": "notLoaded"}, None),
    ({"type": "idle"}, "ready"),
    ({"type": "active", "activeFlags": []}, "working"),
    ({"type": "active"}, "working"),
    ({"type": "active", "activeFlags": ["waitingOnApproval"]}, "waiting"),
    ({"type": "active", "activeFlags": ["somethingNew", "waitingOnUserInput"]}, "waiting"),
    ({"type": "active", "activeFlags": ["somethingNew"]}, "working"),
    # Only a list of flags counts: a map's keys aren't flags.
    ({"type": "active", "activeFlags": {"waitingOnApproval": True}}, "working"),
    # Only an active thread waits.
    ({"type": "idle", "activeFlags": ["waitingOnApproval"]}, "ready"),
    ({"type": "systemError"}, "error"),
    ({"type": "somethingNew"}, None),
])
def test_what_each_thread_is_doing(home, daemon, status, activity) -> None:
    """In the words the page uses for Claude Code's sessions: waiting when Codex waits for its person."""
    daemon.threads = [thread(A, status=status)]
    assert [t.activity for t in Threads(home).list()] == [activity]


def test_finds_only_a_thread_codex_lists(home, daemon) -> None:
    daemon.threads = [thread(A, name="Fix the alert"), thread(B, name="Plex")]
    threads = Threads(home)
    assert threads.find(B).title == "Plex"
    assert threads.find(C) is None
    assert threads.find("") is None


def test_finds_nothing_without_a_daemon(home) -> None:
    assert Threads(home).find(A) is None


def test_a_fresh_find_asks_the_daemon_now(home, daemon) -> None:
    """A console is opened only for a daemon that answers now: a listing seconds old says nothing about that."""
    daemon.threads = [thread(A, name="Fix the alert")]
    threads = Threads(home)
    assert threads.find(A) is not None
    daemon.stop()
    assert threads.find(A) is not None
    assert threads.find(A, fresh=True) is None
