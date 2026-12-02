"""A stdio app server fixture with a synthetic native credential cache."""
import base64
import json
import os
import sys
from pathlib import Path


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
        (host / "auth.json").write_text(json.dumps(credentials))
        send({"id": request_id, "result": {"type": "chatgptDeviceCode", "verificationUrl": "https://auth.openai.com/codex/device",
                                          "userCode": "TEST-CODE", "loginId": "login-1"}})
        send({"method": "account/login/completed", "params": {"loginId": "login-1", "success": True}})
