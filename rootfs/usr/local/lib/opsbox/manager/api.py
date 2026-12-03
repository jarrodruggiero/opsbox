"""Bearer-authenticated provisioning for files, environment values and the SSH key."""
from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import re
import stat
import urllib.parse
from functools import lru_cache
from pathlib import Path

import yaml

from . import files, keys

PREFIX = "/api/v1/"
BEARER = re.compile(rb"[A-Za-z0-9._~+/\-]{43,256}={0,2}")
BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
METHODS = ("GET", "PUT", "DELETE")


class BadRequest(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@lru_cache(maxsize=8)
def _warn_token(reason: str) -> None:
    """Record token configuration problems without repeating them per request."""
    logging.warning("opsbox provisioning token: %s", reason)


def _secure_transport(request) -> bool:
    """Use the actual peer address before trusting a proxy's HTTPS indication."""
    peer = ipaddress.ip_address(request.client_address[0])
    return peer.is_loopback or (
        peer in request.manager.config.api_trusted_tls_proxies
        and request.headers.get_all("X-Forwarded-Proto") == ["https"]
    )


def _authorize(request, token_file: Path) -> bool:
    """Check the configured token while keeping token file failures private."""
    headers = request.headers.get_all("Authorization", [])
    if len(headers) != 1:
        return False
    scheme, _, token = headers[0].partition(" ")
    supplied = token.encode("latin-1")
    if scheme.lower() != "bearer" or not BEARER.fullmatch(supplied):
        return False
    try:
        if not token_file.is_file():
            raise OSError
        with token_file.open("rb") as file:
            if stat.S_IMODE(os.fstat(file.fileno()).st_mode) & 0o044:
                _warn_token("the file is readable by users other than its owner")
            expected = file.read(512).strip()
    except OSError:
        _warn_token("the file could not be read")
        return False
    if not BEARER.fullmatch(expected) or len(set(expected.rstrip(b"="))) == 1:
        _warn_token("the file does not contain a valid token")
        return False
    return hmac.compare_digest(supplied, expected)


def _body(request, content_type: str, maximum: int, *, too_large: str = "The request body is too large.") -> bytes:
    if request.headers.get_all("Transfer-Encoding"):
        raise BadRequest(400, "Use Content-Length for provisioning requests.")
    lengths = request.headers.get_all("Content-Length", [])
    if not lengths:
        raise BadRequest(411, "Send a Content-Length.")
    if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
        raise BadRequest(400, "Invalid Content-Length.")
    length = int(lengths[0])
    if length > maximum:
        raise BadRequest(413, too_large)
    if request.headers.get_content_type() != content_type:
        raise BadRequest(415, f"Send {content_type}.")
    data = request.rfile.read(length)
    if len(data) != length:
        raise BadRequest(400, "The request body arrived cut short.")
    return data


def _name(encoded: str) -> str:
    try:
        if BAD_ESCAPE.search(encoded):
            raise ValueError
        return urllib.parse.unquote(encoded, errors="strict")
    except ValueError:
        raise BadRequest(400, "Use a UTF-8 percent-encoded resource name.") from None


def _check_kubeconfig(data: bytes) -> None:
    """Inspect raw YAML keys without allocating a document or resolving aliases."""
    events = yaml.events
    stack: list[bool | None] = []
    documents = 0
    for event in yaml.parse(data, Loader=yaml.CSafeLoader):
        if isinstance(event, events.DocumentStartEvent):
            documents += 1
        elif isinstance(event, (events.MappingEndEvent, events.SequenceEndEvent)):
            stack.pop()
        elif isinstance(event, (events.MappingStartEvent, events.SequenceStartEvent, events.ScalarEvent, events.AliasEvent)):
            if not stack and not isinstance(event, events.MappingStartEvent):
                raise ValueError
            if stack and stack[-1] is not None:
                if stack[-1] and (not isinstance(event, events.ScalarEvent)
                                  or event.value.lower() in ("exec", "auth-provider")):
                    raise ValueError
                stack[-1] = not stack[-1]
            if isinstance(event, events.MappingStartEvent):
                stack.append(True)
            elif isinstance(event, events.SequenceStartEvent):
                stack.append(None)
    if documents != 1:
        raise ValueError


def _check_credentials(path: str, data: bytes) -> None:
    """Reject executable configuration where a tool expects credentials."""
    if not data:
        return
    try:
        if path == ".kube/config":
            _check_kubeconfig(data)
        elif path == ".terraform.d/credentials.tfrc.json":
            config = json.loads(data)
            if not isinstance(config, dict) or config.keys() != {"credentials"}:
                raise ValueError
            entries = config["credentials"]
            if not isinstance(entries, dict) or any(
                not isinstance(entry, dict) or entry.keys() != {"token"} or not isinstance(entry["token"], str)
                for entry in entries.values()
            ):
                raise ValueError
    except (ValueError, RecursionError, yaml.YAMLError):
        raise BadRequest(400, "Provision static credentials without executable helpers.") from None


def _file(request, name: str, token_file: Path) -> dict | None:
    """Provision only the supported credential paths."""
    credential = next((allowed for allowed in files.CREDENTIAL_PATHS if allowed == name), None)
    if credential is None or files.relative_path(credential) != credential:
        raise BadRequest(400, "That file path is not available for provisioning.")
    path = keys.home() / credential
    for protected in (request.manager.config.path, token_file):
        if path.resolve() == protected.resolve() or (path.exists() and protected.exists() and path.samefile(protected)):
            raise BadRequest(400, "That file is part of the manager configuration.")
    if request.command == "DELETE":
        files.remove(credential, missing_ok=True)
        return None
    sessions = request.manager.sessions
    resource = f"file/{credential}"
    if request.command == "PUT":
        limit = request.manager.config.max_file_size_bytes
        if not files.UPLOAD_SLOTS.acquire(blocking=False):
            raise BadRequest(503, "The box is handling other uploads. Try again.")
        try:
            data = _body(request, "application/octet-stream", limit,
                         too_large=f"The file exceeds the {limit} byte upload limit.")
            _check_credentials(credential, data)
            files.save(credential, data, provisioning=True, max_file_size=limit)
            return {"path": credential, "size": len(data), "revision": sessions.revision(resource, data)}
        finally:
            files.UPLOAD_SLOTS.release()
    with files.open_managed(credential) as file:
        if file is None:
            raise BadRequest(404, "Managed file not found.")
        digest = sessions.revision_hash(resource)
        size = 0
        while chunk := file.read(64 * 1024):
            digest.update(chunk)
            size += len(chunk)
        return {"path": credential, "size": size, "revision": digest.hexdigest()}


def _environment(request, name: str) -> dict | None:
    if not keys.ENV_NAME.fullmatch(name):
        raise BadRequest(400, "Invalid environment variable name.")
    if request.command == "DELETE":
        keys.remove_env(name)
        return None
    if request.command == "PUT":
        data = _body(request, "application/json", 65536)
        try:
            spec = json.loads(data.decode("utf-8"))
            if (not isinstance(spec, dict) or spec.keys() - {"value", "hidden"}
                    or not isinstance(spec.get("value"), str) or type(spec.get("hidden", False)) is not bool):
                raise ValueError
            spec["value"].encode("utf-8")
        except (ValueError, RecursionError):
            raise BadRequest(400, "Send a JSON string value and an optional hidden boolean.") from None
        entry = keys.set_env(name, spec["value"], hidden=spec.get("hidden", False))
    else:
        entry = keys.env_value(name)
        if entry is None:
            raise BadRequest(404, "Saved environment variable not found.")
    value, hidden = entry
    revision = request.manager.sessions.revision(f"environment/{name}", value.encode())
    return {"name": name, "hidden": hidden, "revision": revision}


def _ssh_key(request) -> dict | None:
    if request.command == "DELETE":
        keys.remove_ssh()
        return None
    info = keys.ensure_ssh() if request.command == "PUT" else keys.describe_ssh()
    if not info["set"]:
        raise BadRequest(404, "SSH key not found.")
    if "public" not in info:
        raise BadRequest(409, "The existing SSH key's public half couldn't be derived.")
    return {"public_key": info["public"], "fingerprint": info["fingerprint"]}


def serve(request, path: str) -> None:
    """Route API requests separately from interactive sessions and return JSON."""
    token_file = request.manager.config.api_token_file
    try:
        if token_file is None or not _secure_transport(request):
            raise BadRequest(404, "Not found.")
        if not _authorize(request, token_file):
            request._json(401, {"error": "A valid API bearer token is required."},
                          headers=(("WWW-Authenticate", 'Bearer realm="opsbox"'),))
            return
        if request.command not in METHODS:
            request._json(405, {"error": "Method not allowed."}, headers=(("Allow", ", ".join(METHODS)),))
            return
        resource, slash, identifier = path[len(PREFIX):].partition("/")
        if resource == "limits" and not slash:
            if request.command != "GET":
                request._json(405, {"error": "Method not allowed."}, headers=(("Allow", "GET"),))
                return
            result = {"max_file_size_bytes": request.manager.config.max_file_size_bytes}
        elif resource == "files" and slash and identifier:
            result = _file(request, _name(identifier), token_file)
        elif resource == "environment" and slash and identifier:
            result = _environment(request, _name(identifier))
        elif resource == "ssh-key" and not slash:
            result = _ssh_key(request)
        else:
            raise BadRequest(404, "Not found.")
    except BadRequest as error:
        request._json(error.status, {"error": str(error)})
        return
    except keys.Refused as refused:
        request._json(400, {"error": str(refused)})
        return
    except OSError:
        request._json(500, {"error": "Couldn't complete the provisioning request."})
        return
    if result is None:
        request._no_content()
    else:
        request._json(200, result)
