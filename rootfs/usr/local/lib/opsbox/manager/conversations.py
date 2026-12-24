"""List the box's past Claude Code conversations for the manager page.

Claude Code keeps each conversation as a transcript,
~/.claude/projects/<folder>/<conversation id>.jsonl: one JSON object per line,
only ever appended to. The format is Claude Code's own and undocumented, so
every field read here is optional, and a line that isn't what's expected is
skipped rather than trusted.

Transcripts grow to megabytes and the page asks every few seconds, so the
index remembers how far it read each file and reads only what was added.
Nothing here writes a transcript. What leaves this module is a conversation's
title, its folders, its time and the person's last prompt, each cut to one
short line: never what Claude said, and never a whole prompt.
"""
from __future__ import annotations

import json
import os
import re
import stat
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


# A conversation's id: the transcript's file name, without .jsonl.
CONVERSATION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

# How long a title the page shows, in characters, before it's cut with an ellipsis.
TITLE_LENGTH = 80

# The longest line read. Longer is a big tool result, with nothing in it the
# index wants, and reading it would hold it all in memory.
MAX_LINE = 4 * 1048576


@dataclass(frozen=True)
class Conversation:
    """One past conversation, as the page lists it."""

    id: str
    title: str
    # The person's most recent prompt, when it isn't already the title.
    last_prompt: str | None
    cwd: str | None
    started_in: str | None
    last_active: float
    # When it began: 0.0 when its transcript doesn't say.
    started: float = 0.0


@dataclass
class _Progress:
    """How far one transcript has been read, and what was found in it so far."""

    inode: int
    offset: int = 0
    custom_title: str | None = None
    ai_title: str | None = None
    last_prompt: str | None = None
    first_prompt: str | None = None
    first_command: str | None = None
    newest_prompt: str | None = None
    first_cwd: str | None = None
    cwd: str | None = None
    first: float | None = None
    newest: float | None = None
    has_messages: bool = False
    skipping: bool = False


def short_title(text: str) -> str:
    """*text* on one line, cut to TITLE_LENGTH characters with an ellipsis."""
    # Valid JSON can hold half a character (a lone surrogate), which no page can be encoded with.
    text = text.encode("utf-8", "replace").decode("utf-8")
    result = re.sub(r"\s+", " ", text).strip()
    if len(result) > TITLE_LENGTH:
        return result[: TITLE_LENGTH - 1].rstrip() + "\u2026"
    return result


# What Claude Code wraps around a prompt as context, rather than anything the
# person typed: the file open in their editor, a selection, a reminder, a
# command's output. Removed, with what they hold, before a prompt becomes a title.
_ADDED = ("ide_opened_file", "ide_selection", "system-reminder", "local-command-stdout",
          "local-command-stderr", "local-command-caveat", "command-message", "bash-input",
          "bash-stdout", "bash-stderr", "task-notification", "user-memory-input")
# Found tag by tag in one pass, not with a pattern that runs to each tag's end:
# a prompt can be a paste with thousands of tags never closed, and that pattern
# took seconds for each.
_ADDED_TAG = re.compile(r"<(/?)(" + "|".join(_ADDED) + r")>")
# The app's markers around a paste. What's between them is the person's, so
# only the markers go. Their attribute is short; the bound keeps this linear.
_PASTE_MARKER = re.compile(r"</?pasted_content\b[^<>]{0,200}>")
# A slash command typed as plain text, as the app sends one: "/model", not "/Users/me".
_TYPED_COMMAND = re.compile(r"/[a-z][a-z0-9:_-]*(?:\s|$)")

# How much of one message is looked at for a title: a prompt can paste in a whole log.
PROMPT_SCAN = 256 * 1024


def _without_added(text: str) -> str:
    """*text* without what Claude Code wrapped around it. A wrapper left open (cut short, or past what's read) runs to the end."""
    kept: list[str] = []
    inside = None
    start = 0
    for tag in _ADDED_TAG.finditer(text):
        closing, name = tag.group(1), tag.group(2)
        if inside is None:
            kept.append(text[start:tag.start()])
            start = tag.end()
            if not closing:
                inside = name
        elif closing and name == inside:
            inside = None
            start = tag.end()
    if inside is None:
        kept.append(text[start:])
    return "".join(kept)


