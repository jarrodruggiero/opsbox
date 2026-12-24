"""Tests for the page: what it shows, to whom, and that everything in it is safe."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from opsbox.manager import render
from opsbox.manager.supervisor import STATE_LABELS

HELD = "0b6f6a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
CLOSED = "1c7a7b4f-2d3e-4f60-9b0c-1d2e3f4a5b6c"
CHROME_WINDOWS = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"


def ctx(**overrides) -> dict:
    """A full signed-in context, with something in every section."""
    context: dict = {
        "session": True,
        "csrf": "session-csrf",
        "presession": "pre-csrf",
        "flash": None,
        "error": None,
        "box": {"loggedIn": True, "email": "me@example.com", "orgName": "Acme", "subscriptionType": "max"},
        "rc": {"state": "running", "restarts": 2, "last_exit": 1, "started_at": 1000.0, "pid": 42, "workdir": "/w", "question": None},
        "login": {"active": False, "mine": False, "url": None},
        "ssh": {"set": True, "public": "ssh-ed25519 AAAA opsbox", "fingerprint": "SHA256:abc"},
        "files": [{"path": "~/.kube/config", "size": 2048, "uploaded": 1762400000}],
        "max_file_size_bytes": 2097152,
        "env": [
            {"name": "TZ", "hidden": False, "value": "UTC"},
            {"name": "GH_TOKEN", "hidden": True, "value": None},
        ],
        "browsers": [
            {"id": "a" * 16, "label": CHROME_WINDOWS, "created": 1762400000, "expires": 1, "current": True},
            {"id": "b" * 16, "label": "curl/8", "created": 1762300000, "expires": 1, "current": False},
        ],
        "conversations": {
            "rows": [
                {"id": HELD, "title": "Backup job fix", "folder": "~/workspace/home", "last_active": 1762400000,
                 "held": {"state": "running"}},
                {"id": CLOSED, "title": "", "folder": "", "last_active": 1762300000, "held": None},
            ],
            "more": 2,
        },
    }
    context.update(overrides)
    return context


def signed_out(**overrides) -> dict:
    """Exactly what the server sends without a session."""
    context: dict = {
        "session": False,
        "csrf": "",
        "presession": "pre-csrf",
        "flash": None,
        "error": None,
        "box": {"loggedIn": True, "owned": True},
        "rc": {},
        "login": {"active": False, "mine": False, "url": None},
        "ssh": {},
        "files": [],
        "env": [],
        "browsers": [],
    }
    context.update(overrides)
    return context


SIGNING_IN = {"active": True, "mine": True, "url": "https://claude.com/cai/oauth/authorize?x=1"}


def render_static() -> Path:
    """The directory the page's static files ship from."""
    return Path(render.__file__).parent / "static"


def forms(page: str) -> list[tuple[str, str]]:
    """Every form in the page: its opening tag's attributes, and its body."""
    return re.findall(r"<form\b([^>]*)>(.*?)</form>", page, re.DOTALL)


def test_a_stranger_sees_only_the_sign_in() -> None:
    """Anyone on the LAN can load the page: without a session it says nothing about the box."""
    page = render.page(signed_out())
    assert "Sign in to Claude" in page and 'action="/signin/start"' in page
    # And render itself hides them, even if handed a context that holds them.
    leaky = render.page(ctx(session=False, csrf=""))
    for shown in (page, leaky):
        for secret in ("me@example.com", "Acme", "Upload files", "Environment", "pane-rc", "data-state", "~/.kube/config", "ssh-ed25519", "csrf-token"):
            assert secret not in shown, secret


def test_a_box_with_no_owner_invites_setup_and_one_with_an_owner_doesnt() -> None:
    fresh = render.page(signed_out(box={"loggedIn": False, "owned": False}))
    assert "Sign in to set up this box." in fresh
    # After "Sign the box out" it isn't set up from scratch: it's still its owner's.
    owned = render.page(signed_out(box={"loggedIn": False, "owned": True}))
    assert "Sign in with the Claude account this box uses." in owned
    assert "set up this box" not in owned


def test_signing_in_shows_the_link_and_the_code_field() -> None:
    page = render.page(signed_out(login=SIGNING_IN))
    assert 'href="https://claude.com/cai/oauth/authorize?x=1"' in page
    assert 'target="_blank"' in page and 'rel="noopener noreferrer"' in page
    assert 'action="/signin/code"' in page and 'name="code"' in page and "autofocus" in page


