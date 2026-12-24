"""Tests for opsbox.manager.served."""
from __future__ import annotations

import json
import os
import pathlib
import threading
import time

import pytest

from opsbox.manager import served
from opsbox.manager.served import WINDOW, Live, Served, live, project_folder, reconnects, serving, to_reopen

A = "0b6f6a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
B = "1c7a7b4f-2d3e-4f60-9b0c-1d2e3f4a5b6c"
C = "2d8b8c50-3e4f-4071-8c1d-2e3f4a5b6c7d"
RC_PID = 31
# Which process is whose child: A and B are Remote Control's sessions, C is
# one the manager holds open (its parent is the manager), 99 is gone.
PARENTS = {62: RC_PID, 63: RC_PID, 70: 7}


class StubRC:
    def __init__(self, state="running", pid=RC_PID, started_at=0.0):
        self.state, self.pid, self.started_at = state, pid, started_at

    def status(self) -> dict:
        return {"state": self.state, "pid": self.pid, "started_at": self.started_at}


def agents(monkeypatch, entries) -> None:
    monkeypatch.setenv("FAKE_AGENTS", json.dumps(entries))


LISTED = [
    {"pid": 62, "sessionId": A, "cwd": "/home/opsbox/workspace", "kind": "interactive", "status": "idle"},
    {"pid": 63, "sessionId": B, "kind": "interactive", "status": "busy"},
    {"pid": 70, "sessionId": C, "kind": "interactive", "status": "idle"},
    {"pid": 99, "sessionId": A.replace("0b", "0c", 1)},
    {"pid": 62, "sessionId": "cse_not-a-transcript"},
    {"pid": "62", "sessionId": C},
    "junk",
]


def test_project_folder_is_named_as_claude_code_names_it(tmp_path) -> None:
    assert project_folder(tmp_path, "/home/opsbox/workspace") == tmp_path / "-home-opsbox-workspace"
    assert project_folder(tmp_path, "/home/opsbox/my.repo_x") == tmp_path / "-home-opsbox-my-repo-x"


@pytest.mark.parametrize(("age", "expected"), [(None, False), (60, True), (WINDOW - 60, True), (WINDOW + 60, False)])
def test_reconnects_only_with_a_pointer_younger_than_the_window(tmp_path, age, expected) -> None:
    """No pointer, or one past four hours, means Remote Control starts without its sessions."""
    now = 1_800_000_000.0
    if age is not None:
        pointer = project_folder(tmp_path, "/home/opsbox/workspace") / "bridge-pointer.json"
        pointer.parent.mkdir(parents=True)
        pointer.write_text("{}")
        os.utime(pointer, (now - age, now - age))
    assert reconnects(tmp_path, "/home/opsbox/workspace", now=now) is expected


def test_serving_lists_remote_control_s_own_children(fake_claude, monkeypatch) -> None:
    """Only conversations whose process is Remote Control's child, by transcript id, once each."""
    agents(monkeypatch, LISTED)
    assert serving(RC_PID, parent_of=PARENTS.get) == [A, B]


@pytest.mark.parametrize("trouble", ["exit", "not json", "nested", "not a list", "no claude"])
def test_serving_says_when_it_cant_tell(fake_claude, monkeypatch, trouble) -> None:
    """None, never an empty list, when claude fails or says something unexpected."""
    if trouble == "exit":
        monkeypatch.setenv("FAKE_AGENTS_EXIT", "1")
    elif trouble == "not json":
        monkeypatch.setenv("FAKE_AGENTS", "Error: something")
    elif trouble == "nested":
        monkeypatch.setenv("FAKE_AGENTS", "[" * 100000 + "]" * 100000)
    elif trouble == "not a list":
        monkeypatch.setenv("FAKE_AGENTS", '{"pid": 62}')
    else:
        monkeypatch.setattr(served.claude_cli, "CLAUDE", "/nonexistent/claude")
    assert serving(RC_PID, parent_of=PARENTS.get) is None


def test_live_says_where_each_one_runs(fake_claude, monkeypatch) -> None:
    """Remote Control's children and the manager's are in the app; anything else running is in a shell."""
    parents = {**PARENTS, 64: os.getpid(), 70: 7}
    d = C.replace("2d", "3e", 1)
    agents(monkeypatch, [{"pid": 62, "sessionId": A}, {"pid": 64, "sessionId": B}, {"pid": 70, "sessionId": C}, {"pid": 99, "sessionId": d}])
    # The last one's process has gone since claude listed it: it isn't running, Remote Control down or not.
    assert Live(parent_of=parents.get).where(RC_PID) == {A: "app", B: "app", C: "shell"}
    assert Live(parent_of=parents.get).where(None) == {A: "shell", B: "app", C: "shell"}