def _between(text: str, opening: str, closing: str) -> str | None:
    """What's between the first *opening* and the *closing* after it, or None."""
    begin = text.find(opening)
    if begin < 0:
        return None
    end = text.find(closing, begin + len(opening))
    return text[begin + len(opening):end] if end >= 0 else None


def _prompt(content: object) -> tuple[str, bool] | None:
    """What the person typed in one message, and whether it was a slash command; None if it holds no prompt.

    Content is either text or a list of blocks. A list with a tool result in it
    is Claude's tool coming back, not the person; an image on its own has no words.
    """
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        if any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content):
            return None
        text = "\n".join(
            block["text"] for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        )
    else:
        return None
    text = text[:PROMPT_SCAN]
    # Only a message that is a command, not one that mentions the tag.
    if (text.lstrip().startswith(("<command-name>", "<command-message>"))
            and (name := _between(text, "<command-name>", "</command-name>")) is not None):
        command = short_title(f"{name} {_between(text, '<command-args>', '</command-args>') or ''}")
        return (command, True) if command else None
    text = short_title(_PASTE_MARKER.sub("", _without_added(text)))
    # Claude Code's own notes, written as if the person had typed them.
    if not text or text.startswith(("Caveat:", "[Request interrupted")):
        return None
    return text, bool(_TYPED_COMMAND.match(text))


def _timestamp(value: object) -> float | None:
    """An ISO 8601 timestamp as seconds since the epoch, or None if it isn't one."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _apply(progress: _Progress, entry: object) -> None:
    """Fold one transcript line, already parsed, into *progress*."""
    if not isinstance(entry, dict):
        return
    kind = entry.get("type")

    # The folder it was last working in: lines come in order, so the last wins.
    cwd_val = entry.get("cwd")
    if isinstance(cwd_val, str) and cwd_val:
        progress.cwd = cwd_val
        # Where it began, which is the folder Claude Code files it under.
        if progress.first_cwd is None:
            progress.first_cwd = cwd_val

    # The largest, not the last, so a line written out of order can't make a
    # conversation look older than it is.
    ts = _timestamp(entry.get("timestamp"))
    if ts is not None:
        # The first, not the smallest, so that it never changes once it's known.
        if progress.first is None:
            progress.first = ts
        if progress.newest is None or ts > progress.newest:
            progress.newest = ts

    # A name the person gave it, with /rename or in the app: the newest wins.
    if kind == "custom-title":
        title_val = entry.get("customTitle")
        # An empty one is a name taken away, as Claude Code reads it.
        if isinstance(title_val, str):
            progress.custom_title = short_title(title_val) or None

    # Claude renames a conversation as it goes on: the newest name wins.
    if kind == "ai-title":
        title_val = entry.get("aiTitle")
        if isinstance(title_val, str) and title_val:
            progress.ai_title = short_title(title_val)

    if kind == "last-prompt":
        prompt_val = entry.get("lastPrompt")
        if isinstance(prompt_val, str) and (found := _prompt(prompt_val)) and not found[1]:
            progress.last_prompt = found[0]

    # A transcript with no messages at all was never a conversation.
    if kind in ("user", "assistant"):
        progress.has_messages = True

    # What the person typed: not Claude Code's own messages (isMeta), a
    # subagent's (isSidechain), or a tool result.
    # A compaction's summary is written as a user message too.
    if (kind == "user" and entry.get("isSidechain") is not True and entry.get("isMeta") is not True
            and entry.get("isCompactSummary") is not True):
        msg = entry.get("message")
        found = _prompt(msg.get("content")) if isinstance(msg, dict) else None
        if found is not None:
            text, command = found
            if command:
                progress.first_command = progress.first_command or text
            else:
                progress.first_prompt = progress.first_prompt or text
                progress.newest_prompt = text


def _title(progress: _Progress) -> str:
    """The best title the transcript offers, or nothing.

    In order: the person's own name for it, Claude's, then the first thing they
    asked, which says what it's about better than the last ("yes, go ahead").
    Conversations the app starts through Remote Control have no title from
    Claude here: the app keeps those on Anthropic's servers.
    """
    for source in (progress.custom_title, progress.ai_title, progress.first_prompt,
                   progress.last_prompt, progress.first_command):
        if source:
            return source
    return ""


def _last_prompt(progress: _Progress, title: str) -> str | None:
    """The person's most recent prompt, unless the title already says it."""
    last = progress.newest_prompt or progress.last_prompt
    return last if last and last != title else None


