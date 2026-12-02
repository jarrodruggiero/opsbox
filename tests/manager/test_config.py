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
    "api:\n  trusted_tls_proxy: proxy.example.com\n",
])
def test_invalid_settings_fail_before_starting_providers(tmp_path, monkeypatch, text):
    path = tmp_path / "opsbox.yaml"
    path.write_text(text)
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    with pytest.raises(ValueError):
        Config(tmp_path)
