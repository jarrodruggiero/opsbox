"""Tests for opsbox.manager.conversations."""
from __future__ import annotations

import datetime
import json
import os
import pathlib
import threading

from opsbox.manager import conversations
from opsbox.manager.conversations import TITLE_LENGTH, Index, short_title

A = "0b6f6a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
B = "1c7a7b4f-2d3e-4f60-9b0c-1d2e3f4a5b6c"


def write(path: pathlib.Path, *entries: object, raw: bytes = b"") -> pathlib.Path:
    """Append *entries* as JSON lines to *path*, then *raw* as it is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as file:
        for entry in entries:
            file.write(json.dumps(entry).encode() + b"\n")
        file.write(raw)
    return path


def user(text, when="2026-11-20T03:04:05Z", **extra) -> dict:
    """A user line."""
    return {"type": "user", "timestamp": when, "cwd": "/home/opsbox/workspace", "message": {"role": "user", "content": text}, **extra}


def test_short_title_collapses_and_cuts() -> None:
    """Whitespace collapse and cut with ellipsis."""
    assert short_title("a\n\n b  c ") == "a b c"
    assert short_title("x" * 100) == "x" * (TITLE_LENGTH - 1) + "…"
    assert len(short_title("x" * 100)) == TITLE_LENGTH
    assert short_title("y" * TITLE_LENGTH) == "y" * TITLE_LENGTH


def test_title_prefers_ai_title_then_last_prompt_then_first_message(tmp_path: pathlib.Path) -> None:
    """Title picks ai-title over last-prompt over first message."""
    projects = tmp_path / "projects"
    folder = projects / "-home-opsbox-workspace"

    # A: ai-title + last-prompt + user message
    write(
        folder / f"{A}.jsonl",
        user("first words"),
        {"type": "ai-title", "aiTitle": "AI name", "sessionId": A},
        {"type": "last-prompt", "lastPrompt": "the prompt", "sessionId": A},
    )

    # B: last-prompt + user message (no ai-title)
    write(
        folder / f"{B}.jsonl",
        user("first words"),
        {"type": "last-prompt", "lastPrompt": "the prompt", "sessionId": B},
    )

    # Third: only user message
    C = "2d8b8c50-3e4f-4071-8c1d-2e3f4a5b6c7d"
    write(
        folder / f"{C}.jsonl",
        user("first words"),
    )

    index = Index(projects)
    convs = index.refresh()
    titles = {c.id: c.title for c in convs}
    assert titles[A] == "AI name"
    assert titles[B] == "the prompt"
    assert titles[C] == "first words"


def test_newest_ai_title_wins(tmp_path: pathlib.Path) -> None:
    """When there are multiple ai-title lines, the last one wins."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    write(
        folder / f"{A}.jsonl",
        user("hello"),
        {"type": "ai-title", "aiTitle": "Old", "sessionId": A},
        {"type": "ai-title", "aiTitle": "New", "sessionId": A},
    )
    convs = Index(projects).refresh()
    assert len(convs) == 1
    assert convs[0].title == "New"


def test_first_message_skips_meta_sidechain_and_blocks(tmp_path: pathlib.Path) -> None:
    """First message skips isMeta, isSidechain, and non-str content."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    write(
        folder / f"{A}.jsonl",
        user("meta", isMeta=True),
        user("side", isSidechain=True),
        user([{"type": "tool_result", "content": "ok"}]),
        user("real one"),
        user("later"),
    )
    convs = Index(projects).refresh()
    assert len(convs) == 1
    assert convs[0].title == "real one"


def test_newest_timestamp_and_cwd_and_start(tmp_path: pathlib.Path) -> None:
    """The largest timestamp is last_active; cwd is the newest line's; started_in the first line's."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    write(
        folder / f"{A}.jsonl",
        user("a", when="2026-11-20T03:00:00Z"),
        {"type": "assistant", "timestamp": "2026-11-20T05:00:00Z", "cwd": "/home/opsbox/workspace/home",
         "message": {"role": "assistant", "content": "done"}},
        user("b", when="2026-11-20T04:00:00Z", cwd="/home/opsbox/workspace/other"),
    )
    convs = Index(projects).refresh()
    assert len(convs) == 1
    c = convs[0]
    assert c.last_active == datetime.datetime(2026, 11, 20, 5, tzinfo=datetime.timezone.utc).timestamp()
    assert c.cwd == "/home/opsbox/workspace/other"
    assert c.started_in == "/home/opsbox/workspace"