def test_another_browsers_sign_in_shows_no_link() -> None:
    page = render.page(signed_out(login={"active": True, "mine": False, "url": None}))
    assert "Another browser is signing in." in page
    assert 'action="/signin/start"' in page
    assert 'action="/signin/code"' not in page and "claude.com" not in page


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://claude.com.evil.example/x", "http://claude.com/", ""])
def test_only_claude_links_are_rendered(url: str) -> None:
    """The link comes from the CLI's output, and only a claude.com or claude.ai address may become an href."""
    page = render.page(signed_out(login={"active": True, "mine": True, "url": url}))
    assert "href=\"" + url not in page or url == ""
    assert "unexpected sign-in link" in page
    assert "Open claude.ai" not in page


def test_a_session_on_a_signed_out_box_can_sign_it_back_in() -> None:
    """A session outlives Claude's sign-in if it expires: the page must offer the way back, with the right token."""
    page = render.page(ctx(box={"loggedIn": False}))
    start = next(body for attrs, body in forms(page) if 'action="/signin/start"' in attrs)
    assert 'value="pre-csrf"' in start


def test_an_unknown_status_offers_no_sign_in() -> None:
    """A status that couldn't be read isn't signed out: there's nothing to sign in over."""
    page = render.page(ctx(box={"loggedIn": False, "unknown": True}))
    assert 'action="/signin/start"' not in page
    assert "Couldn't check Claude's sign-in" in page
    assert "Not signed in to Claude" not in page


def test_every_form_posts_with_its_token() -> None:
    """A form without its token would be refused by the server."""
    for page in (
        render.page(ctx()),
        render.page(ctx(ssh={"set": False}, rc={**ctx()["rc"], "state": "asking", "question": "Sure? (y/n)"})),
        render.page(signed_out()),
        render.page(signed_out(login=SIGNING_IN)),
        render.page(ctx(box={"loggedIn": False})),
    ):
        found = forms(page)
        assert found
        for attrs, body in found:
            if 'method="dialog"' in attrs:
                continue
            assert 'method="post"' in attrs, attrs
            wanted = "pre-csrf" if "/signin/" in attrs else "session-csrf"
            assert f'name="csrf" value="{wanted}"' in body, attrs


def test_one_primary_per_form() -> None:
    for page in (render.page(ctx()), render.page(signed_out(login=SIGNING_IN))):
        for attrs, body in forms(page):
            assert len(re.findall(r'class="[^"]*\bprimary\b', body)) <= 1, attrs


def test_every_destructive_action_asks_first_and_says_what_survives() -> None:
    """Each danger button belongs to a form with a confirm, and the words say what's kept."""
    page = render.page(ctx())
    dangerous = [(attrs, body) for attrs, body in forms(page) if 'class="danger' in body]
    # One file, two settings, the SSH key, every browser and the box.
    assert len(dangerous) == 6
    for attrs, _body in dangerous:
        assert "data-confirm=" in attrs, attrs
    for words in ("The other files are kept.", "The other settings are kept.", "The box stays signed in to Claude.", "The keys are kept"):
        assert words in page


def test_there_is_one_real_dialog_for_the_confirm() -> None:
    page = render.page(ctx())
    assert page.count('<dialog id="confirm"') == 1
    assert 'id="confirm-text"' in page and 'id="confirm-ok"' in page
    assert render.page(signed_out()).count("<dialog") == 0


def test_every_visible_field_has_a_label() -> None:
    """Each field has a <label for> naming its id, so it's announced and a tap on the label focuses it."""
    for page in (render.page(ctx()), render.page(signed_out(login=SIGNING_IN))):
        labelled = set(re.findall(r'<label for="([^"]+)"', page))
        for tag, attrs in re.findall(r"<(input|textarea|select)\b([^>]*)>", page):
            if 'type="hidden"' in attrs or 'type="checkbox"' in attrs:
                continue
            found = re.search(r'\bid="([^"]+)"', attrs)
            assert found and found.group(1) in labelled, f"<{tag}{attrs}> has no label"


