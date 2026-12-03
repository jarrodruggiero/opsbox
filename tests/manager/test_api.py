"""Exercise the provisioning contract over HTTP, without a browser login."""
from __future__ import annotations

import json
import ipaddress
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from types import SimpleNamespace

import pytest
from webtest import Browser, raw, serve_box, sign_in

from opsbox.manager.files import DEFAULT_MAX_FILE_SIZE
from opsbox.manager.api import _secure_transport

PREFIX = "/api/v1"
TOKEN = "abc123" * 11
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def provisioned_box(tmp_path, monkeypatch, fake_claude):
    token_path = tmp_path / "token"
    token_path.write_text(TOKEN + "\n")
    token_path.chmod(0o600)
    monkeypatch.setenv("OPSBOX_API_TOKEN_FILE", str(token_path))
    for box in serve_box(tmp_path, monkeypatch, mode=None):
        yield box, token_path


def call(client, method, path, *, data=None, content_type=None, auth=AUTH):
    headers = dict(auth)
    if content_type:
        headers["Content-Type"] = content_type
    return client.request(method, PREFIX + path, headers=headers, body=data)


def put_bytes(client, path, value):
    return call(client, "PUT", "/files/" + path, data=value, content_type="application/octet-stream")


def put_env(client, name, value, **options):
    data = json.dumps({"value": value, **options}).encode()
    return call(client, "PUT", "/environment/" + name, data=data, content_type="application/json")


def test_provisioning_is_disabled_by_default_even_with_an_interactive_session(box):
    client = Browser(box.port)
    assert sign_in(client).status == 303
    assert call(client, "GET", "/ssh-key").status == 404
    assert call(client, "GET", "/limits").status == 404


def test_auth_host_allowlist_and_token_rotation(provisioned_box, capsys):
    box, token_path = provisioned_box
    client = Browser(box.port)
    response = call(client, "PUT", "/ssh-key", auth={})
    assert response.status == 401 and response.headers["WWW-Authenticate"].startswith("Bearer ")
    assert not (box.home / ".ssh").exists()
    assert call(client, "GET", "/ssh-key", auth={"Authorization": "Bearer " + "w" * 64}).status == 401
    assert call(Browser(box.port, host="other.example"), "GET", "/ssh-key").status == 421
    assert client.get("/api/status", headers=AUTH).status == 401
    assert client.post("/shell/open", {"cols": 80, "rows": 24}, headers=AUTH).status == 403
    before = json.loads(put_env(client, "TOKEN_EXAMPLE", "only-on-the-box").body)
    replacement = "xyz789" * 11
    staged = token_path.with_suffix(".new")
    staged.write_text(replacement + "\n")
    staged.replace(token_path)
    assert call(client, "GET", "/environment/TOKEN_EXAMPLE").status == 401
    after = call(client, "GET", "/environment/TOKEN_EXAMPLE", auth={"Authorization": "bearer " + replacement})
    assert json.loads(after.body) == before
    logs = capsys.readouterr().err
    assert TOKEN not in logs and replacement not in logs and "only-on-the-box" not in logs


def test_unusable_tokens_return_the_same_unauthorized_response(provisioned_box):
    box, token_path = provisioned_box
    client = Browser(box.port)
    bad = call(client, "GET", "/limits", auth={})
    for value in ("x" * 32, "x" * 64, None):
        if value is None:
            token_path.unlink()
        else:
            token_path.write_text(value)
        response = call(client, "GET", "/limits", auth=AUTH if value is None else {"Authorization": "Bearer " + value})
        assert response.status == bad.status == 401 and response.body == bad.body


def test_forwarded_https_requires_the_configured_proxy_peer():
    headers = Message()
    headers["X-Forwarded-Proto"] = "https"
    request = SimpleNamespace(
        client_address=("192.0.2.10", 1234), headers=headers,
        manager=SimpleNamespace(config=SimpleNamespace(api_trusted_tls_proxies=frozenset(
            {ipaddress.ip_address("192.0.2.20"), ipaddress.ip_address("192.0.2.21")}))),
    )
    assert not _secure_transport(request)
    for proxy in ("192.0.2.20", "192.0.2.21"):
        request.client_address = (proxy, 1234)
        assert _secure_transport(request)
    headers["X-Forwarded-Proto"] = "http"
    assert not _secure_transport(request)
    request.client_address = ("127.0.0.1", 1234)
    assert _secure_transport(request)


