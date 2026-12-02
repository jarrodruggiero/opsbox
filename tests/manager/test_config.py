"""The setup wizard and the deployer's YAML and environment share one config."""
from __future__ import annotations

import pytest

from opsbox.manager.config import Config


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


@pytest.mark.parametrize("text", [
    "manager:\n  pot: 8080\n", "mode: other\n", "manager:\n  port: true\n",
    "environment:\n  HOME: /somewhere\n", "environment:\n  RETRIES: 5\n",
])
def test_invalid_settings_fail_before_starting_providers(tmp_path, monkeypatch, text):
    path = tmp_path / "opsbox.yaml"
    path.write_text(text)
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    with pytest.raises(ValueError):
        Config(tmp_path)
