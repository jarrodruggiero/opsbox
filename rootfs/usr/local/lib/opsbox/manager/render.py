"""Build the manager's one HTML page from a context dict.

The page is plain HTML forms, which work without JavaScript; manager.js adds the
terminals, keeps the state current without reloading, and asks before anything
destructive. The Content-Security-Policy allows no inline script or style, so
there are no style= or on…= attributes here.

The house rules, from Stocktake: one line at a control and nothing for what
people already understand; every action is a button; one primary per form,
danger for what destroys something, and a confirm that says what survives;
status always has a word and a symbol, never colour alone.

Every value from the context goes through e(). Without a session the page says
nothing about the box beyond whether it's signed in. It never shows a hidden
setting's value or a file's contents.
"""
from __future__ import annotations

import hashlib
import html
import json
import time

from .supervisor import STATE_LABELS, detail_line

# The mark: an isometric cube on the suite's 24 grid, stroked at 2 with round
# joins, and exactly one element in the accent, as Stocktake's and the rest are.
MARK_PATHS = (
    '<path d="M3.77 7.25v9.5L12 21.5l8.23-4.75v-9.5"/><path d="M12 12v9.5"/>'
    '<path class="top" d="M12 2.5l8.23 4.75L12 12 3.77 7.25z"/>'
)
MARK = (
    '<svg class="mark" viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round"'
    f' stroke-linejoin="round" aria-hidden="true">{MARK_PATHS}</svg>'
)

# Which of Remote Control's buttons make sense in each state. manager.js applies
# the same list as the state changes.
ACTION_STATES = {
    "start": ("stopped",),
    "stop": ("starting", "running", "asking", "backing-off", "signed-out"),
    "restart": ("starting", "running", "asking", "backing-off"),
}


def e(value: object) -> str:
    """Escape a value for HTML text or a quoted attribute."""
    return html.escape(str(value), quote=True)


def browser_name(user_agent: str) -> str:
    """A User-Agent as a person would say it: "Chrome on Windows"."""
    for token, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")):
        if token in user_agent:
            browser = name
            break
    else:
        browser = "A browser"
    for token, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("Mac OS X", "macOS"), ("Linux", "Linux")):
        if token in user_agent:
            return f"{browser} on {name}"
    return browser


def size_text(size: int) -> str:
    """A file's size for a person to read."""
    if size < 1024:
        return f"{size} B"
    if size < 1048576:
        return f"{size / 1024:.1f} KB"
    return f"{size / 1048576:.1f} MB"


def date_text(when: float) -> str:
    """A date for a person to read: 6 Nov 2026."""
    local = time.localtime(when)
    return f"{local.tm_mday} {time.strftime('%b %Y', local)}"


def _field(value: str, name: str = "csrf") -> str:
    """A hidden form field."""
    return f'<input type="hidden" name="{e(name)}" value="{e(value)}">'


def when_text(when: float) -> str:
    """A date and time for a person to read: 6 Nov 2026, 13:05."""
    return f"{date_text(when)}, {time.strftime('%H:%M', time.localtime(when))}"


def conversation_status(state: str) -> tuple[str, str]:
    """A held conversation's state as a symbol and a word: running means it's in the app."""
    if state == "running":
        return "\u25cf", "In the app"
    return STATE_LABELS.get(state, ("?", "Unknown"))


# Conversations running that the page doesn't hold, by where they run.
ELSEWHERE = {"app": ("\u25cf", "In the app"), "shell": ("\u25cf", "In a shell")}


def _form(ctx: dict, action: str, label: str, *, css: str = "secondary", confirm: str | None = None,
          fields: dict[str, str] | None = None, fetch: bool = False, attrs: str = "") -> str:
    """A form that's only a button: every action on the page that takes no typing."""
    extra = "".join(_field(value, name) for name, value in (fields or {}).items())
    asks = f' data-confirm="{e(confirm)}"' if confirm else ""
    live = " data-fetch" if fetch else ""
    return (
        f'<form method="post" action="{e(action)}"{asks}{live}{attrs}>{_field(ctx["csrf"])}{extra}'
        f'<button class="{css}">{e(label)}</button></form>'
    )


