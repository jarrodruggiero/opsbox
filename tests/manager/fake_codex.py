"""A stdio app server fixture with a synthetic native credential cache."""
import base64
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
if args and args[0] != "app-server" or args == ["app-server", "daemon", "disable-remote-control"]:
    if log := os.environ.get("FAKE_CODEX_COMMAND_LOG"):
        with open(log, "a") as log_file:
            log_file.write(" ".join(args) + "\n")
    if args[:2] == ["remote-control", "start"]:
        if os.environ.get("FAKE_CODEX_SLOW_START"):
            time.sleep(30)
        if os.environ.get("FAKE_CODEX_BAD_START"):
            print("temporary connection failure", file=sys.stderr)
            sys.exit(1)
        print(json.dumps([] if os.environ.get("FAKE_CODEX_BAD_JSON") else {"status": "connected"}))
    elif args[:2] == ["remote-control", "pair"]:
        if os.environ.get("FAKE_CODEX_BAD_PAIR"):
            print("TEST-PRIVATE-PAIR", file=sys.stderr)
            sys.exit(1)
        print(json.dumps({"manualPairingCode": "TEST-PAIR"}))
    elif args[:2] == ["remote-control", "stop"]:
        print(json.dumps({"status": "stopped"}))
    elif args[:2] == ["app-server", "daemon"]:
        print("Disabled.")
    elif args[:1] == ["resume"]:
        # Codex's terminal UI for a conversation: how it was started, as one
        # line of JSON, then each line typed, until its terminal hangs up.
        print(json.dumps({"argv": args, "cwd": os.getcwd(), "home": os.environ.get("CODEX_HOME"),
                          "page": os.environ.get("FROM_THE_PAGE"), "openai": os.environ.get("OPENAI_API_KEY"),
                          "term": os.environ.get("TERM")}), flush=True)
        if os.environ.get("FAKE_CODEX_RESUME_EXIT"):
            sys.exit(0)
        for typed in sys.stdin:
            print("typed: " + typed.strip(), flush=True)
    else:
        sys.exit(2)
    sys.exit(0)


def send(message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


for line in sys.stdin:
    request = json.loads(line)
    request_id = request.get("id")
    if request["method"] == "initialize":
        send({"id": request_id, "result": {"userAgent": "fake"}})
    elif request["method"] == "account/login/start":
        assert request["params"] == {"type": "chatgptDeviceCode"}
        host = Path(os.environ["CODEX_HOME"])
        assert host == Path.cwd() and host.parent.name == "codex"
        workspace = os.environ.get("FAKE_CODEX_WORKSPACE", "workspace-1")
        claims = {"https://api.openai.com/auth": {"chatgpt_user_id": "user-1", "chatgpt_account_id": workspace}}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        credentials = {"auth_mode": "chatgpt", "tokens": {"id_token": f"test.{payload}.signature", "account_id": workspace}}
        cache = "pending-auth.json" if os.environ.get("FAKE_CODEX_DEFER_CACHE") else "auth.json"
        (host / cache).write_text(json.dumps(credentials))
        send({"id": request_id, "result": {"type": "chatgptDeviceCode", "verificationUrl": "https://auth.openai.com/codex/device",
                                          "userCode": "TEST-CODE", "loginId": "login-1"}})
        send({"method": "account/login/completed", "params": {"loginId": "login-1", "success": True}})