@pytest.mark.parametrize("order", [(62, 70), (70, 62)])
def test_live_says_the_app_for_one_running_in_both(fake_claude, monkeypatch, order) -> None:
    agents(monkeypatch, [{"pid": pid, "sessionId": A} for pid in order])
    assert Live(parent_of=PARENTS.get).where(RC_PID) == {A: "app"}


def test_live_reuses_an_answer_for_a_while_unless_asked_for_a_fresh_one(fake_claude, monkeypatch) -> None:
    """Every browser polls every few seconds, and a page being opened has to be right."""
    agents(monkeypatch, [])
    running = Live(parent_of=PARENTS.get, keep=1000)
    assert running.where(RC_PID) == {}
    agents(monkeypatch, [{"pid": 62, "sessionId": A}])
    assert running.where(RC_PID) == {}, "the kept answer"
    assert running.where(RC_PID, fresh=True) == {A: "app"}
    assert running.where(RC_PID) == {A: "app"}, "and the fresh one is kept"
    agents(monkeypatch, [])
    running.keep = 0
    assert running.where(RC_PID) == {}, "too old to reuse"


def test_live_keeps_the_last_answer_when_it_cant_tell(fake_claude, monkeypatch) -> None:
    """One failed check doesn't move every running conversation to the past ones, nor is it retried at once."""
    agents(monkeypatch, [{"pid": 62, "sessionId": A}])
    running = Live(parent_of=PARENTS.get, keep=1000)
    assert running.where(RC_PID) == {A: "app"}
    monkeypatch.setenv("FAKE_AGENTS_EXIT", "1")
    assert running.where(RC_PID, fresh=True) == {A: "app"}
    # But not for ever: one that has ended since could never be opened again.
    running.forget = 0
    assert running.where(RC_PID, fresh=True) == {}
    # Never told at all: nothing is known to run, and the failure is kept like an answer.
    never = Live(parent_of=PARENTS.get, keep=1000)
    assert never.where(RC_PID) == {}
    monkeypatch.delenv("FAKE_AGENTS_EXIT")
    assert never.where(RC_PID) == {}


def test_live_asks_once_at_a_time_and_a_poll_never_waits_for_another_s_check(monkeypatch) -> None:
    """With claude hanging, pages opened together share a check rather than queue for one each, and polls go on."""
    began, release, checks = threading.Event(), threading.Event(), []

    def slow(_claude, _timeout):
        checks.append(1)
        began.set()
        assert release.wait(10)
        return [(62, A)]
    monkeypatch.setattr(served, "_running", lambda _claude, _timeout: [(63, B)])
    running = Live(parent_of=PARENTS.get, keep=0)
    assert running.where(RC_PID) == {B: "app"}
    monkeypatch.setattr(served, "_running", slow)
    answers = []
    first = threading.Thread(target=lambda: answers.append(running.where(RC_PID, fresh=True)))
    first.start()
    assert began.wait(10)
    # Due, as nothing is kept, but someone else is asking: the last answer, at once.
    assert running.where(RC_PID) == {B: "app"}
    # Opened after that check began, so it may have missed what they're after: one more, for all of them.
    others = [threading.Thread(target=lambda: answers.append(running.where(RC_PID, fresh=True))) for _ in range(5)]
    for other in others:
        other.start()
    time.sleep(0.3)
    release.set()
    for thread in (first, *others):
        thread.join(10)
    assert answers == [{A: "app"}] * 6 and len(checks) == 2


def test_live_gives_up_on_a_claude_that_hangs(monkeypatch) -> None:
    """The page waits for this, so it's a short wait, and the caller's own."""
    waits = []

    def hang(*_args, timeout, **_kwargs):
        waits.append(timeout)
        raise served.subprocess.TimeoutExpired("claude", timeout)
    monkeypatch.setattr(served.subprocess, "run", hang)
    assert Live().where(RC_PID) == {}
    assert waits == [served.LIVE_TIMEOUT] and served.LIVE_TIMEOUT <= 10


def test_parent_reads_proc_or_says_none() -> None:
    assert served.parent(2**22 + 12345) is None
    if pathlib.Path("/proc/self/stat").exists():
        assert served.parent(os.getpid()) == os.getppid()


def test_record_notes_what_is_served(fake_claude, monkeypatch, tmp_path) -> None:
    agents(monkeypatch, LISTED)
    note = Served(tmp_path / "served.json", StubRC(), parent_of=PARENTS.get, settle=0)
    assert note.record(now=5000.0)
    assert json.loads((tmp_path / "served.json").read_text()) == {"at": 5000.0, "open": [A, B]}
    assert note.last() == [A, B]


