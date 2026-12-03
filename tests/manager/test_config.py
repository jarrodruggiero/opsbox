"""The setup wizard and the deployer's YAML and environment share one config."""
from __future__ import annotations

import pytest

from opsbox.manager.config import Config
from opsbox.manager.files import DEFAULT_MAX_FILE_SIZE


def test_wizard_persists_mode_without_losing_settings_or_comments(tmp_path, monkeypatch):
    path = tmp_path / "opsbox.yaml"
    path.write_text("# Host settings\nmanager:\n  port: 8888\n  hosts: [opsbox.example.com]\n"
                    'environment:\n  TZ: "Australia/Melbourne"\n')
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    config = Config(tmp_path)
    assert config.mode is None
    config.set_mode("codex")
    reread = Config(tmp_path)
    assert reread.mode == "codex"
    assert reread.port == 8888 and reread.hosts == ["opsbox.example.com"]
    assert reread.environment == {"TZ": "Australia/Melbourne"}
    assert "# Host settings" in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600


def test_the_owners_yaml_may_set_what_the_page_refuses(tmp_path, monkeypatch):
    """A box upgraded with EDITOR or PATH in its config.yaml still starts: the API can't write that file."""
    path = tmp_path / "opsbox.yaml"
    path.write_text('environment:\n  EDITOR: "vim"\n  PATH: "/opt/tools/bin:/usr/bin"\n  HTTPS_PROXY: "http://proxy:3128"\n')
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    assert Config(tmp_path).environment == {"EDITOR": "vim", "PATH": "/opt/tools/bin:/usr/bin",
                                           "HTTPS_PROXY": "http://proxy:3128"}


@pytest.mark.parametrize("setting, variable", [
    ("api:\n  trusted_tls_proxy: 192.0.2.10\n", None),
    ("api:\n  trusted_tls_proxy: [192.0.2.10, 192.0.2.11]\n", None),
    ("", "192.0.2.10, 192.0.2.11"),
])
def test_the_tls_proxy_is_one_address_or_several(tmp_path, monkeypatch, setting, variable):
    """An ingress on several nodes connects from each of them."""
    path = tmp_path / "opsbox.yaml"
    path.write_text(setting)
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    if variable:
        monkeypatch.setenv("OPSBOX_API_TRUSTED_TLS_PROXY", variable)
    expected = {"192.0.2.10"} | ({"192.0.2.11"} if "11" in setting + (variable or "") else set())
    assert {str(address) for address in Config(tmp_path).api_trusted_tls_proxies} == expected


def test_container_environment_overrides_yaml(tmp_path, monkeypatch):
    path = tmp_path / "opsbox.yaml"
    path.write_text("mode: claude # default\nworkdir: /opt/default\nmanager:\n  port: 8888\n  hosts: [old.example.com]\n")
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    monkeypatch.setenv("OPSBOX_MODE", "both")
    monkeypatch.setenv("OPSBOX_WORKDIR", str(tmp_path / "projects"))
    monkeypatch.setenv("OPSBOX_MANAGER_PORT", "9090")
    monkeypatch.setenv("OPSBOX_MANAGER_HOSTS", "new.example.com,new2.example.com")
    config = Config(tmp_path)
    assert (config.mode, config.workdir, config.port, config.hosts) == (
        "both", str(tmp_path / "projects"), 9090, ["new.example.com", "new2.example.com"],
    )
    assert not config.can_set_mode()
    with pytest.raises(ValueError, match="on the host"):
        config.set_mode("codex")


def test_file_upload_limit_default_and_overrides(tmp_path, monkeypatch):
    path = tmp_path / "opsbox.yaml"
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    monkeypatch.delenv("OPSBOX_MAX_FILE_SIZE_BYTES", raising=False)
    assert Config(tmp_path).max_file_size_bytes == DEFAULT_MAX_FILE_SIZE == 1048576
    path.write_text("manager:\n  max_file_size_bytes: 2097152\n")
    assert Config(tmp_path).max_file_size_bytes == 2097152
    monkeypatch.setenv("OPSBOX_MAX_FILE_SIZE_BYTES", "4194304")
    assert Config(tmp_path).max_file_size_bytes == 4194304


@pytest.mark.parametrize("text", [
    "manager:\n  pot: 8080\n", "mode: other\n", "manager:\n  port: true\n",
    "environment:\n  HOME: /somewhere\n", "environment:\n  RETRIES: 5\n",
    "manager:\n  max_file_size_bytes: 0\n", "manager:\n  max_file_size_bytes: true\n",
    "manager:\n  max_file_size_bytes: 2MiB\n", "manager:\n  max_file_size_bytes: 67108865\n",
    "api:\n  trusted_tls_proxy: proxy.example.com\n", "api:\n  trusted_tls_proxy: 192.0.2.0/24\n",
    "api:\n  trusted_tls_proxy: []\n", "api:\n  trusted_tls_proxy: [192.0.2.10, 7]\n",
])
def test_invalid_settings_fail_before_starting_providers(tmp_path, monkeypatch, text):
    path = tmp_path / "opsbox.yaml"
    path.write_text(text)
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    with pytest.raises(ValueError):
        Config(tmp_path)
