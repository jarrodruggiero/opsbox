"""The manager page at a desktop and a phone width, measured in a real browser.

Every other test reads the page as text, and a layout fault only exists at one
width: a long path or an SSH public key that pushes a phone's page sideways
renders perfectly at 1400px. Each state below goes through render.page into a
standalone file, and headless Chrome measures it at 1400 and 412px, with the
confirm popup shut and then open. The values are deliberately long, because real
ones are.

Skipped where there is no Chrome; CI's Ubuntu runner has one. The iframe and
the probe come from Stocktake's tests/test_visual.py.
"""

from __future__ import annotations

import base64
import copy
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import urllib.parse
from html import unescape
from pathlib import Path

import pytest

from opsbox.manager import render, web

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "rootfs/usr/local/lib/opsbox/manager/static"
PROBE = (Path(__file__).parent / "visual_probe.js").read_text(encoding="utf-8")

# Names first, absolute paths second: a Linux runner has google-chrome on PATH
# and nothing under /Applications, and macOS the other way round.
CANDIDATES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)


def find_chrome() -> str | None:
    """The first Chrome on this machine, or None."""
    for candidate in CANDIDATES:
        found = shutil.which(candidate)
        if found:
            return found
        if "/" in candidate and Path(candidate).is_file():
            return candidate
    return None


CHROME = find_chrome()
# CI sets OPSBOX_REQUIRE_BROWSER, so a runner without Chrome fails rather than
# skipping every layout test in silence.
if CHROME is None and os.environ.get("OPSBOX_REQUIRE_BROWSER"):
    raise RuntimeError("OPSBOX_REQUIRE_BROWSER is set but there is no Chrome")
pytestmark = pytest.mark.skipif(CHROME is None, reason="no headless Chrome on this machine")

# 1400 is a desktop; 412 is a Pixel-class phone in CSS pixels.
WIDTHS = {"desktop": 1400, "phone": 412}

# The page goes in an IFRAME of the wanted width, not a window of it: headless
# Chrome silently clamps --window-size to at least 500px, so a 412px window
# would really be measured at 500. An iframe gets its own viewport, so the
# media queries resolve to its width.
WRAPPER = """<!doctype html><html><body style="margin:0">
<iframe id="f" src="%s" style="width:%dpx;height:900px;border:0"></iframe>
<script>
var frame = document.getElementById("f"), tries = 0;
function collect() {
  var title = "";
  try { title = frame.contentDocument.title; } catch (e) { title = "BLOCKED " + e.message; }
  if (title.indexOf("VC") === 0 || title.indexOf("BLOCKED") === 0 || ++tries > 60) {
    document.title = title || "probe silent";
    return;
  }
  setTimeout(collect, 50);
}
frame.addEventListener("load", collect);
</script></body></html>
"""

LONG_EMAIL = "someone.with.a.long.name@an-organisation-with-a-long-domain.example.com"
LONG_HOST = "an-internal-domain-with-a-rather-long-name.example.internal"
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 16; Pixel 9 Pro XL) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Mobile Safari/537.36"
)
RUNNING = {"state": "running", "restarts": 12, "last_exit": 1, "started_at": 1762400000, "pid": 4242, "workdir": "/home/opsbox/workspace", "question": None}


def context(**overrides: object) -> dict:
    """A signed-in page with something in every section and long values everywhere."""
    ctx: dict = {
        "session": True,
        "csrf": "c" * 64,
        "presession": "p" * 43,
        "flash": None,
        "error": None,
        "box": {"loggedIn": True, "email": LONG_EMAIL, "orgName": "An Organisation With A Long Name", "subscriptionType": "max"},
        "rc": RUNNING,
        "login": {"active": False, "mine": False, "url": None},
        "ssh": {"set": True, "public": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "Qx7" * 14 + " opsbox", "fingerprint": "SHA256:" + "k3Y9" * 11},
        "max_file_size_bytes": 1048576,
        "files": [
            {"path": "~/.kube/config", "size": 5512, "uploaded": 1762400000},
            {"path": "~/.config/a-tool-with-a-long-name/an-even-longer-directory-name/credentials-for-the-tool.json", "size": 118, "uploaded": 1762400000},
            {"path": "~/averylongfilenamewithnothingtobreakatbecauseithasnoseparatorsinitatallandkeepsgoing", "size": 2048576, "uploaded": 1762300000},
        ],
        "env": [
            {"name": "DOCKER_HOST", "hidden": False, "value": "ssh://dockerbuild@buildhost.averylonginternaldomainnamewithnothingtobreakat.example:2222"},
            {"name": "GH_TOKEN", "hidden": True, "value": None},
            {"name": "NO_PROXY", "hidden": False, "value": f"localhost,127.0.0.1,.home,.{LONG_HOST},10.0.0.0/8"},
            {"name": "A_SETTING_WITH_A_VERY_LONG_NAME_THAT_HAS_NOWHERE_TO_BREAK_AT_ALL_BECAUSE_IT_IS_ALL_ONE_WORD", "hidden": False, "value": "x"},
        ],
        "browsers": [
            {"id": "a" * 16, "label": USER_AGENT, "created": 1762400000, "expires": 1765000000, "current": True},
            {"id": "b" * 16, "label": USER_AGENT.replace("Linux; Android 16; Pixel 9 Pro XL", "Macintosh; Intel Mac OS X 10_15_7"), "created": 1762300000, "expires": 1764900000, "current": False},
        ],
        "conversations": {
            "rows": [
                {"id": "0b6f6a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "title": "Why the nightly backup job of the photo library fails after the share moved \u2026",
                 "folder": "~/workspace/a-repository-with-a-long-name/and-a-deep/sub-directory", "last_active": 1762400000,
                 "last_prompt": "and can you check the retention on the bucket too, the last run said it kept every snapshot…",
                 "held": {"state": "backing-off"}},
                {"id": "1c7a7b4f-2d3e-4f60-9b0c-1d2e3f4a5b6c", "title": "averylongtitlewithnothingtobreakatbecauseitisallonewordandkeepsgoingforever",
                 "folder": "~/workspace", "last_active": 1762300000, "held": {"state": "running"}},
                {"id": "2d8b8c50-3e4f-4071-8c1d-2e3f4a5b6c7d", "title": "", "folder": "", "last_active": 1762200000, "held": None},
                {"id": "3e9c9d61-4f50-4182-9d2e-3f4a5b6c7d8e", "title": "A past one with a last prompt", "folder": "~/workspace",
                 "last_active": 1762100000, "last_prompt": "averylonglastpromptwithnothingtobreakatbecauseitisallonewordandkeepsgoing", "held": None},
            ],
            "more": 37,
        },
    }
    ctx.update(overrides)
    return ctx