@pytest.mark.parametrize("state, shown, hidden", [
    ("running", {"stop", "restart"}, {"start"}),
    ("asking", {"stop", "restart"}, {"start"}),
    ("backing-off", {"stop", "restart"}, {"start"}),
    ("stopped", {"start"}, {"stop", "restart"}),
    ("signed-out", {"stop"}, {"start", "restart"}),
])
def test_only_the_buttons_that_make_sense_show(state: str, shown: set[str], hidden: set[str]) -> None:
    page = render.page(ctx(rc={**ctx()["rc"], "state": state}))
    for attrs, _body in forms(page):
        found = re.search(r'action="/rc/(start|stop|restart)"', attrs)
        if found:
            assert (" hidden" in attrs) == (found.group(1) in hidden), attrs
    assert {"start", "stop", "restart"} == shown | hidden


def test_the_buttons_list_the_states_manager_js_applies() -> None:
    """The page and the script must agree, or a button comes back wrongly after the first poll."""
    page = render.page(ctx())
    for name, states in render.ACTION_STATES.items():
        attrs = next(a for a, _b in forms(page) if f'action="/rc/{name}"' in a)
        assert f'data-show="{" ".join(states)}"' in attrs
        assert set(states) <= set(STATE_LABELS)


def test_a_question_shows_its_words_and_yes_and_no() -> None:
    quiet = render.page(ctx())
    assert 'id="rc-question" hidden' in quiet
    asked = render.page(ctx(rc={**ctx()["rc"], "state": "asking", "question": "Trust <the> dir? [y/N]"}))
    assert 'id="rc-question" hidden' not in asked
    assert "Trust &lt;the&gt; dir? [y/N]" in asked
    answers = [body for attrs, body in forms(asked) if 'action="/rc/answer"' in attrs]
    assert len(answers) == 2
    assert 'name="answer" value="yes"' in answers[0] and 'name="answer" value="no"' in answers[1]
    # Tied to what's on the screen, so a double-click can't answer the next one.
    for answer in answers:
        assert 'name="question" value="Trust &lt;the&gt; dir? [y/N]"' in answer


@pytest.mark.parametrize("state", sorted(STATE_LABELS))
def test_a_state_has_a_word_and_a_symbol_not_just_colour(state: str) -> None:
    symbol, word = STATE_LABELS[state]
    page = render.page(ctx(rc={**ctx()["rc"], "state": state}))
    assert word in page and symbol in page


def test_the_console_has_both_terminals_with_real_tabs() -> None:
    page = render.page(ctx())
    assert 'id="pane-rc"' in page and 'id="pane-shell"' in page
    assert 'id="pane-shell" role="tabpanel" aria-labelledby="tab-shell" hidden' in page
    assert 'role="tab"' in page and 'aria-controls="pane-shell"' in page


def console_tab(page: str, name: str) -> str:
    match = re.search(rf'<button type="button" role="tab" class="tab" id="tab-{name}"[^>]*>.*?</button>', page)
    assert match, name
    return match.group(0)


@pytest.mark.parametrize("state", sorted(STATE_LABELS))
def test_a_providers_tab_shows_its_remote_controls_state(state: str) -> None:
    """As a conversation's tab shows what it's doing: the symbol, coloured by its state's class, and the
    word on hover and to a screen reader. Each provider its own."""
    symbol, word = STATE_LABELS[state]
    page = render.page(ctx(mode="both", rc={**ctx()["rc"], "state": state}, codex_rc={"state": "signed-out"},
                           codex_signed_in=True, codex_conversations=None))
    claude = console_tab(page, "rc")
    assert f' title="Claude Code \u2014 {word}" aria-label="Claude Code, {word}">' in claude
    assert claude.endswith(f'<span class="activity remote-{state}" aria-hidden="true">{symbol}</span>'
                           '<span class="label">Claude Code</span></button>')
    codex = console_tab(page, "codex")
    assert ' title="Codex \u2014 Not signed in" aria-label="Codex, Not signed in">' in codex
    assert codex.endswith('<span class="activity remote-signed-out" aria-hidden="true">\u25cb</span>'
                          '<span class="label">Codex</span></button>')


def test_each_state_has_a_mark_of_its_own() -> None:
    """On an unselected tab the mark is all there is, and colour alone can't tell two states apart."""
    symbols = [symbol for symbol, _ in STATE_LABELS.values()]
    assert len(set(symbols)) == len(symbols)


