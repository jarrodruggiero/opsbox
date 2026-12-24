"""The extra tools a box's config.yaml asks for, installed with a fake mise."""
from __future__ import annotations

import json
import sys
import tomllib

import pytest

from opsbox.manager import extras
from opsbox.manager.config import Config


@pytest.fixture
def mise(tmp_path, monkeypatch):
    """A fake mise. It logs each call, and fails for a tool whose name starts with "bad"."""
    log = tmp_path / "calls.jsonl"
    log.touch()
    script = tmp_path / "mise"
    script.write_text(f"""#!{sys.executable}
import json, os, pathlib, sys
config = pathlib.Path(os.environ["HOME"]) / ".config/mise/conf.d/opsbox.toml"
installed = pathlib.Path(os.environ["HOME"]) / "installed"
if sys.argv[1] == "where":
    sys.exit(0 if installed.exists() and sys.argv[2] in installed.read_text().split() else 1)
with open({str(log)!r}, "a") as file:
    file.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "proxy": os.environ.get("HTTPS_PROXY"), "token": os.environ.get("GH_TOKEN"), "config": config.read_text()}}) + "\\n")
name, _, version = sys.argv[2].rpartition("@")
if name.startswith("bad"):
    print("mise by @jdx - installing 1 tool")
    print(f"mise ERROR Failed to install {{name}}@{{version}}: {{name}} not found in mise tool registry")
    print("mise ERROR Version: 2026.12.8 linux-x64 (2026-12-14)")
    sys.exit(1)
if name == "silent":
    sys.exit(3)
if name == "malformed":
    print("\\nerror parsing config file: ~/.config/mise/config.toml")
    sys.exit(1)
""")
    script.chmod(0o755)
    monkeypatch.setattr(extras, "MISE", str(script))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    return lambda: [json.loads(line) for line in log.read_text().splitlines()]


def wanted(home):
    """The tools in the mise config file opsbox wrote."""
    return tomllib.loads(extras.config_path(home).read_text())["tools"]


def test_plain_names_install_before_the_tools_built_with_them(tmp_path, mise):
    notes = []
    extras.install(tmp_path, {"go:example.com/cmd/tool": "1.0.0", "go": "1.27.4"}, {}, notes.append)
    calls = mise()
    assert [c["argv"] for c in calls] == [["install", "go@1.27.4"], ["install", "go:example.com/cmd/tool@1.0.0"]]
    assert tomllib.loads(calls[0]["config"])["tools"] == {"go:example.com/cmd/tool": "1.0.0", "go": "1.27.4"}


def test_a_failed_tool_is_reported_and_left_out(tmp_path, mise):
    notes = []
    extras.install(tmp_path, {"bad-name": "1.0", "actionlint": "1.7.7"}, {}, notes.append)
    calls = mise()
    assert len(calls) == 2
    assert wanted(tmp_path) == {"actionlint": "1.7.7"}
    assert "couldn't install bad-name 1.0: bad-name not found in mise tool registry" in notes
    assert "restart the container to try the failed tools again" in notes
    assert "extra tools ready: actionlint 1.7.7" in notes


def test_a_failure_without_a_message_gives_the_exit_code(tmp_path, mise):
    notes = []
    extras.install(tmp_path, {"silent": "1"}, {}, notes.append)
    assert "couldn't install silent 1: mise exited with 3" in notes
    assert not any(n.startswith("extra tools ready") for n in notes)
    assert not extras.config_path(tmp_path).exists()


def test_success_says_what_is_ready(tmp_path, mise):
    notes = []
    extras.install(tmp_path, {"go": "1.27.4", "actionlint": "1.7.7"}, {}, notes.append)
    assert notes == ["installing extra tools: go, actionlint", "extra tools ready: go 1.27.4, actionlint 1.7.7"]