class Index:
    """Every conversation under one projects directory, newest first.

    Safe to call from several threads: one refresh runs at a time.
    """

    def __init__(self, projects: Path) -> None:
        self.projects = projects
        self._progress: dict[Path, _Progress] = {}
        self._lock = threading.Lock()

    def refresh(self) -> list[Conversation]:
        """Read what was added to each transcript since the last call, and list the conversations."""
        with self._lock:
            conversations = []
            found = self._transcripts()
            for path in found:
                conversation = self._read(path)
                if conversation is not None:
                    conversations.append(conversation)
            # Deleted transcripts, so this never grows for ever.
            for path in self._progress.keys() - set(found):
                del self._progress[path]
            # By id as well, so conversations active in the same second keep their order.
            conversations.sort(key=lambda c: (-c.last_active, c.id))
            return conversations

    def _transcripts(self) -> list[Path]:
        """Every transcript directly inside a project folder.

        Two levels and no further: Claude Code keeps subagents' transcripts deeper
        down, and they aren't conversations of their own.
        """
        found: list[Path] = []
        try:
            folders = list(self.projects.iterdir())
        except OSError:
            return found
        for folder in folders:
            if folder.is_symlink() or not folder.is_dir():
                continue
            try:
                found.extend(p for p in folder.iterdir() if p.suffix == ".jsonl" and CONVERSATION_ID.fullmatch(p.stem))
            except OSError:
                continue
        return found

    def _read(self, path: Path) -> Conversation | None:
        """Read what was added to one transcript; its conversation, or None to leave it out."""
        try:
            info = os.lstat(path)
        except OSError:
            info = None
        # Only a plain file is ever opened: a FIFO would block, and a symlink
        # could point anywhere, /dev/zero included.
        if info is None or not stat.S_ISREG(info.st_mode):
            self._progress.pop(path, None)
            return None
        progress = self._progress.get(path)
        # A different file, or the same one cut short, is read from the start.
        if progress is None or progress.inode != info.st_ino or info.st_size < progress.offset:
            progress = _Progress(inode=info.st_ino)
        if info.st_size > progress.offset and not self._read_more(path, progress):
            self._progress.pop(path, None)
            return None
        self._progress[path] = progress
        if not progress.has_messages:
            return None
        title = _title(progress)
        return Conversation(
            id=path.stem,
            title=title,
            last_prompt=_last_prompt(progress, title),
            cwd=progress.cwd,
            started_in=progress.first_cwd,
            last_active=progress.newest if progress.newest is not None else info.st_mtime,
            started=progress.first or 0.0,
        )

    def _read_more(self, path: Path, progress: _Progress) -> bool:
        """Fold the complete lines after *progress*'s offset into it; False if the file can't be read."""
        try:
            # Non-blocking and checked again once open, in case something other
            # than a plain file took the name since the lstat.
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return False
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return False
            file.seek(progress.offset)
            # Line by line, so a long transcript is never in memory whole.
            while line := file.readline(MAX_LINE):
                if not line.endswith(b"\n"):
                    # Still being written: read it next time. Unless it's too
                    # long to read, which is skipped to its end, now or later.
                    if not progress.skipping and len(line) < MAX_LINE:
                        break
                    progress.offset += len(line)
                    progress.skipping = True
                    continue
                progress.offset += len(line)
                if progress.skipping:
                    progress.skipping = False
                    continue
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    # RecursionError: JSON nested a thousand deep.
                    continue
                _apply(progress, entry)
        return True

    def get(self, conversation_id: str) -> Conversation | None:
        """The conversation with this id, as of a fresh refresh, or None."""
        for conv in self.refresh():
            if conv.id == conversation_id:
                return conv
        return None