def test_the_shells_tab_has_a_terminal_icon() -> None:
    """It has no state to show, and would be the only tab without a mark."""
    shell = console_tab(render.page(ctx()), "shell")
    assert shell.endswith(render.SHELL_ICON + '<span class="label">Shell</span></button>')
    assert render.SHELL_ICON.startswith('<svg class="tabicon" viewBox="0 0 16 16" aria-hidden="true"')
    # Named by its label alone, with no state to add.
    assert "aria-label" not in shell and "title=" not in shell


def test_the_settings_form_takes_any_name_and_value() -> None:
    """Both are typed: there is no list to choose from."""
    page = render.page(ctx())
    assert "<select" not in page
    form = next(body for attrs, body in forms(page) if 'action="/env"' in attrs)
    assert '<input id="env-name" name="name"' in form and '<input id="env-value" name="value"' in form
    assert 'type="checkbox" name="hidden" value="1"' in form


def test_a_hidden_setting_shows_only_that_it_is_hidden() -> None:
    page = render.page(ctx())
    assert "Australia" not in page and "GH_TOKEN" in page and "Hidden" in page


def test_the_upload_form_uses_a_real_file_picker_and_a_path() -> None:
    page = render.page(ctx())
    attrs, body = next(form for form in forms(page) if 'action="/files"' in form[0])
    assert 'enctype="multipart/form-data"' in attrs
    assert 'type="file" name="file"' in body and 'name="path"' in body


def test_a_file_shows_its_path_size_and_date_with_replace_and_remove() -> None:
    page = render.page(ctx())
    assert "~/.kube/config" in page and "2.0 KB" in page and "Nov 2025" in page
    assert 'data-replace="~/.kube/config"' in page
    assert 'action="/files/remove"' in page


def test_empty_sections_say_so() -> None:
    page = render.page(ctx(files=[], env=[], ssh={"set": False}))
    for words in ("No files yet.", "No settings yet.", "No key yet."):
        assert words in page
    assert 'action="/ssh/generate"' in page
    assert "Copy public key" not in page


def test_the_ssh_key_shows_its_public_half_and_copy() -> None:
    page = render.page(ctx())
    assert 'data-copy="ssh-ed25519 AAAA opsbox"' in page and "SHA256:abc" in page
    assert 'action="/ssh/generate"' not in page


def test_browsers_read_as_a_person_would_say_them() -> None:
    page = render.page(ctx())
    assert "Chrome on Windows" in page and CHROME_WINDOWS not in page
    assert page.count("This browser") == 1


@pytest.mark.parametrize("agent, name", [
    (CHROME_WINDOWS, "Chrome on Windows"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15", "Safari on macOS"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1", "Safari on iPhone"),
    ("Mozilla/5.0 (Linux; Android 16; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Mobile Safari/537.36", "Chrome on Android"),
    ("Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0", "Firefox on Linux"),
    ("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36 Edg/156.0.0.0", "Edge on Windows"),
    ("curl/8.0", "A browser"),
    ("", "A browser"),
])
def test_browser_names(agent: str, name: str) -> None:
    assert render.browser_name(agent) == name


@pytest.mark.parametrize("size, text", [(0, "0 B"), (1023, "1023 B"), (1024, "1.0 KB"), (5512, "5.4 KB"), (1048576, "1.0 MB")])
def test_file_sizes(size: int, text: str) -> None:
    assert render.size_text(size) == text


def test_a_setting_saved_before_it_was_refused_says_it_is_not_applied() -> None:
    page = render.page(ctx(env=[{"name": "EDITOR", "hidden": False, "value": "vim", "refused": "Set it elsewhere."},
                                {"name": "TZ", "hidden": False, "value": "UTC"}]))
    section = page[page.index('id="environment"'):]
    editor = section[section.index(">EDITOR<"):section.index(">TZ<")]
    assert '<div class="rowmeta refused"><span aria-hidden="true">!</span> Not applied. Set it elsewhere.</div>' in editor
    assert 'action="/env/remove"' in editor
    assert "Not applied" not in section[section.index(">TZ<"):]