def _status(rc: dict) -> str:
    """Remote Control's state as a symbol and a word."""
    state = rc.get("state", "")
    symbol, word = STATE_LABELS.get(state, ("?", "Unknown"))
    return (
        f'<span id="rc-status" class="status state-{e(state)}">'
        f'<span class="symbol" aria-hidden="true">{symbol}</span><span class="word">{e(word)}</span></span>'
    )


def _topbar(ctx: dict) -> str:
    """The bar along the top: the name, Remote Control's state and who the box is signed in as."""
    email = ctx["box"].get("email")
    who = f'<span class="who">{e(email)}</span>' if email else ""
    mode = ctx.get("mode", "claude")
    active = ctx["codex_rc"] if mode == "codex" else ctx["rc"]
    return (
        f'<header class="topbar"><a class="brand" href="/">{MARK}<span>opsbox</span></a>'
        f'<span class="spacer"></span>{who}{_status(active)}</header>'
    )


def _notices(ctx: dict) -> str:
    """What the last action did, or why it was refused."""
    parts = ['<div id="notice" class="notice" role="status" hidden></div>']
    if ctx.get("flash"):
        parts = [f'<div id="notice" class="notice" role="status" data-fades>{e(ctx["flash"])}</div>']
    if ctx.get("error"):
        parts.append(f'<div class="notice bad" role="alert">{e(ctx["error"])}</div>')
    return "".join(parts)


def _signin(ctx: dict) -> str:
    """Start, finish or cancel signing in to Claude: the whole page without a session."""
    login = ctx["login"]
    box = ctx["box"]
    token = ctx["presession"]
    heading = "<h1>Sign in to Claude</h1>" if not ctx["session"] else "<h2>Sign in to Claude</h2>"
    parts = [f'<section class="panel signin">{heading}']
    if login["active"] and login["mine"]:
        url = login.get("url") or ""
        if url.startswith(("https://claude.com/", "https://claude.ai/")):
            opener = f'<a class="button secondary" href="{e(url)}" target="_blank" rel="noopener noreferrer">Open claude.ai</a>'
        else:
            opener = '<p class="notice bad" role="alert">Claude gave an unexpected sign-in link. Cancel and try again.</p>'
        parts.append(
            f'<ol class="steps"><li>{opener}</li><li>'
            f'<form method="post" action="/signin/code" id="code-form">{_field(token)}'
            '<label for="code">Code from claude.ai</label>'
            '<input id="code" name="code" autocomplete="one-time-code" spellcheck="false" autocapitalize="none" required autofocus>'
            '<div class="formactions"><button class="primary">Finish signing in</button></div></form></li></ol>'
            f'<form method="post" action="/signin/cancel" class="aside">{_field(token)}<button class="text">Cancel</button></form>'
        )
    elif login["active"]:
        parts.append(
            '<p class="sub">Another browser is signing in. Starting here cancels it.</p>'
            f'<form method="post" action="/signin/start">{_field(token)}<div class="formactions"><button class="primary">Sign in here</button></div></form>'
        )
    else:
        line = "Sign in with the Claude account this box uses." if box.get("loggedIn") or box.get("owned") else "Sign in to set up this box."
        parts.append(
            f'<p class="sub">{line}</p>'
            f'<form method="post" action="/signin/start">{_field(token)}<div class="formactions"><button class="primary">Sign in to Claude</button></div></form>'
        )
    parts.append("</section>")
    return "".join(parts)


def _setup(ctx: dict) -> str:
    if ctx["setup_step"] == "welcome":
        return (
            '<div class="setup-welcome"><a class="button primary" href="/setup">Get started</a></div>'
        )
    options = "".join(
        f'<label class="provider"><input type="radio" name="mode" value="{mode}" required><span>{label}</span></label>'
        for mode, label in (("claude", "Claude Code"), ("codex", "Codex"), ("both", "Claude Code and Codex"))
    )
    return (
        '<section class="panel signin"><h1>Choose how to use opsbox</h1>'
        f'<form method="post" action="/setup/choose">{_field(ctx["presession"])}'
        f'<fieldset class="providers" aria-label="Remote session providers">{options}</fieldset>'
        '<div class="formactions spread"><a class="button secondary" href="/">Back</a>'
        '<button class="primary">Continue</button></div>'
        '</form></section>'
    )