CODEX_CONVERSATIONS = {
    "rows": [
        {"id": "01a23725-8241-7223-a1c4-0eddf6b61851", "title": "Why the alert for the nightly backup fires twice every night after the…",
         "folder": "~/workspace/a-repository-with-a-long-name/and-a-deep/sub-directory", "last_active": 1762400000, "state": "active"},
        {"id": "01a23725-8241-7223-a1c4-0eddf6b61852", "title": "averylongtitlewithnothingtobreakatbecauseitisallonewordandkeepsgoingforever",
         "folder": "~/workspace", "last_active": 1762300000, "state": "systemError"},
        {"id": "01a23725-8241-7223-a1c4-0eddf6b61853", "title": "", "folder": "", "last_active": 1762200000, "state": "notLoaded"},
    ],
    "more": 12,
}
SIGNED_OUT = {"session": False, "csrf": "", "rc": {}, "ssh": {}, "files": [], "env": [], "browsers": [], "box": {"loggedIn": True, "owned": True},
              "conversations": {"rows": [], "more": 0}}
SIGNING_IN = {"active": True, "mine": True, "url": "https://claude.com/cai/oauth/authorize?code=true&client_id=" + "f" * 36 + "&state=" + "s" * 43}
CODEX_PROMPT = {"active": True, "mine": True, "proved": False, "first_setup": True,
                "prompt": ("https://auth.openai.com/codex/device", "A1B2C-D3E4F")}
STATES = {
    "setup-welcome": context(**SIGNED_OUT, mode=None, setup_step="welcome"),
    "setup-providers": context(**SIGNED_OUT, mode=None, setup_step="providers"),
    "signed-out": context(**SIGNED_OUT),
    "signing-in": context(**SIGNED_OUT | {"login": SIGNING_IN}),
    "codex-signing-in": context(**SIGNED_OUT, mode="both", codex_login=CODEX_PROMPT),
    "adding-codex": context(mode="claude", codex_login=CODEX_PROMPT),
    "another-browser": context(**SIGNED_OUT | {"login": {"active": True, "mine": False, "url": None}}),
    "refused": context(**SIGNED_OUT, error="That's a different Claude account from the one this box uses."),
    "running": context(flash="Saved."),
    "both-providers": context(mode="both", codex_rc={"state": "running", "detail": "Codex Remote Control connected."},
                              codex_signed_in=True, codex_conversations=CODEX_CONVERSATIONS),
    # Past conversations unfolded, as Show all leaves them: rows behind the disclosure are measured too.
    "conversations-all": context(conversations_all=True),
    "codex-conversations": context(mode="codex", codex_rc={"state": "running", "detail": "Codex Remote Control connected."},
                                   codex_signed_in=True, codex_conversations=CODEX_CONVERSATIONS, conversations_all=True),
    "asking": context(rc=RUNNING | {"state": "asking", "question": "Trust /home/opsbox/workspace-with-a-rather-long-name/and-a-long-subdirectory-under-it? [y/N]"}),
    "stopped": context(rc=RUNNING | {"state": "stopped", "restarts": 0, "last_exit": None}),
    "nothing-set": context(ssh={"set": False}, files=[], env=[]),
    "box-signed-out": context(box={"loggedIn": False}, rc=RUNNING | {"state": "signed-out"}),
    "action-refused": context(error="The path must be under the box's home directory (~), and this message is long enough to wrap at a phone's width."),
}


def standalone(ctx: dict) -> str:
    """The rendered page as a file:// document: real styles, no scripts, and the probe."""
    html = render.page(ctx)
    # The page's own scripts would only fail to reach the server here; layout
    # is the CSS's job. test_the_page_in_a_real_browser runs them.
    html = re.sub(r"<script\b[^>]*></script>", "", html)
    html = html.replace('"/static/', '"' + STATIC.as_uri() + "/")
    return html.replace("</body>", f"<script>{PROBE}</script></body>")


def probe(html: str, width: int) -> list[str]:
    """Measure one page at one width; what the probe found wrong, in words."""
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "page.html"
        page.write_text(html, encoding="utf-8")
        wrapper = Path(tmp) / "wrapper.html"
        wrapper.write_text(WRAPPER % (page.name, width), encoding="utf-8")
        out = subprocess.run(
            [CHROME, "--headless", "--disable-gpu", "--dump-dom",
             # Two file:// documents are different origins without it, and
             # the wrapper couldn't read the page's title.
             "--allow-file-access-from-files",
             # Chrome refuses to start where it can't get a sandbox (containers,
             # some runners).
             "--no-sandbox",
             f"--window-size={max(width + 80, 620)},960",
             "--virtual-time-budget=6000",
             wrapper.as_uri()],
            capture_output=True, text=True, timeout=90,
        ).stdout
    marker = out.find("VC[")
    if marker < 0:
        return ["the probe did not run"]
    # --dump-dom escapes the title's text as HTML.
    return json.loads(unescape(out[marker + 2:out.find("</title>", marker)]))


@pytest.mark.parametrize("width", sorted(WIDTHS))
@pytest.mark.parametrize("state", sorted(STATES))
def test_the_page_fits_and_lines_up(state: str, width: str) -> None:
    """No sideways scrolling, nothing past an edge, no text outside its box, and buttons in line."""
    found = probe(standalone(STATES[state]), WIDTHS[width])
    assert not found, f"{state} at {width} ({WIDTHS[width]}px):\n  " + "\n  ".join(found[:8])