def test_file_lifecycle_and_drift_without_returning_bytes(provisioned_box):
    box, _ = provisioned_box
    client = Browser(box.port)
    target = "/files/.talos/%63onfig"
    data = b"binary-secret\x00\xff\n"
    first = put_bytes(client, ".talos/%63onfig", data)
    assert first.status == 200 and data not in first.body
    entry = json.loads(first.body)
    assert entry == {"path": ".talos/config", "size": len(data), "revision": entry["revision"]}
    file = box.home / ".talos/config"
    assert file.read_bytes() == data and file.stat().st_mode & 0o777 == 0o600
    inode = file.stat().st_ino
    assert put_bytes(client, ".talos/%63onfig", data).body == first.body
    assert file.stat().st_ino == inode
    assert call(client, "GET", target).body == first.body
    file.write_bytes(b"changed in a shell")
    changed = json.loads(call(client, "GET", target).body)
    assert changed["revision"] != entry["revision"]
    assert put_bytes(client, ".talos/%63onfig", b"").status == 200
    assert file.read_bytes() == b""
    assert call(client, "DELETE", target).status == 204
    assert call(client, "DELETE", target).status == 204
    assert call(client, "GET", target).status == 404
    assert not file.exists()


def test_file_limit_is_discoverable_and_only_restricts_uploads(provisioned_box):
    box, _ = provisioned_box
    client = Browser(box.port)
    assert call(client, "GET", "/limits", auth={}).status == 401
    assert call(client, "PUT", "/limits").headers["Allow"] == "GET"
    assert json.loads(call(client, "GET", "/limits").body) == {"max_file_size_bytes": DEFAULT_MAX_FILE_SIZE}

    limit = DEFAULT_MAX_FILE_SIZE + 1
    box.manager.config.max_file_size_bytes = limit
    assert json.loads(call(client, "GET", "/limits").body) == {"max_file_size_bytes": limit}
    uploaded = put_bytes(client, ".talos/config", b"x" * limit)
    assert uploaded.status == 200
    assert json.loads(uploaded.body)["size"] == limit

    box.manager.config.max_file_size_bytes = 3
    assert call(client, "GET", "/files/.talos/config").body == uploaded.body
    rejected = put_bytes(client, ".talos/config", b"abcd")
    assert rejected.status == 413 and b"3 byte upload limit" in rejected.body
    assert call(client, "GET", "/files/.talos/config").body == uploaded.body
    assert put_bytes(client, ".talos/config", b"abc").status == 200
    assert call(client, "DELETE", "/files/.talos/config").status == 204


def test_files_preserve_protected_paths_and_only_delete_managed_uploads(provisioned_box):
    box, _ = provisioned_box
    client = Browser(box.port)
    original = box.home / "unmanaged"
    original.write_bytes(b"keep")
    assert call(client, "GET", "/files/unmanaged").status == 400
    assert call(client, "DELETE", "/files/unmanaged").status == 400
    assert original.read_bytes() == b"keep"
    (box.home / ".kube").mkdir()
    (box.home / ".kube/config").symlink_to(original)
    for path in (
        "%2e%2e/unmanaged", ".kube/config", ".config/opsbox/manager/owner",
        ".ssh/id_ed25519", ".ssh/id_ed25519.pub", ".bashrc", ".codex/auth.json", ".claude/settings.json",
        ".terraform.d/plugins/binary", "%ff", "%zz",
    ):
        assert put_bytes(client, path, b"refuse").status == 400, path
    assert original.read_bytes() == b"keep"


def test_file_provisioning_refuses_executable_credentials(provisioned_box):
    box, _ = provisioned_box
    client = Browser(box.port)
    kubeconfig = b"apiVersion: v1\nkind: Config\n"
    tfcredentials = b'{"credentials":{"app.terraform.io":{"token":"test"}}}'
    paths = ((".kube/config", kubeconfig, b"users: [{user: {ExEc: {command: example}}}]"),
             (".terraform.d/credentials.tfrc.json", tfcredentials, b'{"credentials_helper":{"example":{}}}'))
    for path, allowed, denied in paths:
        assert put_bytes(client, path, allowed).status == 200
        assert put_bytes(client, path, denied).status == 400
        assert (box.home / path).read_bytes() == allowed