def _codex_signin(ctx: dict) -> str:
    """Show device-code setup and the current browser's challenge."""
    login = ctx.get("codex_login", {})
    form_ctx = {"csrf": ctx["presession"]}
    heading = "h2" if ctx["session"] else "h1"
    parts = [f'<section class="panel signin"><{heading}>Sign in to Codex</{heading}>']
    if login.get("first_setup"):
        parts.append('<p class="sub">In ChatGPT under Settings → Security, turn on device code sign-in for Codex.</p>')
    if prompt := login.get("prompt"):
        url, code = prompt
        # The server validates the destination before creating the prompt.
        parts.append(
            '<ol class="steps"><li><div class="device-step"><p>Open OpenAI and enter this code when asked.</p>'
            f'<a class="button secondary" href="{e(url)}" target="_blank" rel="noopener noreferrer">Open OpenAI</a>'
            f'<div class="device-code-row"><code class="device-code">{e(code)}</code>'
            f'<button class="secondary small" type="button" data-copy="{e(code)}">Copy</button></div></div></li>'
            '<li>Return here after you’ve signed in.</li></ol>'
            '<div class="formactions">'
            f'{_form(form_ctx, "/signin/codex/cancel", "Cancel", css="secondary")}'
            f'{_form(form_ctx, "/signin/codex/finish", "Finish signing in", css="primary")}</div>'
        )
    else:
        if ctx.get("mode") == "both":
            parts.append('<p class="sub">Sign in to Codex first, then Claude Code.</p>')
        parts.append(
            f'<div class="formactions">{_form(form_ctx, "/signin/codex/start", "Sign in with ChatGPT", css="primary")}</div>'
        )
    parts.append("</section>")
    return "".join(parts)


def _sign_in_page(ctx: dict) -> str:
    mode = ctx.get("mode", "claude")
    if mode is None:
        return _setup(ctx)
    if mode == "codex" or (mode == "both" and not ctx["codex_login"]["proved"]):
        return _codex_signin(ctx)
    return _signin(ctx)


# The shell's tab: a terminal, as it has no state to show.
SHELL_ICON = (
    '<svg class="tabicon" viewBox="0 0 16 16" aria-hidden="true" focusable="false" fill="none"'
    ' stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M3.5 2.5h9a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-9a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2zM4.5 6.5 6.5 8l-2 1.5M8 10h3.5"/></svg>'
)


def _console(ctx: dict) -> str:
    """The configured provider consoles and the session's shell."""
    mode = ctx.get("mode", "claude")
    providers = []
    if mode in ("claude", "both"):
        providers.append(("rc", "Claude Code", ctx["rc"]))
    if mode in ("codex", "both"):
        providers.append(("codex", "Codex", ctx["codex_rc"]))
    panels = [*providers, ("shell", "Shell", {})]
    tabs, actions, panes = [], [], []
    for index, (name, label, data) in enumerate(panels):
        selected = "false" if index else "true"
        hidden = " hidden" if index else ""
        if name == "shell":
            mark, named = SHELL_ICON, ""
        else:
            # Remote Control's state, as the conversations' tabs show theirs.
            state = data.get("state", "")
            symbol, word = STATE_LABELS.get(state, ("?", "Unknown"))
            mark = f'<span class="activity remote-{e(state)}" aria-hidden="true">{symbol}</span>'
            named = f' title="{label} \u2014 {e(word)}" aria-label="{label}, {e(word)}"'
        tabs.append(
            f'<button type="button" role="tab" class="tab" id="tab-{name}" data-tab="{name}"'
            f' aria-selected="{selected}" aria-controls="pane-{name}"{named}>{mark}<span class="label">{label}</span></button>'
        )
        panes.append(
            f'<div class="terminal" id="pane-{name}" role="tabpanel" aria-labelledby="tab-{name}"{hidden}></div>'
        )
        if name == "shell":
            controls = '<button type="button" class="secondary" id="shell-restart">Restart</button>'
        else:
            controls = _remote_actions(ctx, name, data)
        actions.append(f'<div class="actions" id="{name}-actions" data-actions="{name}"{hidden}>{controls}</div>')
    question = _question(ctx) if mode in ("claude", "both") else ""
    first, _, data = panels[0]
    detail = detail_line(data) if first == "rc" else ""
    pairing = (
        '<div class="callout" id="pair-result" hidden><p id="pair-message" role="status"></p>'
        '<button type="button" class="secondary small" id="pair-dismiss">Dismiss</button></div>'
        if mode in ("codex", "both") else ""
    )
    # A phone can't select a terminal's text or reach its paste menu, so these
    # do it through a box of plain text. Paste is for the tabs that take typing.
    # Shown by the script, which they need.
    tools = (
        '<div class="termtools" hidden><button type="button" class="secondary small" id="term-paste">Paste</button>'
        '<button type="button" class="secondary small" id="term-copy">Copy</button></div>'
    )
    dialogs = (
        '<dialog id="paste-dialog" aria-labelledby="paste-title">'
        '<h2 id="paste-title"><label for="paste-text">Paste into the console</label></h2>'
        '<textarea id="paste-text" rows="6" spellcheck="false" autocapitalize="off" autocomplete="off"></textarea>'
        '<form method="dialog" class="formactions"><button class="secondary" value="cancel">Cancel</button>'
        '<button class="primary" id="paste-ok" value="ok">Paste</button></form></dialog>'
        '<dialog id="copy-dialog" aria-labelledby="copy-title">'
        '<h2 id="copy-title"><label for="copy-text">Copy from the console</label></h2>'
        '<textarea id="copy-text" rows="12" readonly spellcheck="false"></textarea>'
        '<form method="dialog" class="formactions"><button class="secondary" value="close">Close</button>'
        '<button type="button" class="primary" id="copy-all">Copy all</button></form></dialog>'
    )
    return (
        '<section class="panel" id="console"><div class="panelhead"><div class="headgroup"><h2>Console</h2>'
        f'<div class="tabs" role="tablist" aria-label="Console">{"".join(tabs)}</div>'
        f'<p class="sub" id="rc-detail">{e(detail)}</p></div>{"".join(actions)}</div>'
        f'{question}{pairing}<div class="termframe">{"".join(panes)}'
        f'</div>{tools}<noscript><p class="sub">The console needs JavaScript.</p></noscript>{dialogs}</section>'
    )


