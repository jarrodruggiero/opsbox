"""Load the settings used by the wizard, the manager and the direct entrypoint."""
from __future__ import annotations

import ipaddress
import os
import re
import sys
from pathlib import Path

import yaml

from .files import DEFAULT_MAX_FILE_SIZE, MAX_FILE_SIZE
from .keys import ENV_NAME, ENV_REFUSED, UNSAFE_IN_VALUE, env_path, read_env_file
from .sessions import _write_private

MODES = ("claude", "codex", "both")
# mise's names for a tool and its version. extras.py puts them between double
# quotes in a TOML file and on mise's command line, so no quote, backslash,
# space or leading dash.
TOOL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@+-]*")
TOOL_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")


class Config:
    def __init__(self, home: Path) -> None:
        self.path = Path(os.environ.get("OPSBOX_CONFIG") or home / ".config/opsbox/config.yaml").expanduser()
        self.home = home
        self._load()

    def _load(self) -> None:
        try:
            text = self.path.read_text()
        except FileNotFoundError:
            text = ""
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            raise ValueError(f"Invalid YAML in {self.path}.") from None
        data = {} if data is None else data
        if not isinstance(data, dict) or data.keys() - {"mode", "workdir", "manager", "environment", "api", "tools"}:
            raise ValueError("Expected only mode, workdir, manager, environment, api and tools in the opsbox config.")
        manager = data.get("manager", {})
        if not isinstance(manager, dict) or manager.keys() - {"port", "hosts", "max_file_size_bytes"}:
            raise ValueError("Expected only port, hosts and max_file_size_bytes under manager in the opsbox config.")
        self.mode = os.environ.get("OPSBOX_MODE") or data.get("mode")
        if self.mode is not None and self.mode not in MODES:
            raise ValueError("Opsbox mode must be claude, codex or both.")
        workdir = os.environ.get("OPSBOX_WORKDIR") or data.get("workdir", str(self.home / "workspace"))
        if not isinstance(workdir, str) or not workdir:
            raise ValueError("Opsbox workdir must be a path.")
        self.workdir = str(Path(workdir).expanduser())
        if Path(self.workdir).resolve() == self.home.resolve():
            raise ValueError("The workspace cannot be the home directory, because Claude Code cannot save a trust answer there.")
        port = os.environ.get("OPSBOX_MANAGER_PORT", manager.get("port", 8080))
        if isinstance(port, str) and port.isascii() and port.isdecimal():
            port = int(port)
        if type(port) is not int or not 0 < port <= 65535:
            raise ValueError("The opsbox manager port must be between 1 and 65535.")
        self.port = port
        hosts = os.environ.get("OPSBOX_MANAGER_HOSTS", manager.get("hosts", []))
        hosts = hosts.split(",") if isinstance(hosts, str) else hosts
        if not isinstance(hosts, list) or not all(isinstance(host, str) for host in hosts):
            raise ValueError("The opsbox manager hosts must be a list of names.")
        self.hosts = hosts
        max_file_size = os.environ.get("OPSBOX_MAX_FILE_SIZE_BYTES", manager.get("max_file_size_bytes", DEFAULT_MAX_FILE_SIZE))
        if isinstance(max_file_size, str) and max_file_size.isascii() and max_file_size.isdecimal() and len(max_file_size) <= 10:
            max_file_size = int(max_file_size)
        if type(max_file_size) is not int or not 0 < max_file_size <= MAX_FILE_SIZE:
            raise ValueError(f"The opsbox file upload limit must be between 1 and {MAX_FILE_SIZE} bytes.")
        self.max_file_size_bytes = max_file_size
        api = data.get("api", {})
        if not isinstance(api, dict) or api.keys() - {"token_file", "trusted_tls_proxy"}:
            raise ValueError("Expected only token_file and trusted_tls_proxy under api in the opsbox config.")
        token_file = os.environ.get("OPSBOX_API_TOKEN_FILE", api.get("token_file"))
        self.api_token_file = None
        if token_file is not None:
            if not isinstance(token_file, str) or not Path(token_file).expanduser().is_absolute():
                raise ValueError("The API token file must be an absolute path.")
            self.api_token_file = Path(token_file).expanduser()
        # One address or several (an ingress on several nodes connects from each),
        # comma-separated in the variable. Addresses, never a range: a range
        # would believe any machine in it that says it came over HTTPS.
        proxies = os.environ.get("OPSBOX_API_TRUSTED_TLS_PROXY") or api.get("trusted_tls_proxy")
        if isinstance(proxies, str):
            proxies = [part.strip() for part in proxies.split(",")]
        self.api_trusted_tls_proxies: frozenset = frozenset()
        if proxies is not None:
            try:
                if not isinstance(proxies, list) or not proxies or not all(isinstance(p, str) for p in proxies):
                    raise ValueError
                self.api_trusted_tls_proxies = frozenset(ipaddress.ip_address(p) for p in proxies)
            except ValueError:
                raise ValueError("The provisioning TLS proxy must be an IP address, or a list of them.") from None
        self.environment = data.get("environment", {})
        if not isinstance(self.environment, dict):
            raise ValueError("The opsbox environment must be a mapping of environment variables.")
        # Only what would take the box's sign-ins away is refused here, as it was
        # before the provisioning API. This file is the owner's, like the
        # container's environment: the API can't write it, and a box that
        # upgraded with EDITOR or GIT_AUTHOR_NAME in it must still start.
        for name, value in self.environment.items():
            if (not isinstance(name, str) or not ENV_NAME.fullmatch(name) or name in ENV_REFUSED
                    or not isinstance(value, str) or UNSAFE_IN_VALUE.search(value)):
                raise ValueError("Use valid environment variable names and quote each value in the opsbox config.")
        # A bare `tools:` is null: every line under it commented out.
        self.tools = {} if data.get("tools") is None else data["tools"]
        if not isinstance(self.tools, dict):
            raise ValueError("The opsbox tools must be a mapping of tool names to versions.")
        for name, version in self.tools.items():
            if not isinstance(name, str) or not TOOL_NAME.fullmatch(name):
                raise ValueError(f"{name!r} isn't a tool name in the opsbox config.")
            # Unquoted, YAML reads 1.30 as the number 1.3.
            if not isinstance(version, str) or not TOOL_VERSION.fullmatch(version):
                raise ValueError(f"Give {name} a version in quotes in the opsbox config.")

    def can_set_mode(self) -> bool:
        if os.environ.get("OPSBOX_MODE"):
            return False
        return not self.path.exists() or os.access(self.path, os.W_OK)

    def set_mode(self, mode: str) -> None:
        if not self.can_set_mode():
            raise ValueError("Change the provider mode in the opsbox config on the host.")
        try:
            try:
                text = self.path.read_text()
            except FileNotFoundError:
                text = ""
            node = yaml.compose(text, Loader=yaml.SafeLoader)
            if isinstance(node, yaml.MappingNode) and node.flow_style:
                config = yaml.safe_load(text)
                text = yaml.safe_dump({**config, "mode": mode}, sort_keys=False)
            elif isinstance(node, yaml.MappingNode):
                for key, value in node.value:
                    if key.value == "mode":
                        start, end = value.start_mark.index, value.end_mark.index
                        replacement = " " + mode if start == end else mode
                        text = text[:start] + replacement + text[end:]
                        break
                else:
                    mark = node.end_mark.index
                    text = text[:mark] + f"\nmode: {mode}\n" + text[mark:]
            else:
                text = text.rstrip() + f"\nmode: {mode}\n"
            _write_private(self.path, text.lstrip("\n"))
        except (OSError, yaml.YAMLError):
            raise ValueError("Couldn't save the provider mode. The opsbox config must be writable.") from None
        self.mode = mode


def main() -> int:
    if sys.argv[1:] == ["saved-environment"]:
        for name, value in read_env_file(env_path()).items():
            sys.stdout.buffer.write(f"{name}={value}\0".encode())
        return 0
    try:
        config = Config(Path.home())
    except (OSError, ValueError) as error:
        print(f"opsbox: {error}", file=sys.stderr)
        return 1
    if sys.argv[1:] == ["workdir"]:
        print(config.workdir)
    elif sys.argv[1:] == ["environment"]:
        for name, value in config.environment.items():
            sys.stdout.buffer.write(f"{name}={value}\0".encode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
