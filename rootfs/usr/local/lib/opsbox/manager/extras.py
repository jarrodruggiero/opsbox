"""Install the tools listed under `tools` in the opsbox config, with mise.

The image holds what most boxes use most days. The rest (a Go toolchain, a
linter one repository needs) is each box's own choice, installed when it
starts. mise is already in the image, checks what it downloads where the
project publishes checksums or signatures, and installs under Home: the only
place this user can write, and one that outlives the container, so a new image
doesn't download everything again.

What's wanted goes in a mise config file of its own. A person's own
~/.config/mise/config.toml, and a repository's .mise.toml, still win over it.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path

from .keys import env_path, read_env_file
from .sessions import _write_private

# By full path: PATH starts with ~/.local/bin, which lives in the volume.
MISE = "/usr/local/bin/mise"

# A version can be a git commit, in full, for the tools mise builds from source.
# The rest are downloaded ready built, by release, and a commit names no release.
GIT_COMMIT = re.compile(r"[0-9a-f]{40}")
BUILT_FROM_SOURCE = ("go:", "pypi:", "pipx:")

HEADER = "# Written by opsbox at every start, from `tools` in its config.yaml: edit that instead.\n"


def config_path(home: Path) -> Path:
    return home / ".config/mise/conf.d/opsbox.toml"


def _write(home: Path, tools: Mapping[str, str]) -> None:
    path = config_path(home)
    if not tools:
        path.unlink(missing_ok=True)
        return
    # config.py lets no quote, backslash or line break into either.
    _write_private(path, HEADER + "[tools]\n" + "".join(f'"{name}" = "{version}"\n' for name, version in tools.items()))


def _written(home: Path) -> dict[str, str]:
    """The tools in the file as the last start left it."""
    try:
        return dict(tomllib.loads(config_path(home).read_text()).get("tools", {}))
    except (OSError, ValueError):
        return {}


def _mise(env: Mapping[str, str], *args: str) -> tuple[int, str]:
    # From /, which is read-only: a mise config in Home or a repository that
    # nobody has trusted would stop every install.
    result = subprocess.run(
        [MISE, *args], cwd="/", env=env, text=True, errors="replace",
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False,
    )
    return result.returncode, result.stdout


def _install(name: str, version: str, env: Mapping[str, str]) -> str | None:
    """Install one tool. Return why it failed, or None."""
    code, output = _mise(env, "install", f"{name}@{version}")
    if code == 0:
        return None
    lines = [line for line in output.splitlines() if line.strip()]
    errors = [line for line in lines if line.startswith("mise ERROR ")] or lines or [f"mise exited with {code}"]
    return errors[0].removeprefix("mise ERROR ").removeprefix(f"Failed to install {name}@{version}: ")[:300]


def install(home: Path, tools: Mapping[str, str], base_env: Mapping[str, str], note: Callable[[str], None]) -> None:
    """Make the box's extra tools match the config, saying how it went through note.

    It can take minutes the first time, so the caller doesn't wait for it, and
    nothing here may stop the box: what fails is reported and left out.
    """
    try:
        before = _written(home)
        # Everything first: Go has to be configured before a `go:` tool can be built with it.
        _write(home, tools)
        if not tools:
            return
        note(f"installing extra tools: {', '.join(tools)}")
        # As the sessions get it: a saved GH_TOKEN raises GitHub's rate limit.
        env = {**base_env, **os.environ, **read_env_file(env_path())}
        ready: dict[str, str] = {}
        failed = False
        # One at a time, so one bad name or version doesn't stop the others.
        # Plain names first, as they're the runtimes `go:` and `npm:` tools need.
        for name, version in sorted(tools.items(), key=lambda tool: ":" in tool[0]):
            problem = _install(name, version, env)
            if problem is None:
                ready[name] = version
                continue
            failed = True
            if GIT_COMMIT.fullmatch(version) and not name.startswith(BUILT_FROM_SOURCE):
                problem = f"a git commit needs a tool built from source, named with go: or pypi:git+https://; mise says: {problem}"
            # Without a network, keep what's already on the disk: this version
            # (`latest` and `1.27` need looking up again) or the one before it.
            for kept in dict.fromkeys((version, before.get(name, version))):
                if _mise(env, "where", f"{name}@{kept}")[0] == 0:
                    ready[name] = kept
                    problem += f" (keeping the {kept} already installed)"
                    break
            note(f"couldn't install {name} {version}: {problem}")
        if ready != dict(tools):
            # mise warns about a tool it can't find each time any other one runs.
            _write(home, ready)
        if failed:
            note("restart the container to try the failed tools again")
        if ready:
            note(f"extra tools ready: {', '.join(f'{name} {version}' for name, version in ready.items())}")
    except OSError as problem:
        note(f"couldn't set up the extra tools: {problem}")


def main() -> int:
    """For the remote-control command, which runs without the manager."""
    from .config import Config

    home = Path.home()
    try:
        config = Config(home)
    except (OSError, ValueError) as error:
        print(f"opsbox: {error}", file=sys.stderr)
        return 1
    install(home, config.tools, config.environment, lambda text: print(f"opsbox: {text}", file=sys.stderr, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