def _remote_actions(ctx: dict, provider: str, rc: dict) -> str:
    state = rc.get("state", "")
    actions = []
    for name, label, css in (("start", "Start", "primary"), ("stop", "Stop", "secondary"), ("restart", "Restart", "secondary")):
        states = ACTION_STATES[name]
        hidden = "" if state in states else " hidden"
        actions.append(_form(ctx, f"/{provider}/{name}", label, css=css, fetch=True, attrs=f' data-show="{" ".join(states)}"{hidden}'))
    if provider == "codex":
        hidden = "" if state == "running" else " hidden"
        actions.insert(0, f'<button type="button" class="secondary" id="codex-pair" data-show="running"{hidden}>Pair device</button>')
    return "".join(actions)


def _question(ctx: dict) -> str:
    question = ctx["rc"].get("question")
    return (
        f'<div class="callout" id="rc-question"{"" if question else " hidden"}>'
        f'<p id="rc-question-text">{e(question or "")}</p><div class="actions">'
        f'{_form(ctx, "/rc/answer", "Yes", css="primary", fetch=True, fields={"answer": "yes", "question": question or ""})}'
        f'{_form(ctx, "/rc/answer", "No", fetch=True, fields={"answer": "no", "question": question or ""})}'
        '</div></div>'
    )


# A Codex conversation's state, when it isn't at rest on disk: the class its
# status takes, its symbol and its word. Never colour alone.
CODEX_THREAD_STATES = {
    "idle": ("running", "\u25cf", "Open"),
    "active": ("running", "\u25cf", "Working"),
    "systemError": ("backing-off", "!", "Error"),
}


def _conversation_main(row: dict) -> str:
    """What a conversation is, where and when, and the person's last prompt if there's one."""
    # No time at all, rather than 1 Jan 1970, for one Codex couldn't give.
    when = when_text(row["last_active"]) if row["last_active"] else ""
    meta = " · ".join(part for part in (row["folder"], when) if part)
    name = e(row["title"]) if row["title"] else '<span class="untitled">Untitled</span>'
    last = f'<div class="rowmeta lastprompt">Last: {e(row["last_prompt"])}</div>' if row.get("last_prompt") else ""
    return f'<div class="rowmain"><div class="rowname">{name}</div><div class="rowmeta">{e(meta)}</div>{last}</div>'


def _named(row: dict) -> str:
    """A conversation in a question about it, so that a press on the wrong row shows."""
    return f"\u201c{row['title']}\u201d" if row["title"] else "this untitled conversation"