def with_conversation_tabs(html: str, count: int) -> str:
    """*html* with *count* conversations' tabs in the console, as the page's script adds them."""
    script = ('<script>var strip = document.querySelector("#console [role=tablist]");'
              f'for (var i = 0; i < {count}; i++) {{'
              'var tab = document.createElement("button"); tab.type = "button"; tab.className = "tab conversation-tab";'
              'tab.setAttribute("role", "tab"); var icon = document.createElement("span");'
              'icon.className = "activity activity-working"; icon.textContent = "\u25d0";'
              'var label = document.createElement("span"); label.className = "label";'
              'label.textContent = "Why the nightly backup job of the photo library fails, number " + i;'
              'tab.append(icon, label); strip.appendChild(tab); }</script>')
    return html.replace("</main>", "</main>" + script, 1)


def test_the_tabs_added_for_the_layout_test_are_there() -> None:
    """Or the test below measures a page without them, and passes for nothing."""
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "page.html"
        page.write_text(with_conversation_tabs(standalone(context()), 8), encoding="utf-8")
        dom = subprocess.run([CHROME, "--headless", "--disable-gpu", "--dump-dom", "--no-sandbox",
                              "--virtual-time-budget=2000", page.as_uri()],
                             capture_output=True, text=True, timeout=90).stdout
    assert dom.count('class="tab conversation-tab"') == 8


@pytest.mark.parametrize("width", sorted(WIDTHS))
def test_many_conversation_tabs_scroll_rather_than_widen_the_page(width: str) -> None:
    """The console's tabs stay on one line that scrolls sideways, on a phone too."""
    found = probe(with_conversation_tabs(standalone(context()), 8), WIDTHS[width])
    assert not found, f"at {width}:\n  " + "\n  ".join(found[:8])


def test_the_probe_can_see_a_page_too_wide() -> None:
    """A page with a 2000px-wide element must be reported, or every pass above means nothing."""
    html = standalone(context()).replace("</main>", '<div class="detail">' + "x" * 400 + "</div></main>")
    html = html.replace("</head>", "<style>.detail{overflow-wrap:normal !important;white-space:nowrap}</style></head>")
    assert probe(html, WIDTHS["phone"]), "the probe found nothing wrong with an over-wide page"


def test_the_probe_can_see_buttons_out_of_line() -> None:
    """A button pushed down, or a row's actions short of the edge, must be reported."""
    pushed = standalone(context()).replace("</head>", "<style>.row > .actions > form button{margin-top:9px}</style></head>")
    assert any("out of line" in fault for fault in probe(pushed, WIDTHS["desktop"]))
    short = standalone(context()).replace("</head>", "<style>.row > .actions{margin-right:40px}</style></head>")
    assert any("right edge" in fault for fault in probe(short, WIDTHS["desktop"]))


UI = ROOT / "ui/node_modules"
VENDORED = {
    "xterm.js": UI / "@xterm/xterm/lib/xterm.js",
    "xterm.css": UI / "@xterm/xterm/css/xterm.css",
    "xterm-addon-fit.js": UI / "@xterm/addon-fit/lib/addon-fit.js",
}