def test_every_value_is_escaped() -> None:
    """Text and attributes alike: a path, a name, a value or a label can't become markup."""
    bad = '"><script>x</script>'
    page = render.page(ctx(
        box={"loggedIn": True, "email": bad, "orgName": bad, "subscriptionType": bad},
        flash=bad, error=bad,
        rc={**ctx()["rc"], "state": "asking", "question": bad},
        ssh={"set": True, "public": bad, "fingerprint": bad},
        files=[{"path": bad, "size": 1, "uploaded": 1}],
        env=[{"name": bad, "hidden": False, "value": bad, "refused": bad}],
        browsers=[{"id": bad, "label": bad, "created": 1, "expires": 1, "current": False}],
        mode="both", codex_rc={"state": "running"}, codex_signed_in=True,
        conversations={"rows": [{"id": bad, "title": bad, "last_prompt": bad, "folder": bad, "last_active": 1,
                                 "held": {"state": "running"}},
                                {"id": bad, "title": bad, "last_prompt": bad, "folder": bad, "last_active": 1,
                                 "held": None}], "more": 0},
        codex_conversations={"rows": [{"id": bad, "title": bad, "folder": bad, "last_active": 1, "state": "idle"},
                                      {"id": bad, "title": bad, "folder": bad, "last_active": 1, "state": bad}],
                             "more": 0},
    ))
    assert "<script>x" not in page
    assert '" onmouseover' not in page
    assert page.count("&lt;script&gt;") >= 10
    # Stray quotes can't close an attribute either: the only tags are ours.
    assert not re.search(r'<(?!/?(?:html|head|meta|title|link|body|header|a|svg|path|span|main|div|section|h1|h2|p|form|input|button|ul|li|code|label|dialog|ol|noscript|script|details|summary|textarea)\b)', page.split("<!doctype html>")[1])


def test_no_inline_script_or_style() -> None:
    """The CSP allows neither, so the page must have neither, signed in or not."""
    for page in (render.page(ctx()), render.page(signed_out(login=SIGNING_IN))):
        assert not re.search(r"<script(?![^>]*\bsrc=)", page)
        for banned in (" style=", " onclick=", " onload=", "javascript:", "<style"):
            assert banned not in page


def test_the_favicon_and_the_page_draw_the_same_mark() -> None:
    """Two copies of a drawing drift: every path on the page is in the icon file, and the other way round."""
    icon = (render_static() / "icon.svg").read_text()
    page_paths = re.findall(r"<path[^>]*/>", render.MARK_PATHS)
    assert re.findall(r"<path[^>]*/>", icon) == page_paths
    assert 'class="top"' in render.MARK_PATHS


def test_the_upload_form_works_without_its_script() -> None:
    """The plain control and its path are all a page with no script needs, and the rest stays out of the way."""
    page = render.page(ctx())
    form = page.split('id="upload-form"', 1)[1].split("</form>", 1)[0]
    assert '<input id="file-input" type="file" name="file" required>' in form
    assert 'autocomplete="off" required>' in form
    assert 'id="file-pickers" hidden' in form
    assert 'id="upload-result" role="status" hidden' in form
    assert "multiple" not in form


def test_conversations_show_what_and_where_and_the_actions_that_fit() -> None:
    """A held one says it's in the app, with Console and Close; any other offers Open."""
    page = render.page(ctx())
    section = page[page.index('id="conversations"'):page.index('id="files"')]
    held = section[section.index(f'data-conversation="{HELD}"'):section.index(f'data-conversation="{CLOSED}"')]
    closed = section[section.index(f'data-conversation="{CLOSED}"'):]
    assert "Backup job fix" in held and "~/workspace/home · 6 Nov 2025" in held
    assert ">In the app<" in held and f'data-console="{HELD}"' in held
    assert 'action="/conversations/close"' in held and "its transcript is kept" in held
    assert 'action="/conversations/open"' not in held
    assert 'action="/conversations/open"' in closed and 'class="primary small">Open<' in closed
    assert "Untitled" in closed and "data-console" not in closed
    assert 'href="/?conversations=all#conversations">Show all (2 more)<' in section


def test_one_running_elsewhere_is_open_and_says_where_and_offers_nothing() -> None:
    """Already running, so there's nothing to open, and no console or process here to show or close."""
    page = render.page(ctx(conversations={"rows": [
        conversation(HELD, "In the app", elsewhere="app"), conversation(CLOSED, "In a shell", elsewhere="shell"),
    ], "more": 0}))
    section = page[page.index('id="conversations"'):page.index('id="files"')]
    assert "<details" not in section and "None open." not in section
    for conversation_id, word in ((HELD, "In the app"), (CLOSED, "In a shell")):
        row = section[section.index(f'data-conversation="{conversation_id}"'):]
        row = row[:row.index("</li>")]
        assert f'<span class="word">{word}</span>' in row and "state-running" in row
        assert "<button" not in row and "<form" not in row


