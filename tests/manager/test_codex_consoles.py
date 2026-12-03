"""Tests for Codex's consoles, one per browser and conversation, run with a fake codex."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from opsbox.manager.codex_consoles import CodexConsoles
from opsbox.manager.codex_threads import Thread
from opsbox.manager.keys import Refused

A = "01a23725-8241-7223-a1c4-0eddf6b61851"
B = "01a23725-8241-7223-a1c4-0eddf6b61852"


def until(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"never became true within {timeout}s")


def started(console) -> dict:
    """How the fake was started: the line of JSON it prints first."""
    until(lambda: b"}" in console.console.output())
    text = console.console.output().decode()
    return json.loads(text[text.index("{"):text.index("}") + 1])


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Consoles that run the fake codex, with a page setting and an OpenAI key in the env file."""
    binary = tmp_path / "codex"
    binary.write_text(f"#!{sys.executable}\n" + Path(__file__).with_name("fake_codex.py").read_text())
    binary.chmod(0o755)
    env_file = tmp_path / "env"
    env_file.write_text("FROM_THE_PAGE=yes\nOPENAI_API_KEY=from-the-page\n")
    (tmp_path / "work").mkdir()
    monkeypatch.setenv("OPENAI_API_KEY", "from-the-container")
    consoles = CodexConsoles(home=tmp_path / ".codex", workdir=str(tmp_path / "work"), env_file=env_file,
                             binary=str(binary), limit=3)
    yield consoles
    consoles.close_all()


def thread(thread_id: str = A, cwd: str | None = None) -> Thread:
    return Thread(id=thread_id, title="Fix the alert", cwd=cwd, last_active=0.0, state="idle", activity="ready")


def test_it_is_codex_attached_to_the_daemon_in_the_conversations_folder(box, tmp_path) -> None:
    """Codex's own terminal UI, on the daemon's socket, inline, where the conversation began, with the page's settings."""
    folder = tmp_path / "repo"
    folder.mkdir()
    how = started(box.open("me", thread(A, str(folder)), 80, 24))
    assert how["argv"] == ["resume", "--remote", "unix://", "--no-alt-screen", A]
    assert how["cwd"] == str(folder)
    assert how["home"] == str(tmp_path / ".codex")
    assert how["page"] == "yes" and how["term"] == "xterm-256color"
    # The box's ChatGPT sign-in, never an API key from the container or the page.
    assert how["openai"] is None


def test_a_folder_gone_or_unknown_starts_it_in_the_workspace(box, tmp_path) -> None:
    assert started(box.open("me", thread(A, str(tmp_path / "gone")), 80, 24))["cwd"] == str(tmp_path / "work")
    assert started(box.open("me", thread(B, None), 80, 24))["cwd"] == str(tmp_path / "work")


def test_typing_reaches_it_and_its_output_comes_back(box) -> None:
    console = box.open("me", thread(), 80, 24)
    started(console)
    assert console.write(b"hello\r") is True
    until(lambda: b"typed: hello" in console.console.output())


def test_one_per_browser_and_conversation(box) -> None:
    """The same browser and conversation get the one already open; another browser or conversation, its own."""
    mine = box.open("me", thread(A), 80, 24)
    assert box.open("me", thread(A), 100, 30) is mine
    assert box.get("me", A) is mine
    assert box.open("you", thread(A), 80, 24) is not mine
    assert box.open("me", thread(B), 80, 24) is not mine
    assert box.get("you", B) is None


def test_one_that_ended_is_replaced(box, monkeypatch) -> None:
    """Its last output still shows until another is opened, and then a new one starts."""
    monkeypatch.setenv("FAKE_CODEX_RESUME_EXIT", "1")
    first = box.open("me", thread(), 80, 24)
    until(lambda: not first.running())
    assert box.get("me", A) is first
    monkeypatch.delenv("FAKE_CODEX_RESUME_EXIT")
    second = box.open("me", thread(), 80, 24)
    assert second is not first and second.running()


def test_too_many_are_refused_until_one_closes(box) -> None:
    for owner in ("a", "b", "c"):
        box.open(owner, thread(), 80, 24)
    with pytest.raises(Refused, match="Too many Codex consoles"):
        box.open("d", thread(), 80, 24)
    box.close("a", A)
    box.open("d", thread(), 80, 24)


def test_closing_ends_only_what_was_asked(box) -> None:
    """One console; a browser's, when it's signed out; a conversation's, when it's archived; then all."""
    mine_a, mine_b = box.open("me", thread(A), 80, 24), box.open("me", thread(B), 80, 24)
    yours_a = box.open("you", thread(A), 80, 24)
    box.close("me", A)
    until(lambda: not mine_a.running())
    assert box.get("me", A) is None and mine_b.running() and yours_a.running()
    box.close_thread(A)
    until(lambda: not yours_a.running())
    assert box.get("you", A) is None and mine_b.running()
    yours_b = box.open("you", thread(B), 80, 24)
    box.close_owner("me")
    until(lambda: not mine_b.running())
    assert yours_b.running()
    box.close_all()
    until(lambda: not yours_b.running())
    assert box.get("you", B) is None


def test_one_nobody_views_is_closed_after_the_idle_limit(box) -> None:
    """Reopening one loses nothing that matters, so it isn't kept like a shell running a job."""
    box.idle_seconds = 0.2
    viewed, unviewed = box.open("me", thread(A), 80, 24), box.open("me", thread(B), 80, 24)
    viewed.viewer_joined()
    time.sleep(0.4)
    box.reap()
    until(lambda: not unviewed.running())
    assert box.get("me", B) is None
    assert viewed.running() and box.get("me", A) is viewed
    viewed.viewer_left()
