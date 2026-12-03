"""Tests for opsbox.manager.resumed."""
from __future__ import annotations

import json
import os
import pathlib
import threading
import time

import pytest

from opsbox.manager.conversations import Index
from opsbox.manager.resumed import MAX_SESSION_FILE, Resumed, activity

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


HI = {"type": "user", "timestamp": "2026-11-20T03:04:05Z", "message": {"role": "user", "content": "hi"}}


def _renamed(title: str) -> dict:
    return {"type": "custom-title", "customTitle": title, "sessionId": A}


@pytest.mark.parametrize(("entries", "name"), [
    ([HI], "hi"),
    # The person's own name wins, as on the page.
    ([HI, _renamed("Unraid provider")], "Unraid provider"),
    # Still one argument, never an option of its own.
    ([HI, _renamed("--help me")], "--help me"),
    # Nothing that can't be printed: a NUL would stop claude starting, an escape reaches the console.
    ([HI, _renamed("a\x00b\x1b[31mc")], "ab[31mc"),
    ([HI, _renamed("\x07")], None),
    # A direction override goes too; a private-use character, which Claude Code keeps, stays.
    ([HI, _renamed("\u202ex\ue000")], "x\ue000"),
    # What's left once they're gone is trimmed: no name that starts with a space.
    ([HI, _renamed("\x07 x")], "x"),
    # Untitled: the app names it.
    ([{"type": "assistant", "timestamp": "2026-11-20T03:04:05Z", "message": {"role": "assistant", "content": "x"}}],
     None),
])
def test_it_is_named_in_the_app_after_its_title(box, tmp_path, monkeypatch, entries, name):
    """The app session takes the page's title, so a reopened conversation isn't named after its newest prompt."""
    names = tmp_path / "names"
    monkeypatch.setenv("FAKE_CLAUDE_NAMES", str(names))
    folder = box.home / ".claude/projects/-home-opsbox-workspace"
    folder.mkdir(parents=True)
    (folder / f"{A}.jsonl").write_text("".join(json.dumps(entry) + "\n" for entry in entries))
    resumed = box.make()
    resumed.open(resumed.index.get(A))
    until(lambda: names.exists() and names.read_text())
    assert [json.loads(line) for line in names.read_text().splitlines()] == [name]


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


def test_a_restart_is_not_the_person_ending_it(box, monkeypatch):
    """Even when SIGTERM makes it exit 0, a Restart starts it again and keeps it held."""
    monkeypatch.setenv("FAKE_RESUME_TERM_EXIT", "0")
    box.transcript(A)
    resumed = box.make()
    runner = resumed.open(resumed.index.get(A))
    until(lambda: len(box.resumes()) == 1)
    until(lambda: runner.status()["pid"] is not None)
    assert runner.restart()
    until(lambda: len(box.resumes()) == 2)
    assert resumed.runner(A) is runner
    assert json.loads(box.saved.read_text()) == {"open": [A]}


def test_an_ended_conversation_closes_its_console_and_opens_afresh(box, monkeypatch):
    """After /exit its console ends for any viewer, and Open starts a new one rather than handing back the old."""
    monkeypatch.setenv("FAKE_RESUME_EXIT", "0")
    box.transcript(A)
    resumed = box.make()
    first = resumed.open(resumed.index.get(A))
    until(lambda: resumed.status() == {})
    assert first.console.closed
    second = resumed.open(resumed.index.get(A))
    assert second is not first
    until(lambda: len(box.resumes()) == 2)


def test_a_late_end_leaves_a_newer_runner_alone(box):
    """on_end is bound to its own runner: one that ended after a Close and a new Open drops nothing."""
    box.transcript(A)
    resumed = box.make()
    old = resumed.open(resumed.index.get(A))
    resumed.close(A)
    new = resumed.open(resumed.index.get(A))
    old.on_end()
    assert resumed.runner(A) is new
    assert json.loads(box.saved.read_text()) == {"open": [A]}


def test_a_failed_save_leaves_nothing_half_open(box, monkeypatch):
    """If the list can't be written, Open fails and nothing is held or started."""
    box.transcript(A)
    resumed = box.make()
    conversation = resumed.index.get(A)

    def full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("opsbox.manager.resumed._write_private", full)
    with pytest.raises(OSError):
        resumed.open(conversation)
    assert resumed.status() == {}
    time.sleep(0.3)
    assert box.resumes() == []


def test_its_output_is_never_taken_for_a_question(box, monkeypatch):
    """A conversation's text can end in "(y/n)"; that's never offered as a Yes or No."""
    monkeypatch.setenv("FAKE_RESUME_SAYS", "Shall I delete the volume? (y/n) ")
    box.transcript(A)
    resumed = box.make()
    runner = resumed.open(resumed.index.get(A))
    until(lambda: b"(y/n)" in runner.console.output())
    time.sleep(0.3)
    assert runner.status()["question"] is None and runner.status()["state"] == "running"