def _conversation_row(ctx: dict, row: dict) -> str:
    """One of Claude's conversations, and opening or closing it."""
    fields = {"id": row["id"]}
    held = row["held"]
    if held is None and row.get("elsewhere") in ELSEWHERE:
        # Nothing to press: it's already running, and closing it is for where it was started.
        symbol, word = ELSEWHERE[row["elsewhere"]]
        status = (f'<span class="status state-running"><span class="symbol" aria-hidden="true">{symbol}</span>'
                  f'<span class="word">{e(word)}</span></span>')
        actions = ""
    elif held is None:
        status = ""
        actions = _form(ctx, "/conversations/open", "Open", css="primary small", fields=fields)
    else:
        symbol, word = conversation_status(held["state"])
        status = (
            f'<span class="status state-{e(held["state"])}" data-conversation-status>'
            f'<span class="symbol" aria-hidden="true">{symbol}</span><span class="word">{e(word)}</span></span>'
        )
        actions = (
            f'<button type="button" class="secondary small" data-console="{e(row["id"])}">Console</button>'
            + _form(ctx, "/conversations/close", "Close", css="secondary small", fields=fields,
                    confirm=f"Close {_named(row)}? It leaves the Claude app, and its transcript is kept.")
        )
    return (
        f'<li class="row conversation" data-conversation="{e(row["id"])}">{_conversation_main(row)}'
        f'<div class="actions">{status}{actions}</div></li>'
    )


def _codex_conversation_row(ctx: dict, row: dict) -> str:
    """One of Codex's conversations: its console, and archiving it."""
    status = ""
    if row["state"] in CODEX_THREAD_STATES:
        state, symbol, word = CODEX_THREAD_STATES[row["state"]]
        status = (f'<span class="status state-{state}"><span class="symbol" aria-hidden="true">{symbol}</span>'
                  f'<span class="word">{e(word)}</span></span>')
    # Any of them: Codex's console opens one at rest too, in Codex Remote Control.
    console = f'<button type="button" class="secondary small" data-codex-console="{e(row["id"])}">Console</button>'
    archive = _form(ctx, "/codex/conversations/archive", "Archive", css="secondary small", fields={"id": row["id"]},
                    confirm=f"Archive {_named(row)}? It leaves this list, and Codex keeps it in its archive.")
    return (
        f'<li class="row conversation" data-codex-conversation="{e(row["id"])}">{_conversation_main(row)}'
        f'<div class="actions">{status}{console}{archive}</div></li>'
    )


def _conversation_lists(listed: dict, row, is_open, ctx: dict, *, none_open: str) -> str:
    """Open conversations, then the rest behind Show past conversations."""
    open_rows = "".join(row(ctx, r) for r in listed["rows"] if is_open(r))
    past_rows = [r for r in listed["rows"] if not is_open(r)]
    if not open_rows and not past_rows:
        return '<p class="empty">No conversations yet.</p>'
    listing = f'<ul class="rows">{open_rows}</ul>' if open_rows else f'<p class="empty">{none_open}</p>'
    if not past_rows and not listed["more"]:
        return listing
    more = (
        f'<p class="more"><a href="/?conversations=all#conversations">Show all ({listed["more"]} more)</a></p>'
        if listed["more"] else ""
    )
    return (
        f'{listing}<details class="past"{" open" if ctx.get("conversations_all") else ""}><summary>Show past conversations ({len(past_rows) + listed["more"]})</summary>'
        + (f'<ul class="rows">{"".join(row(ctx, r) for r in past_rows)}</ul>' if past_rows else "")
        + f'{more}</details>'
    )


def _conversation_panes(ctx: dict) -> list[tuple[str, str, str]]:
    """Each provider's conversations, open ones first, as (name, tab label, HTML)."""
    mode = ctx.get("mode", "claude")
    panes = []
    if mode in ("claude", "both"):
        panes.append(("claude", "Claude Code", (
            '<p class="sub">Open ones are running now, in the Claude app or in a shell.</p>'
            + _conversation_lists(ctx["conversations"], _conversation_row,
                                  lambda r: r["held"] is not None or r.get("elsewhere") in ELSEWHERE, ctx,
                                  none_open="None open. Open a past one to carry on in the Claude app.")
        )))
    if mode in ("codex", "both"):
        listed = ctx.get("codex_conversations")
        panes.append(("codex", "Codex", (
            '<p class="sub">Open ones are loaded in Codex Remote Control.</p>'
            + (_conversation_lists(listed, _codex_conversation_row, lambda r: r["state"] != "notLoaded", ctx,
                                   none_open="None open.")
               if listed is not None else
               # Marked, so the page keeps Codex's console tabs for when they're listed again.
               '<p class="empty" data-codex-unlisted>Codex\u2019s conversations show here while Codex Remote Control is running.</p>')
        )))
    return panes