def in_a_real_browser(ctx: dict, *, drive: str = "", after_upload: dict | None = None, version: str | None = None,
                      ) -> tuple[dict, list[tuple[str, str, dict[str, str]]], set[str]]:
    """Serve the real page with the real headers and scripts, let interact_probe.js drive it.

    *drive* picks a part of the probe, and *after_upload* is the page once
    something has been uploaded, with *version* as the one its status then gives
    for the conversations box, if not the page's own. Returns what the probe saw, every request that
    reached the server as (method, path, form fields), and the paths manager.js
    sent as a fetch.
    """
    missing = [name for name, path in VENDORED.items() if not path.is_file()]
    if missing:
        if os.environ.get("OPSBOX_REQUIRE_BROWSER"):
            pytest.fail(f"the terminal isn't vendored ({', '.join(missing)}): run npm ci --ignore-scripts in ui/")
        pytest.skip("the terminal isn't vendored into ui/node_modules")
    files = {name: path.read_bytes() for name, path in VENDORED.items()}
    for name in ("manager.css", "manager.js", "icon.svg"):
        files[name] = (STATIC / name).read_bytes()
    files["interact_probe.js"] = (Path(__file__).parent / "interact_probe.js").read_bytes()
    def with_probe(context: dict) -> bytes:
        return render.page(context).replace(
            "</body>", f'<script src="/static/interact_probe.js" data-drive="{drive}"></script></body>'
        ).encode()

    page = with_probe(ctx)
    page_after_upload = with_probe(after_upload) if after_upload else page
    # With a terminal query in it, as old output can have: xterm answers those as
    # if typed, and replaying this after a reload must not type anything.
    greeting = base64.b64encode(b"\x1b[32mhello from the console\x1b[0m\x1b[c\x1b[6n\r\n").decode()
    reset = f"retry: 600000\nevent: reset\ndata: {greeting}\n\n".encode()
    streams = {"/console": 0, "/codex/console": 0, "/shell/stream": 0}
    held = lambda now: {
        row["id"]: {"state": row["held"]["state"],
                    "symbol": render.conversation_status(row["held"]["state"])[0],
                    "word": render.conversation_status(row["held"]["state"])[1],
                    "activity": row["held"].get("activity")}
        for row in now.get("conversations", {}).get("rows", []) if row["held"]
    }
    status = {
        "box": {"loggedIn": True},
        "rc": {"state": "asking", "symbol": "?", "word": "Waiting for you", "detail": "", "question": "Enable Remote Control? (y/n)"},
        "codex": {"state": "running", "symbol": "●", "word": "Running", "detail": "Codex Remote Control connected."},
        "codexSignedIn": bool(ctx.get("codex_signed_in")),
        "login": {"active": False},
        "shell": {"open": True},
        # What the page was rendered with, so nothing reloads it mid-measurement.
        "conversations": held(ctx),
        "conversationsVersion": render.conversations_version(ctx),
        "codexConversations": {
            row["id"]: {"activity": row["activity"]}
            for row in (ctx.get("codex_conversations") or {}).get("rows", []) if row.get("activity")
        },
    }
    later = after_upload or ctx
    status_after_upload = status | {"conversations": held(later),
                                    "conversationsVersion": version or render.conversations_version(later)}
    # A conversation whose console the server ends: Claude Code's each time, Codex's the first time.
    ending = {row["id"] for row in ctx.get("conversations", {}).get("rows", []) if (row["held"] or {}).get("ends")}
    ending |= {row["id"] for row in (ctx.get("codex_conversations") or {}).get("rows", []) if row.get("ends")}
    # A Codex conversation whose open is answered only once its close has come: its tab closed while it opened.
    closed_while_opening = {row["id"]: threading.Event()
                            for row in (ctx.get("codex_conversations") or {}).get("rows", []) if row.get("closed_while_opening")}
    seen: list[tuple[str, str, dict[str, str]]] = []
    fetched: set[str] = set()

    class Serve(http.server.BaseHTTPRequestHandler):
        def reply(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            for header, value in web.SECURITY_HEADERS.items():
                self.send_header(header, value)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            seen.append(("GET", self.path, {}))
            name = self.path.removeprefix("/static/")
            uploaded = any(entry[:2] == ("POST", "/files") for entry in seen)
            if self.path in ("/", "/?conversations=all"):
                self.reply(200, page_after_upload if uploaded else page, "text/html; charset=utf-8")
            elif self.path.startswith("/static/") and name in files:
                kinds = {".css": "text/css", ".svg": "image/svg+xml"}
                self.reply(200, files[name], kinds.get(Path(name).suffix, "text/javascript"))
            elif self.path.startswith(("/conversations/console?", "/codex/conversations/console?")):
                conversation = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)["id"][0]
                ends = conversation in ending
                if self.path.startswith("/codex/"):
                    ending.discard(conversation)
                self.reply(200, reset + (b"event: end\ndata: \n\n" if ends else b""), "text/event-stream")
            elif self.path in streams:
                streams[self.path] += 1
                if self.path == "/console" and streams[self.path] == 2:
                    # A proxy during a restart, say: EventSource doesn't retry this.
                    self.reply(503, b"", "text/plain")
                elif self.path == "/shell/stream" and streams[self.path] == 2:
                    self.reply(200, reset + b"event: end\ndata: \n\n", "text/event-stream")
                else:
                    self.reply(200, reset, "text/event-stream")
            else:
                self.reply(200, json.dumps(status_after_upload if uploaded else status).encode(), "application/json")

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            kind = self.headers.get("Content-Type", "")
            if kind.startswith("multipart/form-data"):
                # By the real parser: what a real browser sends has to suit it.
                parts = web._multipart(kind, body) or {}
                fields = {name: value.decode() for name, value in parts.items()}
            else:
                pairs = urllib.parse.parse_qs(body.decode(), keep_blank_values=True)
                fields = {name: values[0] for name, values in pairs.items()}
            seen.append(("POST", self.path, fields))
            if self.headers.get("X-Opsbox-Fetch") == "1":
                fetched.add(self.path)
            if fields.get("id") in closed_while_opening:
                if self.path == "/codex/conversations/console/close":
                    closed_while_opening[fields["id"]].set()
                elif self.path == "/codex/conversations/console/open":
                    closed_while_opening[fields["id"]].wait(10)
            refusal = None
            if "refused" in fields.get("path", ""):
                refusal = "That's where the manager keeps its own files."
            elif fields.get("path") == "":
                refusal = "Say where the file goes, such as ~/.kube/config."
            elif fields.get("file") == "refuse-me":
                refusal = "That file is empty."
            if self.path == "/codex/pair":
                self.reply(200, b'{"code": "TEST-PAIR"}', "application/json")
            elif refusal:
                self.reply(400, json.dumps({"error": refusal}).encode(), "application/json")
            elif "signedout" in fields.get("path", ""):
                self.reply(403, b"Sign in first, then try again.", "text/plain")
            elif "dropped" in fields.get("path", ""):
                self.connection.shutdown(socket.SHUT_RDWR)
                self.close_connection = True
            else:
                self.reply(204, b"", "text/plain")

        def log_message(self, *args: object) -> None:
            pass

    class Server(http.server.ThreadingHTTPServer):
        # As in the real one. A page load is a burst of connections, and the default
        # of 5 can reset some: manager.js never arrives, and the probe never finishes.
        request_queue_size = 128

    server = Server(("127.0.0.1", 0), Serve)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        out = subprocess.run(
            [CHROME, "--headless", "--disable-gpu", "--dump-dom", "--no-sandbox", "--window-size=1200,900",
             "--virtual-time-budget=40000", f"http://127.0.0.1:{server.server_address[1]}/"],
            capture_output=True, text=True, timeout=90,
        ).stdout
    finally:
        server.shutdown()
        server.server_close()
    marker = out.find("VC{")
    assert marker >= 0, f"the probe did not finish; the server saw {[entry[:2] for entry in seen]}"
    return json.loads(unescape(out[marker + 2:out.find("</title>", marker)])), seen, fetched