@pytest.mark.parametrize("why", ["stopped", "signed-out", "asking", "no pid", "just started", "cant tell"])
def test_record_keeps_the_last_note_when_it_cant_tell(fake_claude, monkeypatch, tmp_path, why) -> None:
    """Remote Control down, just started, or claude failing: the last note stands, never an empty one."""
    path = tmp_path / "served.json"
    path.write_text(json.dumps({"at": 1.0, "open": [A]}))
    agents(monkeypatch, [])
    rc = StubRC(started_at=1000.0)
    if why in ("stopped", "signed-out", "asking"):
        rc.state = why
    elif why == "no pid":
        rc.pid = None
    elif why == "cant tell":
        monkeypatch.setenv("FAKE_AGENTS_EXIT", "1")
    now = 1000.0 + (60 if why == "just started" else 5000)
    assert not Served(path, rc, parent_of=PARENTS.get, settle=900).record(now=now)
    assert json.loads(path.read_text())["open"] == [A]


def test_after_settling_an_empty_list_is_a_real_answer(fake_claude, monkeypatch, tmp_path) -> None:
    """Remote Control serving nothing, well after it started, is noted as nothing."""
    path = tmp_path / "served.json"
    path.write_text(json.dumps({"at": 1.0, "open": [A]}))
    agents(monkeypatch, [])
    assert Served(path, StubRC(started_at=1000.0), parent_of=PARENTS.get, settle=900).record(now=1000.0 + 901)
    assert json.loads(path.read_text())["open"] == []


@pytest.mark.parametrize("content", ["", "not json", "[" * 100000, "[]", '{"open": "x"}', json.dumps({"open": [A, "nope", 5]})])
def test_last_reads_only_well_formed_ids(tmp_path, content) -> None:
    path = tmp_path / "served.json"
    path.write_text(content)
    assert Served(path, StubRC()).last() == ([A] if "nope" in content else [])


def test_the_loop_keeps_noting(fake_claude, monkeypatch, tmp_path) -> None:
    agents(monkeypatch, LISTED)
    note = Served(tmp_path / "served.json", StubRC(), parent_of=PARENTS.get, settle=0, every=0.05)
    note.start()
    try:
        deadline = time.monotonic() + 10
        while not (tmp_path / "served.json").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert note.last() == [A, B]
    finally:
        note.stop()


@pytest.mark.parametrize(("age", "reopened"), [(None, [A, B]), (60, []), (WINDOW + 60, [A, B])])
def test_a_start_reopens_the_note_only_when_remote_control_wont(tmp_path, age, reopened) -> None:
    """A fresh pointer: Remote Control brings them back, so nothing. None, or a stale one: the last note."""
    now = 1_800_000_000.0
    path = tmp_path / "served.json"
    path.write_text(json.dumps({"at": 1.0, "open": [A, B]}))
    projects = tmp_path / "projects"
    if age is not None:
        pointer = project_folder(projects, "/home/opsbox/workspace") / "bridge-pointer.json"
        pointer.parent.mkdir(parents=True)
        pointer.write_text("{}")
        os.utime(pointer, (now - age, now - age))
    assert to_reopen(Served(path, StubRC()), projects, "/home/opsbox/workspace", now=now) == reopened


def test_an_answer_across_a_restart_is_thrown_away(fake_claude, monkeypatch, tmp_path) -> None:
    """Remote Control restarted while claude was asked: its children went with it, so [] isn't an answer."""
    path = tmp_path / "served.json"
    path.write_text(json.dumps({"at": 1.0, "open": [A]}))
    agents(monkeypatch, [])
    rc = StubRC(started_at=1000.0)
    calls = []

    def status():
        calls.append(1)
        return {"state": "running", "pid": RC_PID if len(calls) == 1 else 77, "started_at": 1000.0}

    rc.status = status
    assert not Served(path, rc, parent_of=PARENTS.get, settle=900).record(now=9000.0)
    assert json.loads(path.read_text())["open"] == [A]


def test_clear_notes_nothing(tmp_path) -> None:
    path = tmp_path / "served.json"
    path.write_text(json.dumps({"at": 1.0, "open": [A, B]}))
    note = Served(path, StubRC())
    note.clear(now=5.0)
    assert json.loads(path.read_text()) == {"at": 5.0, "open": []}
    assert note.last() == []


def test_the_loop_outlives_a_failed_write(fake_claude, monkeypatch, tmp_path) -> None:
    """A full volume once doesn't end the noting for good."""
    agents(monkeypatch, LISTED)
    failures = []
    real = served._write_private

    def flaky(path, data):
        if not failures:
            failures.append(1)
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(served, "_write_private", flaky)
    note = Served(tmp_path / "served.json", StubRC(), parent_of=PARENTS.get, settle=0, every=0.05)
    note.start()
    try:
        deadline = time.monotonic() + 10
        while not (tmp_path / "served.json").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert failures and note.last() == [A, B]
    finally:
        note.stop()


def test_live_lists_every_running_conversation(fake_claude, monkeypatch) -> None:
    """Remote Control's, the manager's and a shell's alike; None when it can't tell."""
    agents(monkeypatch, LISTED)
    assert live() == {A, B, C, A.replace("0b", "0c", 1)}
    monkeypatch.setenv("FAKE_AGENTS_EXIT", "1")
    assert live() is None