def conversations_version(ctx: dict) -> str:
    """A name for what the conversations box shows now: it changes when, and only when, that does.

    /api/status carries it, so an open page knows to fetch the box again.
    """
    return hashlib.sha256(json.dumps(_conversation_panes(ctx)).encode()).hexdigest()[:16]


def _conversations(ctx: dict) -> str:
    """Each provider's conversations on its own tab.

    Open here, for a page with no script; manager.js folds it away.
    """
    panes = _conversation_panes(ctx)
    tabs = ""
    if len(panes) > 1:
        tabs = '<div class="tabs" role="tablist" aria-label="Conversations">' + "".join(
            f'<button type="button" role="tab" class="tab" id="conversations-tab-{name}" data-conversations-tab="{name}"'
            f' aria-selected="{"false" if n else "true"}" aria-controls="conversations-{name}">{label}</button>'
            for n, (name, label, _) in enumerate(panes)
        ) + "</div>"
    bodies = "".join(
        f'<div id="conversations-{name}"'
        + (f' role="tabpanel" aria-labelledby="conversations-tab-{name}"{" hidden" if n else ""}' if tabs else "")
        + f">{body}</div>"
        for n, (name, _, body) in enumerate(panes)
    )
    return (
        f'<section class="panel" id="conversations" data-version="{conversations_version(ctx)}"><div class="panelhead"><div class="headgroup">'
        '<h2><button type="button" class="disclosure" id="conversations-toggle" aria-expanded="true"'
        ' aria-controls="conversations-body">Manage active conversations</button></h2>'
        f'{tabs}</div></div><div id="conversations-body">{bodies}</div></section>'
    )


def _files(ctx: dict) -> str:
    """The files uploaded to the box, and the form to upload more.

    The file control and the path are all a page with no script needs. The two
    buttons are manager.js's: a browser's dialog picks files or a folder, never both.
    """
    rows = "".join(
        f'<li class="row"><div class="rowmain"><div class="rowname">{e(f["path"])}</div>'
        f'<div class="rowmeta">{e(size_text(f["size"]))} · {e(date_text(f["uploaded"]))}</div></div>'
        f'<div class="actions"><button type="button" class="secondary small" data-replace="{e(f["path"])}">Replace</button>'
        f'{_form(ctx, "/files/remove", "Remove", css="danger small", fields={"path": f["path"]}, confirm=f"Remove {f["path"]}? The other files are kept.")}'
        "</div></li>"
        for f in ctx["files"]
    )
    listing = f'<ul class="rows">{rows}</ul>' if rows else '<p class="empty">No files yet.</p>'
    return (
        '<section class="panel" id="files"><div class="panelhead"><h2>Upload files</h2></div>'
        f'{listing}<form class="stacked" id="upload-form" method="post" action="/files" enctype="multipart/form-data" '
        f'data-max-file="{ctx["max_file_size_bytes"]}">{_field(ctx["csrf"])}'
        '<div class="field"><label for="file-input">File</label><input id="file-input" type="file" name="file" required>'
        '<div class="pickers" id="file-pickers" hidden><button type="button" class="secondary" id="choose-files">Choose files</button>'
        '<button type="button" class="secondary" id="choose-folder">Choose folder</button>'
        '<span class="picked" id="file-picked">Nothing chosen</span></div></div>'
        '<div class="field"><label for="file-path" id="path-label">Path on the box</label>'
        '<input id="file-path" name="path" placeholder="~/.kube/config" spellcheck="false" autocapitalize="none" autocomplete="off" required></div>'
        '<p class="notice" id="upload-result" role="status" hidden></p>'
        '<div class="formactions"><button class="primary">Upload</button></div></form></section>'
    )