def test_environment_updates_are_shared_and_secret_values_stay_on_the_box(provisioned_box):
    box, _ = provisioned_box
    client = Browser(box.port)
    name = "TEST_TOKEN"
    response = put_env(client, name, "super-secret", hidden=False)
    assert response.status == 200
    info = json.loads(response.body)
    assert info["hidden"] is True and set(info) == {"name", "hidden", "revision"}
    assert b"super-secret" not in response.body
    assert call(client, "GET", f"/environment/{name}").body == response.body
    env_file = box.home / ".config/opsbox/env"
    assert f"{name}=super-secret" in env_file.read_text()
    updated = put_env(client, name, "new-secret")
    assert json.loads(updated.body)["revision"] != info["revision"]
    assert put_env(client, "HOME", "/unsafe").status == 400
    for name in ("BASH_ENV", "LD_PRELOAD", "HTTPS_PROXY", "GIT_SSH_COMMAND", "OPSBOX_CONFIG", "NODE_OPTIONS"):
        assert put_env(client, name, "denied").status == 400
    name = "TEST_TOKEN"
    assert put_env(client, "OTHER", "multiline\nvalue").status == 400
    assert call(client, "DELETE", f"/environment/{name}").status == 204
    assert call(client, "DELETE", f"/environment/{name}").status == 204
    assert call(client, "GET", f"/environment/{name}").status == 404


def test_ssh_ensure_is_idempotent_and_returns_only_the_active_public_key(provisioned_box):
    box, _ = provisioned_box
    client = Browser(box.port)
    assert call(client, "GET", "/ssh-key").status == 404
    with ThreadPoolExecutor(max_workers=3) as executor:
        responses = list(executor.map(lambda _: call(Browser(box.port), "PUT", "/ssh-key"), range(3)))
    assert all(response.status == 200 and response.body == responses[0].body for response in responses)
    info = json.loads(responses[0].body)
    private = box.home / ".ssh/id_ed25519"
    public = private.with_suffix(".pub")
    assert private.stat().st_mode & 0o777 == 0o600
    fingerprint = subprocess.check_output(["/usr/bin/ssh-keygen", "-lf", public], text=True).split()[1]
    assert info == {"public_key": " ".join(public.read_text().split()[:2]), "fingerprint": fingerprint}
    # Accidentally uploading a private key as .pub must not change the response.
    public.write_bytes(private.read_bytes())
    assert call(client, "GET", "/ssh-key").body == responses[0].body
    assert call(client, "DELETE", "/ssh-key").status == 204
    assert call(client, "DELETE", "/ssh-key").status == 204
    assert not private.exists() and not public.exists()
    assert call(client, "GET", "/ssh-key").status == 404


def test_api_rejects_wrong_methods_bad_framing_and_truncated_uploads(provisioned_box):
    box, _ = provisioned_box
    client = Browser(box.port)
    assert call(client, "POST", "/ssh-key").status == 405
    assert call(client, "PUT", "/files/.talos/config", data=b"test", content_type="text/plain").status == 415
    for framing in (
        b"Content-Length: 5\r\n",
        b"Content-Length: 2\r\nContent-Length: 2\r\n",
        b"Content-Length: 2\r\nTransfer-Encoding: chunked\r\n",
    ):
        # Send a short body followed by EOF on the client's write side.
        request = (
            b"PUT /api/v1/files/.talos/config HTTP/1.0\r\nHost: localhost\r\n"
            + f"Authorization: Bearer {TOKEN}\r\n".encode()
            + b"Content-Type: application/octet-stream\r\n" + framing + b"\r\nab"
        )
        with socket.create_connection(("127.0.0.1", box.port), timeout=10) as connection:
            connection.sendall(request)
            connection.shutdown(socket.SHUT_WR)
            assert connection.recv(4096).startswith(b"HTTP/1.0 400 ")
    oversized = raw(box.port, (
        f"PUT /api/v1/files/.talos/config HTTP/1.0\r\nHost: localhost\r\nAuthorization: Bearer {TOKEN}\r\n"
        "Content-Type: application/octet-stream\r\nContent-Length: 1048577\r\n\r\n"
    ).encode())
    assert oversized.startswith(b"HTTP/1.0 413 ")
    assert not (box.home / ".talos/config").exists()