def test_emptying_the_list_removes_the_file_and_runs_nothing(tmp_path, mise):
    notes1 = []
    extras.install(tmp_path, {"go": "1.27.4"}, {}, notes1.append)
    assert extras.config_path(tmp_path).exists()
    notes2 = []
    extras.install(tmp_path, {}, {}, notes2.append)
    assert not extras.config_path(tmp_path).exists()
    assert notes2 == []
    assert len(mise()) == 1


def test_an_empty_list_on_a_new_box_does_nothing(tmp_path, mise):
    notes = []
    extras.install(tmp_path, {}, {}, notes.append)
    assert notes == []
    assert mise() == []


def test_yaml_environment_reaches_mise_and_the_container_wins(tmp_path, monkeypatch, mise):
    notes = []
    extras.install(tmp_path, {"go": "1.27.4"}, {"HTTPS_PROXY": "http://yaml:3128"}, notes.append)
    assert mise()[0]["proxy"] == "http://yaml:3128"
    monkeypatch.setenv("HTTPS_PROXY", "http://container:3128")
    notes.clear()
    extras.install(tmp_path, {"go": "1.27.4"}, {"HTTPS_PROXY": "http://yaml:3128"}, notes.append)
    assert mise()[1]["proxy"] == "http://container:3128"


def test_settings_saved_on_the_page_reach_mise_and_win(tmp_path, monkeypatch, mise):
    monkeypatch.setenv("GH_TOKEN", "from-the-container")
    (tmp_path / ".config/opsbox").mkdir(parents=True)
    (tmp_path / ".config/opsbox/env").write_text("GH_TOKEN=from-the-page\n")
    extras.install(tmp_path, {"go": "1.27.4"}, {}, [].append)
    assert mise()[0]["token"] == "from-the-page"


def test_a_failed_upgrade_keeps_the_version_before_it(tmp_path, mise):
    """A new version in the config, and no network at the next start."""
    extras._write(tmp_path, {"bad-net": "1.0", "gone": "1"})
    (tmp_path / "installed").write_text("bad-net@1.0 gone@1")
    notes = []
    extras.install(tmp_path, {"bad-net": "2.0"}, {}, notes.append)
    assert wanted(tmp_path) == {"bad-net": "1.0"}
    assert ("couldn't install bad-net 2.0: bad-net not found in mise tool registry"
            " (keeping the 1.0 already installed)") in notes
    assert "restart the container to try the failed tools again" in notes
    assert notes[-1] == "extra tools ready: bad-net 1.0"


def test_a_failed_check_keeps_the_version_wanted(tmp_path, mise):
    """`1.0` can need looking up again, though what it means is installed."""
    extras._write(tmp_path, {"bad-net": "0.9"})
    (tmp_path / "installed").write_text("bad-net@0.9 bad-net@1.0")
    notes = []
    extras.install(tmp_path, {"bad-net": "1.0"}, {}, notes.append)
    assert wanted(tmp_path) == {"bad-net": "1.0"}
    assert "restart the container to try the failed tools again" in notes


COMMIT = "e672cbe8fbc8c76e28fcb6db0efd9ce354e0dac5"


def test_a_commit_for_a_tool_that_isnt_built_from_source_is_explained(tmp_path, mise):
    """mise only says there's no such release."""
    notes = []
    extras.install(tmp_path, {"bad-name": COMMIT}, {}, notes.append)
    assert (f"couldn't install bad-name {COMMIT}: a git commit needs a tool built from source, named with go: or"
            " pypi:git+https://; mise says: bad-name not found in mise tool registry") in notes


@pytest.mark.parametrize("name, version", [("bad-name", "1.0"), ("go:bad.example/tool", COMMIT)])
def test_other_failures_dont_blame_the_commit(tmp_path, monkeypatch, mise, name, version):
    monkeypatch.setattr(extras, "_mise", lambda env, *args: (1, "mise ERROR no network"))
    notes = []
    extras.install(tmp_path, {name: version}, {}, notes.append)
    assert f"couldn't install {name} {version}: no network" in notes