def test_the_page_in_a_real_browser() -> None:
    """The real scripts, under the real Content-Security-Policy, doing what a person does.

    The layout tests strip the scripts, so none of this shows there: the first
    CSP blocked the <style> elements xterm.js writes, and the console lost its
    colours and its columns. And "the console takes input" is only true if
    keystrokes really leave the browser, with the token, in order.
    """
    report, seen, fetched = in_a_real_browser(context())
    posts = [(path, fields) for method, path, fields in seen if method == "POST"]
    paths = [path for path, _fields in posts]
    token = "c" * 64

    assert report["violations"] == [], report["violations"]
    # Styled: monospace, and not the black a blocked theme leaves on a near-black ground.
    assert "mono" in report["font"].lower() or "courier" in report["font"].lower(), report["font"]
    assert report["color"] != "rgb(0, 0, 0)", report["color"]

    # The confirm is a popup, in the form's words, and Cancel sends nothing.
    assert report["dialogOpen"] is True
    assert report["dialogText"].startswith("Remove the SSH key?")
    assert report["dialogOk"] == "Remove"
    assert report["closedByCancel"] is True
    assert "/ssh/remove" not in paths

    # Typing in the console reaches Remote Control.
    # Exactly that: answers to the terminal queries in the replayed output aren't typing.
    assert [fields for path, fields in posts if path == "/console/input"] == [{"csrf": token, "data": "y"}]
    # The terminal told the server its size.
    resized = [fields for path, fields in posts if path == "/console/resize"]
    assert resized and int(resized[0]["cols"]) > 20 and resized[0]["csrf"] == token

    # The poll brought the question without a reload, and Yes went by fetch.
    assert report["question"] == "Enable Remote Control? (y/n)"
    assert report["word"] == "Waiting for you"
    assert "state-asking" in report["stateClass"]
    assert ("/rc/answer", {"csrf": token, "answer": "yes", "question": "Enable Remote Control? (y/n)"}) in posts
    assert "/rc/answer" in fetched, "a button that should leave the terminal alone sent a plain form"
    assert [path for method, path, _f in seen if method == "GET" and path == "/"] == ["/"], "the page was reloaded"

    # The Shell tab opens this browser's shell, streams it, and takes typing too.
    assert report["rcHidden"] is True and report["shellHidden"] is False and report["shellSelected"] == "true"
    assert report["actionsHidden"] is True
    opened = [fields for path, fields in posts if path == "/shell/open"]
    assert int(opened[0]["cols"]) > 20 and opened[0]["csrf"] == token
    # Typed, then away and back (the server says it has ended), a key that goes
    # nowhere, Enter for a new shell, and typing in that one.
    assert [fields["data"] for path, fields in posts if path == "/shell/input"] == ["z", "w"]
    assert len(opened) == 2
    assert seen.count(("GET", "/shell/stream", {})) == 3

    # A refused stream comes back with the next status: open, refused, open again.
    assert seen.count(("GET", "/console", {})) == 3

    # Confirmed, the form goes: the popup's own button is what sends it.
    assert any(path == "/env/remove" and fields.get("name") == "DOCKER_HOST" for path, fields in posts)


def uploads(seen: list[tuple[str, str, dict[str, str]]]) -> list[dict[str, str]]:
    """What reached the server's upload route, in order."""
    return [fields for method, path, fields in seen if method == "POST" and path == "/files"]


def test_controls_target_the_selected_provider_or_shell() -> None:
    report, requests, _ = in_a_real_browser(STATES["both-providers"], drive="providers")
    assert report["violations"] == []
    assert report["codexControls"] and report["shellControls"]
    assert report["codexDetailHidden"] and report["dismissedWhileCreating"]
    assert "TEST-PAIR" in report["pairCode"]
    assert report["dismissOnRight"] and report["dismissed"] and report["pairedAgain"] and report["clearedOnSwitch"]
    assert ("GET", "/codex/console", {}) in requests
    post_paths = [path for method, path, _ in requests if method == "POST"]
    assert "/codex/restart" in post_paths and "/rc/restart" not in post_paths
    assert "/shell/restart" in post_paths


def test_the_conversations_box_and_conversation_tabs() -> None:
    """The box: a tab per provider, folded and on Codex's tab after a reload. Console on a held
    conversation: a tab in the Console box, one per conversation, with what it's doing, kept
    through the reload. Close tab, Paste and Copy, and a tap that focuses the terminal."""
    ctx = copy.deepcopy(STATES["both-providers"])
    first, second = ctx["conversations"]["rows"][:2]
    second["held"]["activity"] = "working"
    report, requests, _ = in_a_real_browser(ctx, drive="conversations")
    assert report["violations"] == []
    assert report["opensFolded"] is True
    assert report["first"] == {"claudeShown": True, "codexShown": False}

    # A tab of its own, in view and typed into; Close tab in place of Stop and Restart.
    assert report["firstTab"]["tabs"] == [{"label": first["title"], "tooltip": first["title"], "selected": "true",
                                           "icon": None, "iconClass": "activity"}]
    assert report["firstTab"]["panes"] == [f"pane-conversation-{first['id']}"]
    assert report["firstTab"]["actions"] == ["Close tab"]
    assert 0 <= report["firstTab"]["consoleTop"] <= 80
    assert report["firstTab"]["focused"] == f"pane-conversation-{first['id']}"
    # The conversations box's own tabs leave the console alone.
    assert report["onCodex"] == {"codexShown": True, "claudeShown": False, "codexSelected": "true",
                                 "panes": [f"pane-conversation-{first['id']}"]}
    assert report["afterArrow"] == {"claudeShown": True, "focused": "conversations-tab-claude"}

    # A second conversation, working: Claude Code's working symbol and colour, and the word on hover.
    tabs = report["secondTab"]["tabs"]
    assert [tab["selected"] for tab in tabs] == ["false", "true"]
    assert tabs[1] == {"label": second["title"], "tooltip": f"{second['title']} \u2014 Working\u2026",
                       "selected": "true", "icon": "\u25d0", "iconClass": "activity activity-working"}
    # In a strip too narrow for every tab, it scrolls sideways to the new one.
    assert report["secondTab"]["stripScrolled"] is True
    assert report["secondTab"]["chosenInView"] is True
    # The first one's Console again goes to its tab.
    assert report["again"]["tabs"] == [[first["title"], "true"], [second["title"], "false"]]

    assert report["foldedTabsHidden"] is True
    assert report["folded"] == {"hidden": True, "expanded": "false"}
    # After the reload: both tabs back, and the one that was in view.
    assert report["afterReload"] == {"folded": True, "expanded": "false", "codexSelected": "true",
                                     "codexShown": True, "claudeShown": False,
                                     "tabs": [[first["title"], "false"], [second["title"], "true"]],
                                     "icons": [None, "\u25d0"],
                                     "panes": [f"pane-conversation-{second['id']}"],
                                     # Only conversations still open come back.
                                     "remembered": [f"conversation:{first['id']}", f"conversation:{second['id']}"]}
    assert report["unfolded"] is True
    assert report["confirmAsked"] is True and report["confirmDismissed"] is True

    # Copy shows the terminal's text; Paste sends to that conversation, as a paste.
    assert report["copy"]["open"] is True and "hello from the console" in report["copy"]["text"]
    assert report["pasteOpen"] is True and report["pasteClosed"] is True
    sent = [fields for method, path, fields in requests if method == "POST" and path == "/conversations/input"]
    assert any(fields.get("id") == second["id"] and "echo one\recho two" in fields.get("data", "") for fields in sent)
    # The Close dismissed before it stayed dismissed.
    assert not [path for method, path, _ in requests if method == "POST" and path == "/conversations/close"]

    # Close tab: gone, forgotten, and the console back on its first tab.
    assert report["afterClose"] == {"tabs": [first["title"]], "rcSelected": "true", "panes": ["pane-rc"],
                                    "remembered": [f"conversation:{first['id']}"]}
    assert report["tapped"] == "pane-rc" and report["swiped"] is None and report["longPressed"] is None
    assert report["pasteOnCodex"] is False and report["tappedCodex"] is None
    assert report["toolsShown"] is True
    assert [path for method, path, _ in requests if method == "GET" and path == "/"] == ["/", "/"]