def test_closing_or_archiving_names_the_conversation_it_asks_about() -> None:
    """The list changes while the page is open: a press on the wrong row has to show."""
    page = render.page(ctx(mode="both", codex_rc={"state": "running"}, codex_signed_in=True, conversations={"rows": [
        conversation(HELD, 'Fix "it" <now>', held={"state": "running"}), conversation(CLOSED, "", held={"state": "running"}),
    ], "more": 0}, codex_conversations={"rows": [
        {"id": CODEX_A, "title": "The alert", "folder": "", "last_active": 0.0, "state": "idle"}], "more": 0}))
    assert "Close \u201cFix &quot;it&quot; &lt;now&gt;\u201d? It leaves the Claude app" in page
    assert "Close this untitled conversation? It leaves" in page
    assert "Archive \u201cThe alert\u201d? It leaves this list" in page


def test_the_version_changes_only_with_what_the_box_shows() -> None:
    rows = {"rows": [conversation(HELD, "One")], "more": 0}
    first = render.conversations_version(ctx(conversations=rows))
    assert f'id="conversations" data-version="{first}"' in render.page(ctx(conversations=rows))
    assert render.conversations_version(ctx(conversations=rows, files=[], flash="Saved.")) == first
    for changed in (conversation(HELD, "Two"), conversation(HELD, "One", elsewhere="app"),
                    conversation(HELD, "One", held={"state": "running"}), conversation(HELD, "One", last_prompt="next")):
        assert render.conversations_version(ctx(conversations={"rows": [changed], "more": 0})) != first
    assert render.conversations_version(ctx(conversations={**rows, "more": 1})) != first


def test_no_conversations_says_so() -> None:
    page = render.page(ctx(conversations={"rows": [], "more": 0}))
    assert "No conversations yet." in page and "Show all" not in page and "<details" not in page


def conversation(conversation_id: str, title: str, *, held=None, elsewhere=None, last_prompt=None, when=1762400000) -> dict:
    return {"id": conversation_id, "title": title, "last_prompt": last_prompt, "folder": "~/workspace",
            "last_active": when, "held": held, "elsewhere": elsewhere}


def test_open_conversations_come_first_and_past_ones_wait_behind_a_disclosure() -> None:
    """Held ones are listed; the rest, newer or not, are under Show past conversations, counted with the unlisted."""
    page = render.page(ctx(conversations={"rows": [
        conversation(CLOSED, "Newest, not open", when=1762500000),
        conversation(HELD, "Held one", held={"state": "running"}),
    ], "more": 3}))
    section = page[page.index('id="conversations"'):page.index('id="files"')]
    assert "<h2><button" in section and ">Manage active conversations</button></h2>" in section
    assert 'aria-expanded="true" aria-controls="conversations-body"' in section and 'id="conversations-body"' in section
    opened, past = section.split('<details class="past">')
    assert f'data-conversation="{HELD}"' in opened and f'data-conversation="{CLOSED}"' not in opened
    assert "<summary>Show past conversations (4)</summary>" in past and f'data-conversation="{CLOSED}"' in past
    assert 'Show all (3 more)' in past
    # Every listed one open, and more not listed: Show all is still there.
    page = render.page(ctx(conversations={"rows": [conversation(HELD, "Held", held={"state": "running"})], "more": 5}))
    assert "<summary>Show past conversations (5)</summary>" in page and "Show all (5 more)" in page
    # After Show all, the past ones are what was asked for: not folded away.
    assert '<details class="past" open>' in render.page(ctx(conversations_all=True))
    # Nothing held: it says so, and the past ones are still there.
    page = render.page(ctx(conversations={"rows": [conversation(CLOSED, "Not open")], "more": 0}))
    assert "None open." in page and "<summary>Show past conversations (1)</summary>" in page
    assert "Show all" not in page


def test_a_conversation_shows_its_last_prompt_when_there_is_one() -> None:
    page = render.page(ctx(conversations={"rows": [
        conversation(HELD, "Build the alert", held={"state": "running"}, last_prompt="and the runbook"),
        conversation(CLOSED, "Only one prompt"),
    ], "more": 0}))
    held = page[page.index(f'data-conversation="{HELD}"'):page.index(f'data-conversation="{CLOSED}"')]
    closed = page[page.index(f'data-conversation="{CLOSED}"'):]
    assert '<div class="rowmeta lastprompt">Last: and the runbook</div>' in held
    assert "lastprompt" not in closed[:closed.index("</li>")]