def _environment(ctx: dict) -> str:
    """The settings Remote Control and shells start with, and the form to set one."""
    rows = "".join(
        f'<li class="row"><div class="rowmain"><div class="rowname">{e(row["name"])}</div>'
        + (
            '<div class="rowmeta">Hidden</div>' if row["hidden"]
            else f'<div class="rowmeta value">{e(row["value"])}</div>'
        )
        + (f'<div class="rowmeta refused"><span aria-hidden="true">!</span> Not applied. {e(row["refused"])}</div>'
           if row.get("refused") else "")
        + f'</div><div class="actions">{_form(ctx, "/env/remove", "Remove", css="danger small", fields={"name": row["name"]}, confirm=f"Remove {row["name"]}? The other settings are kept.")}'
        "</div></li>"
        for row in ctx["env"]
    )
    listing = f'<ul class="rows">{rows}</ul>' if rows else '<p class="empty">No settings yet.</p>'
    return (
        '<section class="panel" id="environment"><div class="panelhead"><div><h2>Environment</h2>'
        '<p class="sub">Restart the console that needs the new settings.</p></div></div>'
        f'{listing}<form class="stacked" method="post" action="/env" id="env-form">{_field(ctx["csrf"])}'
        '<div class="fieldrow"><div class="field"><label for="env-name">Name</label>'
        '<input id="env-name" name="name" placeholder="DOCKER_HOST" spellcheck="false" autocapitalize="none" autocomplete="off" required></div>'
        '<div class="field"><label for="env-value">Value</label>'
        '<input id="env-value" name="value" spellcheck="false" autocapitalize="none" autocomplete="off" required></div></div>'
        '<div class="formactions spread"><label class="check"><input id="env-hidden" type="checkbox" name="hidden" value="1"> Hide the value</label>'
        '<button class="primary">Save</button></div></form></section>'
    )


def _ssh(ctx: dict) -> str:
    """The box's SSH key: generate it here, and copy its public half to where it's needed."""
    ssh = ctx["ssh"]
    if not ssh.get("set"):
        return (
            '<section class="panel" id="ssh"><div class="panelhead"><h2>SSH key</h2>'
            f'<div class="actions">{_form(ctx, "/ssh/generate", "Generate", css="primary small")}</div></div>'
            '<p class="empty">No key yet.</p></section>'
        )
    public = ssh.get("public", "")
    copy = f'<button type="button" class="secondary small" data-copy="{e(public)}">Copy public key</button>' if public else ""
    fingerprint = f'<div class="rowmeta value">{e(ssh["fingerprint"])}</div>' if ssh.get("fingerprint") else ""
    shown = f'<code class="block">{e(public)}</code>' if public else ""
    return (
        '<section class="panel" id="ssh"><div class="panelhead"><h2>SSH key</h2><div class="actions">'
        f'{copy}{_form(ctx, "/ssh/remove", "Remove", css="danger small", confirm="Remove the SSH key? Anywhere that trusts it needs the new public key after this.")}'
        f"</div></div>{shown}{fingerprint}</section>"
    )


def _browsers(ctx: dict) -> str:
    """The browsers with a session, and signing out one or all of them."""
    rows = []
    for browser in ctx["browsers"]:
        this = ' <span class="tag">This browser</span>' if browser.get("current") else ""
        fields = {"id": browser["id"]}
        rows.append(
            f'<li class="row"><div class="rowmain"><div>{e(browser_name(browser["label"]))}{this}</div>'
            f'<div class="rowmeta">Signed in {e(date_text(browser["created"]))}</div></div>'
            f'<div class="actions">{_form(ctx, "/browsers/signout", "Sign out", css="secondary small", fields=fields)}</div></li>'
        )
    everyone = _form(ctx, "/browsers/signout-all", "Sign out all", css="danger small", confirm="Sign out every browser? The box stays signed in to Claude.")
    return (
        f'<section class="panel" id="browsers"><div class="panelhead"><h2>Browsers</h2><div class="actions">{everyone}</div></div>'
        f'<ul class="rows">{"".join(rows)}</ul></section>'
    )