@pytest.mark.parametrize("agreeing", [True, False], ids=["agreeing", "never-agreeing"])
def test_the_conversations_box_follows_the_box_in_place(agreeing: bool) -> None:
    """A chat begun in the app shows on a page that's already open, and one that has ended here leaves, with
    its console tab. Without a reload: what's typed, focused and unfolded stays. And were the status and the
    page never to agree on the version, the page is still fetched once, not with every poll."""
    ctx = copy.deepcopy(STATES["both-providers"])
    later = copy.deepcopy(ctx)
    ended, kept, past = (row["id"] for row in ctx["conversations"]["rows"][:3])
    fresh = "4fadae72-5061-4293-8e3f-4a5b6c7d8e9f"
    later["conversations"]["rows"][0]["held"] = None
    later["conversations"]["rows"].insert(0, {"id": fresh, "title": "Begun in the app", "folder": "~/workspace",
                                              "last_active": 1762500000, "held": None, "elsewhere": "app"})
    later["conversations"]["rows"].insert(0, {"id": "5" + fresh[1:], "title": "In a shell", "folder": "~/workspace",
                                              "last_active": 1762600000, "held": None, "elsewhere": "shell"})
    report, requests, _ = in_a_real_browser(ctx, drive="conversations-live", after_upload=later,
                                            version=None if agreeing else "never-the-page-s")
    assert report["violations"] == []
    assert report["before"] == {"open": [ended, kept], "consoles": [f"tab-conversation-{ended}"]}
    assert report["underDialog"] == {"open": [ended, kept], "asked": True}
    assert report["focusedBefore"] == past
    assert report["after"] == {"open": ["5" + fresh[1:], fresh, kept], "status": "\u25cfIn a shell", "consoles": [],
                               "pastOpen": True, "focused": [past, "Open"], "typed": "half typed", "folded": False}
    # The page, then once for the change, and never again.
    loads = [path for method, path, _ in requests if method == "GET" and path.partition("?")[0] == "/"]
    # The probe turned the page into Show all's: the list and its version are asked for as that from then on.
    assert loads == ["/"] + ["/?conversations=all"]
    polls = [path for method, path, _ in requests if path.startswith("/api/status")]
    assert polls[0] == "/api/status" and polls[-1] == "/api/status?conversations=all"


def test_the_conversations_box_is_folded_unless_the_page_itself_loaded_it_again() -> None:
    """Folded when opened or refreshed, however it was left; Show all and Open don't fold it mid-use, once each."""
    report, _, _ = in_a_real_browser(STATES["both-providers"], drive="conversations-folding")
    assert report["violations"] == []
    assert report["loads"] == ["folded", "folded", "unfolded", "unfolded", "folded", "folded"]


def test_codex_tabs_come_back_with_its_list() -> None:
    """Kept while Codex Remote Control was starting, back once an open page has its list, and then closed for good."""
    listed = copy.deepcopy(STATES["both-providers"])
    unlisted = listed | {"codex_conversations": None}
    name = "codex-conversation:" + listed["codex_conversations"]["rows"][0]["id"]
    report, _, _ = in_a_real_browser(unlisted, drive="conversations-kept", after_upload=listed)
    assert report["violations"] == []
    assert report["unlisted"] == {"tab": False, "saved": [name]}
    assert report["listed"] == {"tab": "tab-" + name.replace(":", "-"), "saved": [name]}
    assert report["closed"] == {"tab": False, "saved": []}