def test_no_timestamp_falls_back_to_mtime(tmp_path: pathlib.Path) -> None:
    """When no timestamp exists, st_mtime is used for last_active."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    path = folder / f"{A}.jsonl"
    write(path, {"type": "user", "message": {"role": "user", "content": "hi"}})
    os.utime(path, (1700000000, 1700000000))
    convs = Index(projects).refresh()
    assert len(convs) == 1
    assert convs[0].last_active == 1700000000


def test_newest_first_and_stable_ties(tmp_path: pathlib.Path) -> None:
    """Conversations sorted newest first; ties broken by id ascending."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    write(folder / f"{A}.jsonl", user("a", when="2026-11-20T03:00:00Z"))
    write(folder / f"{B}.jsonl", user("b", when="2026-11-21T03:00:00Z"))
    convs = Index(projects).refresh()
    assert [c.id for c in convs] == [B, A]

    C = "0a000000-0000-4000-8000-000000000000"
    write(folder / f"{C}.jsonl", user("c", when="2026-11-20T03:00:00Z"))
    convs = Index(projects).refresh()
    assert [c.id for c in convs] == [B, C, A]


def test_only_appended_bytes_are_read(tmp_path: pathlib.Path) -> None:
    """Only new bytes are read each refresh; corrupting old data doesn't break things."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    path = folder / f"{A}.jsonl"
    write(path, user("one"))
    index = Index(projects)
    convs = index.refresh()
    assert len(convs) == 1
    assert convs[0].title == "one"

    # Append an ai-title line
    write(path, {"type": "ai-title", "aiTitle": "Named later", "sessionId": A})
    convs = index.refresh()
    assert len(convs) == 1
    assert convs[0].title == "Named later"

    # Overwrite the first byte to corrupt already-read data
    with open(path, "r+b") as f:
        f.seek(0)
        f.write(b"X")

    # Append another ai-title
    write(path, {"type": "ai-title", "aiTitle": "Again", "sessionId": A})
    convs = index.refresh()
    assert len(convs) == 1
    assert convs[0].title == "Again"

    # After the last refresh, offset should be at the end of the file
    assert index._progress[path].offset == path.stat().st_size


def test_partial_line_waits_for_its_newline(tmp_path: pathlib.Path) -> None:
    """A line without its newline yet is read on a later refresh, once it's whole."""
    projects = tmp_path / "projects"
    path = write(projects / "-home" / f"{A}.jsonl", user("one"), raw=b'{"type":"ai-title","aiTitle":"Half')
    index = Index(projects)
    assert [c.title for c in index.refresh()] == ["one"]

    write(path, raw=b'way"}\n')
    assert [c.title for c in index.refresh()] == ["Halfway"]


def test_file_truncated_in_place_is_read_again(tmp_path: pathlib.Path) -> None:
    """The same file cut short and rewritten (same inode) is read from the start."""
    projects = tmp_path / "projects"
    path = write(projects / "-home" / f"{A}.jsonl", user("x"), {"type": "ai-title", "aiTitle": "First"})
    index = Index(projects)
    assert [c.title for c in index.refresh()] == ["First"]
    inode = path.stat().st_ino

    with path.open("wb") as file:
        file.write(json.dumps(user("fresh")).encode() + b"\n")
    assert path.stat().st_ino == inode
    assert [c.title for c in index.refresh()] == ["fresh"]


def test_file_replaced_by_a_longer_one_is_read_again(tmp_path: pathlib.Path) -> None:
    """A different file (new inode) at the same name is read from the start, even when it's longer."""
    projects = tmp_path / "projects"
    path = write(projects / "-home" / f"{A}.jsonl", user("x"), {"type": "ai-title", "aiTitle": "First"})
    index = Index(projects)
    assert [c.title for c in index.refresh()] == ["First"]

    replacement = write(tmp_path / "new.jsonl", user("fresh words that make this file longer than the first"))
    replacement.replace(path)
    assert [c.title for c in index.refresh()] == ["fresh words that make this file longer than the first"]


def test_bad_lines_are_skipped(tmp_path: pathlib.Path) -> None:
    """Invalid JSON and JSON with wrong field types are silently skipped."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    path = folder / f"{A}.jsonl"
    write(path, raw=b"not json\n\xff\xfe\n[1, 2]\n")
    # aiTitle is an int, not a string — should be skipped
    write(path, raw=b'{"type": "ai-title", "aiTitle": 5}\n')
    write(path, user("survivor"))
    convs = Index(projects).refresh()
    assert len(convs) == 1
    assert convs[0].title == "survivor"


def test_what_is_not_listed(tmp_path: pathlib.Path) -> None:
    """Only valid transcripts with messages are listed; symlinks and non-UUID files are excluded."""
    projects = tmp_path / "projects"
    folder = projects / "-home"

    # Transcript with only ai-title, no message — not listed
    write(folder / f"{A}.jsonl", {"type": "ai-title", "aiTitle": "no messages", "sessionId": A})

    # Not a UUID — not listed
    write(folder / "not-a-uuid.jsonl", user("x"))

    # Wrong extension — not listed
    write(folder / f"{B}.txt", user("x"))

    # Deeper nested — not listed (Claude Code keeps subagent transcripts deeper)
    deep_folder = projects / "-x" / f"{A}" / "subagents"
    write(deep_folder / f"{B}.jsonl", user("x"))

    # Symlink — not listed
    target = tmp_path / "elsewhere" / f"{B}.jsonl"
    write(target, user("x"))
    link = projects / "-y" / f"{B}.jsonl"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)

    # A symlinked project folder — not listed
    real = tmp_path / "real-folder"
    write(real / f"{B}.jsonl", user("x"))
    (projects / "-w").symlink_to(real, target_is_directory=True)

    # One good transcript
    good_id = "2d8b8c50-3e4f-4071-8c1d-2e3f4a5b6c7d"
    write(folder / f"{good_id}.jsonl", user("good"))

    convs = Index(projects).refresh()
    ids = [c.id for c in convs]
    assert ids == [good_id]


def test_missing_projects_dir_is_empty() -> None:
    """When the projects directory doesn't exist, refresh returns an empty list."""
    assert Index(pathlib.Path("/nope")).refresh() == []