CODEX_A = "01a23725-8241-7223-a1c4-0eddf6b61851"
CODEX_B = "01a23725-8241-7223-a1c4-0eddf6b61852"


def test_both_providers_get_a_tab_each() -> None:
    """Claude's tab first and shown; Codex's tab and pane, its open ones with a state, every one with Console and Archive."""
    page = render.page(ctx(mode="both", codex_rc={"state": "running"}, codex_signed_in=True, codex_conversations={
        "rows": [{"id": CODEX_A, "title": "Fix the alert", "folder": "~/workspace", "last_active": 1762400000, "state": "active"},
                 {"id": CODEX_B, "title": "", "folder": "", "last_active": 1762300000, "state": "notLoaded"}],
        "more": 0}))
    section = page[page.index('id="conversations"'):page.index('id="files"')]
    assert ('<div class="tabs" role="tablist" aria-label="Conversations">'
            '<button type="button" role="tab" class="tab" id="conversations-tab-claude" data-conversations-tab="claude"'
            ' aria-selected="true" aria-controls="conversations-claude">Claude Code</button>'
            '<button type="button" role="tab" class="tab" id="conversations-tab-codex" data-conversations-tab="codex"'
            ' aria-selected="false" aria-controls="conversations-codex">Codex</button></div>') in section
    assert '<div id="conversations-claude" role="tabpanel" aria-labelledby="conversations-tab-claude">' in section
    codex = section[section.index('<div id="conversations-codex" role="tabpanel" aria-labelledby="conversations-tab-codex" hidden>'):]
    opened, past = codex.split('<details class="past">')
    assert f'data-codex-conversation="{CODEX_A}"' in opened and ">Working<" in opened and "Fix the alert" in opened
    assert f'data-codex-conversation="{CODEX_B}"' in past and "Untitled" in past and 'class="status' not in past
    for part in (opened, past):
        assert 'action="/codex/conversations/archive"' in part and "Codex keeps it in its archive" in part
    # A Console on every one: opening one at rest loads it in Codex Remote Control.
    assert f'<button type="button" class="secondary small" data-codex-console="{CODEX_A}">Console</button>' in opened
    assert f'<button type="button" class="secondary small" data-codex-console="{CODEX_B}">Console</button>' in past
    # The console tab's script must not take these for its own tabs.
    assert "data-tab=" not in section


@pytest.mark.parametrize(("mode", "paired"), [("both", True), ("claude", False), ("codex", False)])
def test_the_account_boxes_sit_side_by_side_only_when_there_are_two(mode, paired) -> None:
    """Claude's and Codex's boxes paired in both mode; one alone takes the page's width."""
    page = render.page(ctx(mode=mode, codex_rc={"state": "running"}, codex_signed_in=True, codex_conversations=None))
    accounts = page[page.index('id="browsers"'):page.index("</main>")]
    claude, codex = '<section class="panel" id="claude">', '<section class="panel" id="codex">'
    assert (claude in accounts) == (mode != "codex") and (codex in accounts) == (mode != "claude")
    assert ('<div class="twoup"><section class="panel" id="claude">' in accounts) == paired
    if paired:
        # Claude's first, and the pair closes after Codex's.
        assert accounts.index(claude) < accounts.index(codex) and accounts.endswith("</section></div>")
    else:
        assert accounts.endswith("</section>") and accounts.count('<div class="twoup">') == 0


def test_a_conversation_with_no_time_shows_none() -> None:
    """Not 1 Jan 1970: a Codex conversation whose time the daemon couldn't give."""
    page = render.page(ctx(mode="codex", codex_rc={"state": "running"}, codex_signed_in=True, codex_conversations={
        "rows": [{"id": CODEX_A, "title": "No time", "folder": "~/workspace", "last_active": 0.0, "state": "idle"}],
        "more": 0}))
    assert '<div class="rowmeta">~/workspace</div>' in page and "1970" not in page


def test_codex_conversations_say_when_they_cannot_be_listed() -> None:
    page = render.page(ctx(mode="codex", codex_rc={"state": "stopped"}, codex_signed_in=True, codex_conversations=None))
    section = page[page.index('id="conversations"'):page.index('id="files"')]
    assert "while Codex Remote Control is running" in section
    assert 'role="tablist"' not in section and "data-codex-console" not in section