def _claude(ctx: dict) -> str:
    """Whose Claude account the box uses, and signing it out."""
    box = ctx["box"]
    known = [e(box[name]) for name in ("email", "orgName", "subscriptionType") if box.get(name)]
    who = " · ".join(known) if box.get("loggedIn") and known else "Not signed in to Claude"
    if box.get("unknown"):
        who = "Couldn't check Claude's sign-in just now."
    confirm = "Sign the box out of Claude? Remote Control stops, and every browser is signed out. The keys are kept, and only this account can sign it back in."
    upgrade = _form(ctx, "/setup/add-codex", "Set up Codex", css="secondary small") if ctx.get("can_add_codex") else ""
    return (
        '<section class="panel" id="claude"><div class="panelhead"><div><h2>Claude</h2>'
        f'<p class="sub">{who}</p></div><div class="actions">{upgrade}{_form(ctx, "/box/signout", "Sign Claude out", css="danger small", confirm=confirm)}</div></div></section>'
    )


def _codex_account(ctx: dict) -> str:
    signed_in = ctx["codex_signed_in"]
    confirm = "Sign the box out of ChatGPT? Codex Remote Control stops and every browser is signed out. The keys are kept."
    control = (
        _form(ctx, "/codex/signout", "Sign Codex out", css="danger small", confirm=confirm) if signed_in
        else _form({"csrf": ctx["presession"]}, "/signin/codex/start", "Sign in to Codex", css="secondary small")
    )
    label = "Signed in to ChatGPT" if signed_in else "Not signed in to ChatGPT"
    return (
        '<section class="panel" id="codex"><div class="panelhead"><div><h2>Codex</h2>'
        f'<p class="sub">{label}</p></div><div class="actions">{control}</div></div></section>'
    )


def _signed_in(ctx: dict) -> str:
    """The whole page for a browser with a session."""
    box = ctx["box"]
    mode = ctx.get("mode", "claude")
    codex_login = ctx.get("codex_login", {})
    signin = ""
    if codex_login.get("prompt"):
        signin = _codex_signin(ctx)
    elif codex_login.get("proved") or (mode == "claude" and not box.get("loggedIn") and not box.get("unknown")):
        signin = _signin(ctx)
    accounts = (_claude(ctx) if mode in ("claude", "both") else "") + (_codex_account(ctx) if mode in ("codex", "both") else "")
    # Both accounts side by side, as the boxes above are paired; one alone takes the width.
    if mode == "both":
        accounts = f'<div class="twoup">{accounts}</div>'
    return (
        f'<main>{_notices(ctx)}{signin}{_console(ctx)}{_conversations(ctx)}'
        f'<div class="twoup">{_files(ctx)}{_environment(ctx)}</div>'
        f'<div class="twoup">{_ssh(ctx)}{_browsers(ctx)}</div>{accounts}</main>'
        '<dialog id="confirm" aria-labelledby="confirm-text"><p id="confirm-text"></p>'
        '<form method="dialog" class="formactions"><button class="secondary" value="cancel">Cancel</button>'
        '<button class="solid-danger" id="confirm-ok" value="ok">Confirm</button></form></dialog>'
    )


def page(ctx: dict) -> str:
    """The whole page for one request's context."""
    if ctx["session"]:
        mode = ctx.get("mode", "claude")
        body_tag = (f'<body data-state="{e(mode)}" data-signed-in="{int(bool(ctx["box"].get("loggedIn")))}"'
                    f' data-signed-codex="{int(bool(ctx.get("codex_signed_in")))}">')
        meta = f'<meta name="csrf-token" content="{e(ctx["csrf"])}">'
        content = _topbar(ctx) + _signed_in(ctx)
        scripts = (
            '<script src="/static/xterm.js" defer></script>'
            '<script src="/static/xterm-addon-fit.js" defer></script>'
            '<script src="/static/manager.js" defer></script>'
        )
    else:
        body_tag = '<body class="outside">'
        meta = ""
        brand_tag = "h1" if ctx.get("mode", "claude") is None and ctx["setup_step"] == "welcome" else "div"
        content = (
            f'<main class="narrow"><{brand_tag} class="lockup">{MARK}<span>opsbox</span></{brand_tag}>'
            f"{_notices(ctx)}{_sign_in_page(ctx)}</main>"
        )
        scripts = '<script src="/static/manager.js" defer></script>'
    head = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'{meta}<title>opsbox</title><link rel="icon" href="/static/icon.svg" type="image/svg+xml">'
        '<link rel="stylesheet" href="/static/xterm.css"><link rel="stylesheet" href="/static/manager.css"></head>'
    )
    return f"{head}{body_tag}{content}{scripts}</body></html>"
