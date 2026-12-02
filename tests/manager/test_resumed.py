"""Tests for opsbox.manager.resumed."""
from __future__ import annotations

import json
import os
import pathlib
import time

import pytest

from opsbox.manager.conversations import Index
from opsbox.manager.resumed import Resumed

A = "0b6f6a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
B = "1c7a7b4f-2d3e-4f60-9b0c-1d2e3f4a5b6c"


def until(predicate, timeout=10):
    """Poll predicate every 0.05 s until True or timeout, then fail."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    raise AssertionError(f"predicate never became True within {timeout}s")


@pytest.fixture
def box(fake_claude, tmp_path, monkeypatch):
    """A signed-in fake claude, a home with a workspace, and a log of what it resumed."""
    pathlib.Path(os.environ["FAKE_CLAUDE_HOME"], "signed-in").write_text("test@example.com")
    log = tmp_path / "claude.log"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    home = tmp_path / "home-opsbox"
    (home / "workspace").mkdir(parents=True)
    env_file = tmp_path / "env"
    env_file.write_text("")
    made = []

    def make() -> Resumed:
        resumed = Resumed(
            state=home / ".config/opsbox/manager", home=home, workdir=str(home / "workspace"),
            index=Index(home / ".claude/projects"), env_file=env_file, claude=str(fake_claude),
        )
        made.append(resumed)
        return resumed

    def transcript(conversation_id: str, cwd: str | None = None) -> None:
        folder = home / ".claude/projects/-home-opsbox-workspace"
        folder.mkdir(parents=True, exist_ok=True)
        line = {"type": "user", "timestamp": "2026-11-20T03:04:05Z", "message": {"role": "user", "content": "hi"}}
        if cwd is not None:
            line["cwd"] = cwd
        (folder / f"{conversation_id}.jsonl").write_text(json.dumps(line) + "\n")

    def resumes() -> list[str]:
        return log.read_text().splitlines() if log.exists() else []

    yield type("Box", (), {"home": home, "make": staticmethod(make), "transcript": staticmethod(transcript),
                           "resumes": staticmethod(resumes), "saved": home / ".config/opsbox/manager/conversations.json"})
    for resumed in made:
        resumed.stop_all()


def test_open_resumes_it_with_remote_control_and_saves_it(box):
    """Opening runs `claude --resume <id> --remote-control` once and records the id."""
    box.transcript(A)
    resumed = box.make()
    resumed.open(resumed.index.get(A))
    resumed.open(resumed.index.get(A))
    until(lambda: box.resumes())
    time.sleep(0.3)
    assert box.resumes() == [f"resume {A} {box.home / 'workspace'}"]
    assert json.loads(box.saved.read_text()) == {"open": [A]}
    assert resumed.status()[A]["state"] == "running"


def test_a_new_manager_opens_what_was_open(box):
    """After a restart, start() opens every conversation that was open, and only those."""
    box.transcript(A)
    box.transcript(B)
    first = box.make()
    first.open(first.index.get(A))
    until(lambda: len(box.resumes()) == 1)
    first.stop_all()
    assert json.loads(box.saved.read_text()) == {"open": [A]}

    second = box.make()
    second.start()
    until(lambda: len(box.resumes()) == 2)
    assert box.resumes()[1].startswith(f"resume {A} ")
    assert list(second.status()) == [A]


def test_a_saved_conversation_without_a_transcript_is_dropped(box):
    """An id whose transcript is gone is never run, and leaves the list."""
    box.transcript(A)
    box.saved.parent.mkdir(parents=True)
    box.saved.write_text(json.dumps({"open": [A, B, "not-an-id", 5]}))
    resumed = box.make()
    resumed.start()
    until(lambda: box.resumes())
    time.sleep(0.3)
    assert [line.split()[1] for line in box.resumes()] == [A]
    assert json.loads(box.saved.read_text()) == {"open": [A]}


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"open": "x"}'])
def test_an_unreadable_list_opens_nothing(box, content):
    """A damaged file is an empty list, not a crash."""
    box.saved.parent.mkdir(parents=True)
    box.saved.write_text(content)
    box.make().start()
    time.sleep(0.3)
    assert box.resumes() == []


def test_close_stops_it_and_forgets_it(box):
    """Closing ends the process and takes the id off the list, so a restart doesn't reopen it."""
    box.transcript(A)
    resumed = box.make()
    runner = resumed.open(resumed.index.get(A))
    until(lambda: runner.status()["pid"] is not None)
    pid = runner.status()["pid"]
    assert resumed.close(A)
    until(lambda: not _alive(pid))
    assert json.loads(box.saved.read_text()) == {"open": []}
    assert resumed.status() == {}
    assert not resumed.close(A)


def test_a_clean_exit_is_the_person_ending_it(box, monkeypatch):
    """Exit status 0 (/exit in the app) ends it for good: not restarted, not reopened."""
    monkeypatch.setenv("FAKE_RESUME_EXIT", "0")
    box.transcript(A)
    resumed = box.make()
    resumed.open(resumed.index.get(A))
    until(lambda: resumed.status() == {})
    assert json.loads(box.saved.read_text()) == {"open": []}
    time.sleep(0.5)
    assert len(box.resumes()) == 1


def test_a_crash_is_restarted(box, monkeypatch):
    """Any other exit status starts it again, and it stays on the list."""
    monkeypatch.setenv("FAKE_RESUME_EXIT", "3")
    box.transcript(A)
    resumed = box.make()
    resumed.open(resumed.index.get(A)).backoff_start = 0.1
    until(lambda: len(box.resumes()) >= 2)
    assert A in resumed.status()
    assert json.loads(box.saved.read_text()) == {"open": [A]}


def test_resumes_where_it_began_inside_home(box):
    """It runs in the folder the conversation began in, when that's a folder in the box's home."""
    folder = box.home / "workspace/repo"
    folder.mkdir()
    box.transcript(A, cwd=str(folder))
    resumed = box.make()
    resumed.open(resumed.index.get(A))
    until(lambda: box.resumes())
    assert box.resumes() == [f"resume {A} {folder}"]


@pytest.mark.parametrize("where", ["outside", "missing", "link", "relative"])
def test_anywhere_else_resumes_in_the_workspace(box, tmp_path, where):
    """A folder outside home, gone, a link out of home, or relative: the workspace instead."""
    outside = tmp_path / "outside"
    outside.mkdir()
    link = box.home / "workspace/link"
    link.symlink_to(outside, target_is_directory=True)
    cwd = {"outside": str(outside), "missing": str(box.home / "workspace/gone"), "link": str(link), "relative": "workspace"}[where]
    box.transcript(A, cwd=cwd)
    resumed = box.make()
    resumed.open(resumed.index.get(A))
    until(lambda: box.resumes())
    assert box.resumes() == [f"resume {A} {box.home / 'workspace'}"]


def _alive(pid: int) -> bool:
    """Whether *pid* is still running (not a zombie)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        return "Z" not in pathlib.Path(f"/proc/{pid}/stat").read_text().split()[2]
    except OSError:
        return True