def test_codex_conversation_tabs() -> None:
    """Console on a Codex conversation: a tab of its own, opened on the box for this browser and typed into,
    marked with what Codex says it's doing. Ended, Enter opens it again; Close tab closes it on the box too.
    And a conversation that ends elsewhere leaves focus where it was."""
    ctx = copy.deepcopy(STATES["both-providers"])
    first, second = ctx["codex_conversations"]["rows"][:2]
    first.update(activity="working", ends=True)
    second.update(activity="error", closed_while_opening=True)
    # Rendered connecting; the status the page then asks for says running.
    ctx["codex_rc"]["state"] = "starting"
    claude = ctx["conversations"]["rows"][0]
    claude["held"]["ends"] = True
    # Then reloaded while Codex Remote Control isn't running: its conversations aren't listed.
    unlisted = copy.deepcopy(ctx)
    unlisted["codex_conversations"] = None
    report, requests, _ = in_a_real_browser(ctx, drive="codex-tabs", after_upload=unlisted)
    assert report["violations"] == []

    assert report["opened"]["tabs"] == [{
        "id": f"tab-codex-conversation-{first['id']}", "label": first["title"],
        "tooltip": f"{first['title']} \u2014 Working\u2026", "selected": "true",
        "icon": "\u25d0", "iconClass": "activity activity-working"}]
    # Each provider's tab shows its Remote Control's state, kept current: Claude Code was rendered
    # running and is now asking, Codex was rendered connecting and is now running.
    assert report["remote"] == [
        {"mark": "?", "markClass": "activity remote-asking", "tooltip": "Claude Code \u2014 Waiting for you",
         "label": "Claude Code, Waiting for you"},
        {"mark": "\u25cf", "markClass": "activity remote-running", "tooltip": "Codex \u2014 Running",
         "label": "Codex, Running"}]
    # Shell's icon is drawn, a square the size of the tab's text.
    icon = report["shellIcon"]
    assert icon["width"] == icon["height"] == icon["fontSize"] > 0
    # Typed into, so Paste is there; no badge, as the tab's mark says it all.
    assert report["opened"]["pasteShown"] is True and report["opened"]["statusHidden"] is True
    assert report["opened"]["actions"] == ["Close tab"]
    posted = [(path, fields) for method, path, fields in requests if method == "POST" and path.startswith("/codex/conversations/")]
    opens = [fields for path, fields in posted if path == "/codex/conversations/console/open"]
    # Opened, and opened again by Enter once the server had ended it; the key typed while ended went nowhere.
    # Opened again when the page came back from the background, in case the box had closed it meanwhile.
    # Then the second, and nothing more: not after the reload further on either.
    assert [fields["id"] for fields in opens] == [first["id"]] * 3 + [second["id"]]
    assert all(int(fields["cols"]) > 0 and int(fields["rows"]) > 0 for fields in opens)
    typed = [fields["data"] for path, fields in posted if path == "/codex/conversations/input" and fields["id"] == first["id"]]
    assert typed == ["w"]
    assert [path for method, path, _ in requests if method == "GET" and path.startswith("/codex/conversations/console?")][:2] == [
        f"/codex/conversations/console?id={first['id']}"] * 2

    # The second: stopped by an error, and its mark says so.
    assert report["second"][1]["iconClass"] == "activity activity-error" and report["second"][1]["icon"] == "!"
    assert report["second"][1]["tooltip"] == f"{second['title']} \u2014 Stopped by an error"
    # Close tab ends its console on the box, and focus goes back to a terminal. Closed while the box was
    # still opening it, so the close found nothing: the page closes it again once it's open.
    assert [fields["id"] for path, fields in posted if path == "/codex/conversations/console/close"] == [second["id"]] * 2
    assert report["afterClose"] == {"tabs": [first["title"]], "focused": "pane-rc",
                                    "remembered": [f"codex-conversation:{first['id']}"]}
    # A Claude Code conversation ended in the app: its tab goes, and focus stays in the field being typed in.
    assert report["endedElsewhere"] == {"tabs": [first["title"]], "focused": "file-path"}

    # Reloaded while Codex isn't listing: no tab for a conversation that can't be checked,
    # but the page keeps its name, through a save, for when Codex is back.
    assert report["unlisted"] == {"tabs": [], "remembered": [f"codex-conversation:{first['id']}"]}
    other = [row for row in ctx["conversations"]["rows"] if row["held"]][1]
    assert report["unlistedSaved"] == [f"conversation:{other['id']}", f"codex-conversation:{first['id']}"]


def upload_page() -> dict:
    return context(
        files=[{"path": "~/.kube/config", "size": 5512, "uploaded": 1762400000}],
    )


def sent_to(sent: list[dict[str, str]], path: str) -> list[dict[str, str]]:
    """What was sent for one path."""
    return [fields for fields in sent if fields["path"] == path]