def test_a_damaged_file_from_before_is_replaced(tmp_path, mise):
    extras._write(tmp_path, {"go": "1"})
    extras.config_path(tmp_path).write_text("[tools\n")
    extras.install(tmp_path, {"go": "1.27.4"}, {}, [].append)
    assert wanted(tmp_path) == {"go": "1.27.4"}


def test_an_error_mise_doesnt_mark_is_still_shown(tmp_path, mise):
    notes = []
    extras.install(tmp_path, {"malformed": "1"}, {}, notes.append)
    assert "couldn't install malformed 1: error parsing config file: ~/.config/mise/config.toml" in notes


def test_mise_runs_outside_home(tmp_path, monkeypatch, mise):
    """An untrusted mise config in Home would fail every install run from there."""
    monkeypatch.chdir(tmp_path)
    notes = []
    extras.install(tmp_path, {"go": "1.27.4"}, {}, notes.append)
    assert mise()[0]["cwd"] == "/"


def test_a_missing_mise_does_not_raise(tmp_path, monkeypatch, mise):
    monkeypatch.setattr(extras, "MISE", str(tmp_path / "nowhere"))
    notes = []
    extras.install(tmp_path, {"go": "1.27.4"}, {}, notes.append)
    assert len(notes) == 2
    assert notes[1].startswith("couldn't set up the extra tools: ") and "nowhere" in notes[1]


def test_an_unwritable_config_does_not_raise(tmp_path, mise):
    (tmp_path / ".config").write_text("")
    notes = []
    extras.install(tmp_path, {"go": "1.27.4"}, {}, notes.append)
    assert len(notes) == 1
    assert notes[0].startswith("couldn't set up the extra tools: ")
    assert mise() == []


def test_tools_are_read_from_the_config(tmp_path, monkeypatch):
    path = tmp_path / "opsbox.yaml"
    path.write_text('tools:\n  go: "1.27.4"\n  "npm:@scope/pkg": "2.0.0"\n')
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    assert Config(tmp_path).tools == {"go": "1.27.4", "npm:@scope/pkg": "2.0.0"}


def test_a_version_can_be_a_git_commit(tmp_path, monkeypatch):
    path = tmp_path / "opsbox.yaml"
    path.write_text(f'tools:\n  "go:example.com/tool": "{COMMIT}"  # v1.9.0\n'
                    f'  "pypi:git+https://github.com/example/tool.git": "{COMMIT}"\n')
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    assert Config(tmp_path).tools == {
        "go:example.com/tool": COMMIT, "pypi:git+https://github.com/example/tool.git": COMMIT,
    }


@pytest.mark.parametrize("text", [
    "",
    "mode: both\n",
    "tools:\n",
    "tools:\n#  go: \"1.27.4\"\n",
])
def test_no_tools_is_an_empty_mapping(tmp_path, monkeypatch, text):
    path = tmp_path / "opsbox.yaml"
    path.write_text(text)
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    assert Config(tmp_path).tools == {}


@pytest.mark.parametrize("text,match", [
    ('tools: [go]\n', "mapping"),
    ('tools: false\n', "mapping"),
    ('tools:\n  go: 1.30\n', "in quotes"),
    ('tools:\n  go: 1\n', "in quotes"),
    ('tools:\n  go:\n', "in quotes"),
    ('tools:\n  go: ""\n', "in quotes"),
    ('tools:\n  go: "1.0 --force"\n', "in quotes"),
    ('tools:\n  go: "1\\"0"\n', "in quotes"),
    ('tools:\n  "--yes": "1"\n', "tool name"),
    ('tools:\n  "a\\"b": "1"\n', "tool name"),
    ('tools:\n  "go\\n": "1"\n', "tool name"),
    ('tools:\n  7: "1"\n', "tool name"),
])
def test_bad_tools_are_refused(tmp_path, monkeypatch, text, match):
    path = tmp_path / "opsbox.yaml"
    path.write_text(text)
    monkeypatch.setenv("OPSBOX_CONFIG", str(path))
    with pytest.raises(ValueError, match=match):
        Config(tmp_path)