def test_deleted_transcripts_are_forgotten(tmp_path: pathlib.Path) -> None:
    """When a transcript is deleted, its progress is dropped from the index."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    write(folder / f"{A}.jsonl", user("a"))
    write(folder / f"{B}.jsonl", user("b"))
    index = Index(projects)
    convs = index.refresh()
    assert len(convs) == 2

    # Delete B
    (folder / f"{B}.jsonl").unlink()
    convs = index.refresh()
    assert len(convs) == 1
    assert convs[0].id == A
    assert len(index._progress) == 1


def test_get(tmp_path: pathlib.Path) -> None:
    """get() returns the conversation by id, or None if not found."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    write(folder / f"{A}.jsonl", user("a"))
    index = Index(projects)

    conv = index.get(A)
    assert conv is not None
    assert conv.id == A

    conv = index.get(B)
    assert conv is None


def test_fifo_is_never_opened(tmp_path: pathlib.Path) -> None:
    """A FIFO named like a transcript is left out, and doesn't block the refresh."""
    projects = tmp_path / "projects"
    folder = projects / "-home"
    folder.mkdir(parents=True)
    os.mkfifo(folder / f"{B}.jsonl")
    write(folder / f"{A}.jsonl", user("x"))
    result: list = []
    worker = threading.Thread(target=lambda: result.append(Index(projects).refresh()), daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "refresh blocked on the FIFO"
    assert [c.id for c in result[0]] == [A]


def test_deeply_nested_json_is_skipped(tmp_path: pathlib.Path) -> None:
    """A line nested past Python's recursion limit is a bad line like any other, not a crash."""
    projects = tmp_path / "projects"
    path = write(projects / "-home" / f"{A}.jsonl", raw=b"[" * 100000 + b"]" * 100000 + b"\n")
    write(path, user("survivor"))
    assert [c.title for c in Index(projects).refresh()] == ["survivor"]


def test_half_a_character_never_reaches_the_page(tmp_path: pathlib.Path) -> None:
    """A lone surrogate is valid JSON and can't be encoded: it's replaced, so the page still renders."""
    projects = tmp_path / "projects"
    write(projects / "-home" / f"{A}.jsonl", user("x"), raw=b'{"type": "ai-title", "aiTitle": "cut \\ud83d"}\n')
    title = Index(projects).refresh()[0].title
    title.encode("utf-8")
    assert title == "cut ?"


def test_an_over_long_line_is_skipped_even_across_reads(tmp_path: pathlib.Path, monkeypatch) -> None:
    """Too long to read, a line is passed over to its end, whether that comes now or on a later refresh."""
    monkeypatch.setattr(conversations, "MAX_LINE", 256)
    projects = tmp_path / "projects"
    path = write(projects / "-home" / f"{A}.jsonl", user("one"))
    index = Index(projects)
    assert [c.title for c in index.refresh()] == ["one"]
    write(path, raw=b'{"type": "ai-title", "aiTitle": "' + b"x" * 600)
    assert [c.title for c in index.refresh()] == ["one"]
    assert index._progress[path].offset == path.stat().st_size, "the long line's start is passed over, not read again"
    write(path, raw=b"y" * 300 + b'"}\n')
    write(path, {"type": "ai-title", "aiTitle": "after"})
    assert [c.title for c in index.refresh()] == ["after"]


def test_titles_are_kept_short(tmp_path: pathlib.Path) -> None:
    """Only the cut title is held, not a whole first message, for every transcript on the box."""
    projects = tmp_path / "projects"
    path = write(projects / "-home" / f"{A}.jsonl", user("w " * 50000))
    index = Index(projects)
    index.refresh()
    assert len(index._progress[path].first_message) == TITLE_LENGTH