def test_uploading_in_a_real_browser() -> None:
    """Several files, a whole folder, refusals, and Replace: each file its own request."""
    report, seen, fetched = in_a_real_browser(upload_page(), drive="uploads")
    assert report["violations"] == []
    sent = uploads(seen)
    paths = [fields["path"] for fields in sent]
    assert "/files" in fetched
    assert all(fields["csrf"] == "c" * 64 for fields in sent)

    # Before anything is chosen.
    assert report["heading"] == "Upload files"
    assert report["nativeHidden"] is True
    assert report["buttons"] == ["Choose files", "Choose folder"]
    assert report["pickersShown"] is True
    assert report["nothing"] == "Nothing chosen"
    assert report["fileLabel"] == "Files"
    assert report["buttonsLineUp"] is True
    assert report["listScrolls"] == "auto"
    assert report["resultHidden"] is True
    assert report["emptyOpensDialog"] is True
    assert report["folderPickerClicked"] is True
    assert report["filesPickerClicked"] is True

    # One file: the path names the file itself, and the result shows by the form.
    assert report["onePicked"] == "a.txt"
    assert report["onePath"] == "~/a.txt"
    assert report["oneLabel"] == "Path on the box"
    assert report["oneResult"] == "Uploaded."
    assert report["resultInView"] is True
    one = sent_to(sent, "~/renamed.txt")
    assert one and one[0]["file"] == "one" and "folder" not in one[0]

    # A new choice clears the last result, and the path follows it until it's typed over.
    assert report["resultAfterChoice"] == ""
    assert report["followsChoice"] == "~/"
    assert report["keepsTyped"] == "~/mine/"

    # Several: the path is a folder, with or without its slash.
    assert report["manyPicked"] == "2 files"
    assert report["manyPath"] == "~/"
    assert report["manyLabel"] == "Folder on the box"
    assert sent_to(sent, "~/.kube/b.txt") and sent_to(sent, "~/.kube/c.txt")
    assert "folder" not in sent_to(sent, "~/.kube/b.txt")[0]
    assert report["manyResult"] == "Uploaded 2 files."
    assert report["progress"][:2] == ["Uploading 1 of 2\u2026", "Uploading 2 of 2\u2026"]
    # While it ran, nothing could change what was being sent, and leaving warned.
    assert report["busyPickers"] is True
    assert report["busyPath"] is True
    assert report["leavingWarned"] is True
    assert report["replacedMidUpload"] is False
    # Then the list came back without a reload, and nothing stayed chosen.
    assert report["listRefreshed"] is True
    assert report["consoleKept"] is True
    assert report["manyPathAfter"] == ""
    assert report["manyPickedAfter"] == "Nothing chosen"
    assert report["uploadLabelAfter"] == "Upload"
    assert report["idleAgain"] is True
    assert report["leavingAfter"] is False

    # A folder keeps its own name and its structure, and its empty files.
    assert report["folderPicked"] == "box: 2 files"
    assert sent_to(sent, "~/backup/box/one.txt")[0]["folder"] == "1"
    empty = sent_to(sent, "~/backup/box/sub/empty")[0]
    assert empty["folder"] == "1" and empty["file"] == ""

    # Refusals: the rest still go, the reasons say which file, and what was saved is listed.
    assert sent_to(sent, "~/refused/x") and sent_to(sent, "~/fine")
    assert report["refusedResult"] == "Uploaded 1 of 2. ~/refused/x: That's where the manager keeps its own files."
    assert report["refusedBad"] is True
    assert report["partialPicked"] == "Nothing chosen"
    assert report["partialPath"] == ""
    assert report["partialRedrawn"] is True

    assert report["confirmOpen"] is True
    assert report["keptUnderConfirm"] is True

    # Over the limit it's never sent, and said as files.py says it; at the limit it goes.
    assert not sent_to(sent, "~/huge")
    assert report["hugeResult"] == "~/huge: That file is over the 1 MiB limit."
    assert report["hugeKept"] == "huge"
    assert sent_to(sent, "~/exact")

    reason = "That's where the manager keeps its own files."
    assert report["manyRefusedResult"] == " ".join(f"~/refused/{n}: {reason}" for n in (1, 2, 3)) + " And 2 more."
    assert report["oneInFolder"] == "dropped: 1 file"
    assert report["droppedResult"] == "~/dropped/x: Couldn't be sent."

    # Too many is refused before anything starts, and what was chosen before stays.
    assert report["tooManyResult"] == "That's 1001 files, and the page takes 1000 at a time."
    assert report["tooManyKeptPicked"] == "keep.txt"
    assert report["tooManyKeptPath"] == "~/kept.txt"

    # Nowhere to go: several files aren't sent, and one file's refusal has no stray colon.
    assert report["blankResult"] == "Say where they go, such as ~/.kube/."
    assert not [path for path in paths if "blank-" in path]
    assert report["blankOneResult"] == "Say where the file goes, such as ~/.kube/config."

    # Signed out partway: stops, rather than failing the same way a hundred times.
    assert sent_to(sent, "~/signedout/1") and not sent_to(sent, "~/signedout/2")
    assert report["signedOutResult"] == "~/signedout/1: Sign in first, then try again."

    # Replace: one file, to that row's path, with no further step, and what was chosen stays.
    assert report["replaceMultiple"] is False
    assert report["multipleAfterReplace"] is True
    assert [fields for fields in sent_to(sent, "~/.kube/config") if fields["file"] == "new"]
    assert report["pendingPicked"] == "2 files"
    assert report["pendingPath"] == "~/dest/"
    assert sent_to(sent, "~/dest/d1") and sent_to(sent, "~/dest/d2")

    # A refused Replace leaves nothing for the next Upload to send.
    assert report["refusedReplaceResult"] == "~/.kube/config: That file is empty."
    assert report["refusedReplacePath"] == ""
    assert report["refusedReplacePicked"] == "Nothing chosen"
    assert report["refusedReplaceOpensDialog"] is True
    assert len([fields for fields in sent if fields["file"] == "refuse-me"]) == 1

    # Replace, then cancel: nothing lost, and the next choice is an ordinary one.
    assert report["cancelMultiple"] is True
    assert report["cancelPath"] == "~/cancelled/"
    assert report["cancelPicked"] == "2 files"
    assert report["afterCancelPicked"] == "after-cancel"
    assert report["noCancelPicked"] == "no-cancel"
    assert not [fields for fields in sent if fields["file"] in ("f", "g")]

    # A browser with no folder picker, and a folder with no files.
    assert report["plainFromFolder"] == "plain.txt"
    assert report["plainFromFolderLabel"] == "Path on the box"
    assert report["emptyFolderResult"] == "That folder has no files."


def test_a_first_upload_shows_its_row() -> None:
    """From an empty list, the page's list is redrawn from what the server says now."""
    after = context(files=[{"path": "~/.kube/config", "size": 1, "uploaded": 1762400000}])
    report, _seen, _fetched = in_a_real_browser(context(files=[]), drive="first-upload", after_upload=after)
    assert report["violations"] == []
    assert report["emptyBefore"] is True
    assert report["emptyAfter"] is False
    assert report["firstRow"] == "~/.kube/config"


def test_pasting_the_code_finishes_signing_in() -> None:
    """The code can't be fetched automatically, so a paste is the last step: nothing else to click."""
    report, seen, _fetched = in_a_real_browser(STATES["signing-in"])
    assert report["violations"] == [] and report["pasted"] is True
    assert ("POST", "/signin/code", {"csrf": "p" * 43, "code": "pasted-code-123"}) in seen
    # It says it's working: with no button pressed, nothing else would.
    assert report["finishText"] == "Signing in\u2026" and report["finishDisabled"] is True


def test_codex_finish_survives_an_in_flight_status_401() -> None:
    """The old session becomes invalid while the upgrade's response is in flight."""
    report, seen, _fetched = in_a_real_browser(STATES["adding-codex"], drive="codex-finish")
    assert report == {"violations": [], "finishSubmitted": True, "stayedOnPage": True}
    assert [entry[:2] for entry in seen].count(("GET", "/")) == 1