def test_suspend_stops_them_keeps_the_list_and_start_brings_them_back(box):
    """Signing the box out stops every one; signing in opens the same ones again, once each."""
    box.transcript(A)
    resumed = box.make()
    runner = resumed.open(resumed.index.get(A))
    until(lambda: len(box.resumes()) == 1)
    pid = runner.status()["pid"]
    resumed.suspend()
    until(lambda: not _alive(pid))
    assert resumed.status() == {} and runner.console.closed
    assert json.loads(box.saved.read_text()) == {"open": [A]}
    resumed.start()
    resumed.start()
    until(lambda: len(box.resumes()) == 2)
    time.sleep(0.3)
    assert len(box.resumes()) == 2, "a second start leaves the held one alone"


def test_home_itself_and_unusable_names_resume_in_the_workspace(box):
    """Home is never a working folder (no trust is kept there), and a name that can't be a path falls back."""
    for cwd in (str(box.home), "/home/opsbox/\ud83d"):
        box.transcript(A, cwd=cwd)
        resumed = box.make()
        assert resumed._folder(resumed.index.get(A)) == str(box.home / "workspace")


def test_open_replaces_one_that_has_stopped_but_not_yet_gone(box):
    """Between its process ending and on_end running, Open starts a new one rather than handing back the dead one."""
    box.transcript(A)
    resumed = box.make()
    old = resumed.open(resumed.index.get(A))
    until(lambda: len(box.resumes()) == 1)
    old.stop()
    new = resumed.open(resumed.index.get(A))
    assert new is not old and resumed.runner(A) is new
    until(lambda: len(box.resumes()) == 2)


@pytest.mark.parametrize(("status", "shown"), [
    ("busy", "working"), ("idle", "ready"), ("waiting", "waiting"), ("shell", "shell"),
    # One this code doesn't know, from a newer Claude Code: nothing, rather than a guess.
    ("thinking", None), (["busy"], None), (None, None),
])
def test_activity_is_what_claude_code_says(tmp_path, status, shown):
    """busy, idle, waiting and shell, from the process's own file; anything else isn't told."""
    (tmp_path / "42.json").write_text(json.dumps({"pid": 42, "status": status}))
    assert activity(tmp_path, 42) == shown


@pytest.mark.parametrize("content", [None, "not json", "[]", '"busy"', "[" * 60000])
def test_activity_of_a_missing_or_damaged_file_is_not_told(tmp_path, content):
    if content is not None:
        (tmp_path / "42.json").write_text(content)
    assert activity(tmp_path, 42) is None


def test_activity_never_waits_on_a_pipe_or_follows_a_link(tmp_path):
    """Something else at the file's name says nothing, and can't hang the page that asks."""
    os.mkfifo(tmp_path / "42.json")
    answer = []
    reader = threading.Thread(target=lambda: answer.append(activity(tmp_path, 42)), daemon=True)
    reader.start()
    reader.join(timeout=5)
    assert answer == [None]
    (tmp_path / "real.json").write_text('{"status": "busy"}')
    (tmp_path / "43.json").symlink_to(tmp_path / "real.json")
    assert activity(tmp_path, 43) is None


def test_activity_reads_no_huge_file(tmp_path):
    """A file far bigger than a session's isn't read through, whatever it holds."""
    padding = " " * MAX_SESSION_FILE
    (tmp_path / "42.json").write_text('{"status": "busy"}' + padding)
    assert activity(tmp_path, 42) is None
    (tmp_path / "42.json").write_text('{"status": "busy"}')
    assert activity(tmp_path, 42) == "working"


def test_activity_needs_a_process(tmp_path):
    (tmp_path / "None.json").write_text('{"status": "busy"}')
    assert activity(tmp_path, None) is None


def test_status_says_what_each_held_session_is_doing(box, monkeypatch):
    """By the file its own process keeps, under the box's home."""
    sessions = box.home / ".claude/sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setenv("FAKE_SESSIONS_DIR", str(sessions))
    monkeypatch.setenv("FAKE_SESSION_STATUS", "busy")
    box.transcript(A)
    resumed = box.make()
    resumed.open(resumed.index.get(A))
    until(lambda: resumed.status()[A]["activity"] == "working")
    # Another process's file, a stale one say, says nothing about this one.
    pid = resumed.status()[A]["pid"]
    (sessions / f"{pid}.json").rename(sessions / f"{pid + 1}.json")
    assert resumed.status()[A]["activity"] is None


def test_a_session_waiting_to_restart_is_doing_nothing(box, monkeypatch):
    """The crashed process's file stays behind, still saying busy, and its pid is still reported: neither counts."""
    sessions = box.home / ".claude/sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setenv("FAKE_SESSIONS_DIR", str(sessions))
    monkeypatch.setenv("FAKE_SESSION_STATUS", "busy")
    monkeypatch.setenv("FAKE_RESUME_EXIT", "3")
    box.transcript(A)
    resumed = box.make()
    resumed.open(resumed.index.get(A)).backoff_start = 60
    until(lambda: resumed.status()[A]["state"] == "backing-off")
    pid = resumed.status()[A]["pid"]
    assert (sessions / f"{pid}.json").is_file()
    assert resumed.status()[A]["activity"] is None
