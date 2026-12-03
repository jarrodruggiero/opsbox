"""The box's SSH key and its environment settings.

The SSH key is generated on the box and only its public half is ever shown, so
the private key never travels.

Settings are free-form: a person names them and gives them a value. The few that
would silently break Remote Control or replace its sign-in are refused with the
reason. A setting's value can be a token, so one can be hidden: it's then never
sent to a browser again, only replaced or removed. That keeps it off the screen
and out of the page. It isn't a wall against a stolen session, which could open
a shell on the box and read it there.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from opsbox.manager.sessions import _write_private

# By full path: PATH starts with ~/.local/bin, which lives in the volume.
SSH_KEYGEN = "/usr/bin/ssh-keygen"

# Two saves at once would each read the file, and the second write would drop
# the first one's change.
_ENV_LOCK = threading.Lock()
_SSH_LOCK = threading.RLock()

ENV_REFUSED: dict[str, str] = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "It turns Remote Control off.",
    "DISABLE_GROWTHBOOK": "It turns Remote Control off.",
    "ANTHROPIC_API_KEY": "Remote Control needs a claude.ai sign-in, not an API key.",
    "ANTHROPIC_AUTH_TOKEN": "Remote Control needs a claude.ai sign-in, not a token.",
    "CLAUDE_CODE_OAUTH_TOKEN": "Remote Control needs a claude.ai sign-in, not a setup token.",
    "CLAUDE_CONFIG_DIR": "It moves Claude Code away from the box's sign-in.",
    "CODEX_HOME": "It moves Codex away from the box's sign-in.",
    "CODEX_ACCESS_TOKEN": "Codex Remote Control uses a ChatGPT sign-in.",
    "HOME": "Everything on the box, its sign-in included, lives under it.",
}
# Settings the page and the provisioning API refuse, because each can make a
# tool run something, trust someone or send something elsewhere. The box's
# owner sets these in the container's environment or config.yaml instead,
# which the API can't write. A list like this can't be complete, which is why
# the docs treat the API's token as an administrator's.
ENV_EXECUTION_NAMES = {
    "PATH", "BASH_ENV", "ENV", "NODE_OPTIONS", "NODE_EXTRA_CA_CERTS", "PROMPT_COMMAND",
    "PYTHONPATH", "PYTHONHOME", "DOCKER_CONFIG", "KUBECONFIG", "KUBECTL_EXTERNAL_DIFF",
    "BASHOPTS", "SHELLOPTS", "EDITOR", "VISUAL", "PAGER", "LESSOPEN",
    "TF_CLI_CONFIG_FILE", "TF_REATTACH_PROVIDERS", "TF_PLUGIN_CACHE_DIR", "TF_DATA_DIR",
    # Claude Code: a shell, a prefix for every command, a file sourced before each one, a wrapper.
    "SHELL", "CLAUDE_CODE_SHELL", "CLAUDE_CODE_SHELL_PREFIX", "CLAUDE_ENV_FILE", "CLAUDE_CODE_PROCESS_WRAPPER",
    # Programs other tools start: editors, pagers, browsers, password prompts.
    "KUBE_EDITOR", "GH_EDITOR", "GH_PAGER", "GH_BROWSER", "BROWSER", "MANPAGER", "LESSCLOSE",
    "SSH_ASKPASS", "SUDO_ASKPASS",
    # Code an interpreter loads first.
    "PERL5OPT", "PERL5LIB", "PERLLIB", "PERL5DB", "RUBYOPT", "RUBYLIB",
    "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS",
    # Bash's prompts expand $(...) as they're shown; readline's and less's key files.
    "PS0", "PS1", "PS2", "PS3", "PS4", "INPUTRC", "LESSKEYIN",
    # Make reads options, and makefiles, from these before any Makefile.
    "MAKEFLAGS", "GNUMAKEFLAGS", "MFLAGS", "MAKEFILES",
    # Files of settings that can name a program to run, or code to load.
    "TERRAFORM_CONFIG", "PSQLRC", "PYTHONSTARTUP", "NODE_REPL_EXTERNAL_MODULE",
    "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE",
    # Where Codex sends its sign-in, and certificates by other names than SSL_CERT_*.
    "OPENAI_BASE_URL", "OPENAI_API_BASE",
    "NODE_TLS_REJECT_UNAUTHORIZED", "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
    # Claude Code's telemetry, which with OTEL_* would send prompts elsewhere.
    "CLAUDE_CODE_ENABLE_TELEMETRY",
}
ENV_EXECUTION_PREFIXES = ("LD_", "DYLD_", "SSL_CERT_", "ANTHROPIC_", "GIT_", "OPSBOX_", "TF_CLI_ARGS", "NPM_CONFIG_",
                          "CODEX_", "OTEL_")
# Under a refused prefix, but only a name: who commits, not what runs.
ENV_ALLOWED = {"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"}

ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
MAX_ENV_VALUE = 4096

# Line breaks by anyone's definition, not only \n: str.splitlines and bash disagree
# about the rest, and a value that one reader splits is a forged setting to it.
UNSAFE_IN_VALUE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029]")

# Hidden whether or not the box was ticked: a name that says it's a secret, or a
# URL carrying one (a proxy's password, a token as an https user). Not ssh://me@box,
# where the user is just a user.
SECRET_NAME = re.compile(r"token|secret|passw|passphrase|credential|private|api_?key|jwt|_key$|^key$|_pat$|_pass$|pwd$|auth$", re.IGNORECASE)
URL_SEPARATOR = re.compile(r"://")
USERINFO_END = re.compile(r"[/@\s]")


class Refused(ValueError):
    """Something the page was asked to do that it won't; the message says what to do."""

def env_refusal(name: str) -> str | None:
    """Give the reason a saved override could compromise tools or the box's sign-in."""
    if name in ENV_REFUSED:
        return ENV_REFUSED[name]
    upper = name.upper()
    if upper in ENV_ALLOWED:
        return None
    if upper in ENV_EXECUTION_NAMES or upper.startswith(ENV_EXECUTION_PREFIXES) or upper.endswith("_PROXY"):
        return "Set it in the container's environment or config.yaml if the box needs it."
    return None


def home() -> Path:
    """The box's home directory (read each time, so tests can move it)."""
    return Path(os.environ.get("HOME", "/home/opsbox"))


def ssh_key_path() -> Path:
    """Where the generated private key lives."""
    return home() / ".ssh/id_ed25519"


def generate_ssh() -> None:
    """Generate an Ed25519 key pair on the box."""
    with _SSH_LOCK:
        path = ssh_key_path()
        if path.parent.is_symlink():
            raise Refused("The SSH directory must be inside the box's home.")
        if path.exists() or path.is_symlink():
            raise Refused("There is already an SSH key; remove it first.")
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=path.parent) as directory:
                staged = Path(directory) / path.name
                subprocess.run(
                    [SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", "opsbox", "-f", str(staged)],
                    stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30,
                )
                staged.with_suffix(".pub").replace(path.with_suffix(".pub"))
                staged.replace(path)
        except (OSError, subprocess.SubprocessError):
            raise Refused("ssh-keygen couldn't make the key.") from None


def remove_ssh() -> None:
    """Delete the key pair."""
    with _SSH_LOCK:
        path = ssh_key_path()
        if path.parent.is_symlink():
            raise Refused("The SSH directory must be inside the box's home.")
        path.unlink(missing_ok=True)
        path.with_suffix(".pub").unlink(missing_ok=True)


def describe_ssh() -> dict:
    """Whether there is a key, and its public half and fingerprint: never the private half."""
    with _SSH_LOCK:
        path = ssh_key_path()
        info = {"set": path.exists() or path.is_symlink()}
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return info
        # Derive the public key from the active private key. A file named .pub
        # might have been replaced with something private or be out of date.
        try:
            result = subprocess.run(
                [SSH_KEYGEN, "-y", "-P", "", "-f", str(path)],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True, timeout=10,
            )
            algorithm, encoded, *_ = result.stdout.split(maxsplit=2)
            blob = base64.b64decode(encoded, validate=True)
        except (OSError, ValueError, subprocess.SubprocessError):
            return info
        fingerprint = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
        return {**info, "public": f"{algorithm} {encoded}", "fingerprint": f"SHA256:{fingerprint}"}


def ensure_ssh() -> dict:
    """Create the key if absent, and return public metadata for the installed key."""
    with _SSH_LOCK:
        path = ssh_key_path()
        if not path.exists() and not path.is_symlink():
            generate_ssh()
        return describe_ssh()


def env_path() -> Path:
    """The settings file: NAME=VALUE lines, read by the supervisor and by shells."""
    return home() / ".config/opsbox/env"


def _hidden_path() -> Path:
    return home() / ".config/opsbox/env-hidden.json"


def _parse_env(text: str) -> dict[str, str]:
    """NAME=VALUE lines; anything else in the file is ignored. Only \\n ends a line, as for bash."""
    result: dict[str, str] = {}
    for line in text.split("\n"):
        name, separator, value = line.partition("=")
        if separator and ENV_NAME.fullmatch(name):
            result[name] = value.strip()
    return result


def read_env_file(path: Path) -> dict[str, str]:
    """The settings a process starts with: what the file says, minus anything the page refuses.

    At the point of use, because the file can be edited by hand from a shell, and
    a sign-in-replacing variable would stop Remote Control starting without a word.
    """
    try:
        env = _parse_env(path.read_text(errors="replace"))
    except OSError:
        return {}
    return {name: value for name, value in env.items() if not env_refusal(name)}


def _read_env() -> dict[str, str]:
    """Everything in the file, so even a setting the page would refuse can be seen and removed."""
    try:
        return _parse_env(env_path().read_text(errors="replace"))
    except OSError:
        return {}


def _read_hidden() -> set[str] | None:
    """The names whose values the page never sends; None if the list can't be read."""
    try:
        names = json.loads(_hidden_path().read_text())
    except FileNotFoundError:
        return set()
    except (OSError, ValueError):
        return None
    return {name for name in names if isinstance(name, str)} if isinstance(names, list) else None


def _looks_secret(name: str, value: str) -> bool:
    """Whether a setting should be hidden whatever anyone ticked."""
    if SECRET_NAME.search(name):
        return True
    for separator in URL_SEPARATOR.finditer(value):
        end = USERINFO_END.search(value, separator.end())
        if end is None or end.group() != "@" or end.start() == separator.end():
            continue
        scheme = value[max(0, separator.start() - 5):separator.start()].lower()
        if scheme.endswith(("http", "https")) or ":" in value[separator.end():end.start() - 1]:
            return True
    return False


def _save(env: dict[str, str], hidden: set[str]) -> None:
    """Write both files; the hidden list first, so a crash between them hides too much, not too little."""
    _write_private(_hidden_path(), json.dumps(sorted(hidden & env.keys())))
    _write_private(env_path(), "".join(f"{name}={value}\n" for name, value in env.items()))


def env_rows() -> list[dict]:
    """Every setting for the page, sorted by name, with hidden values left out.

    Decided here as well as when saving: the file may have been written by an
    older version or by hand, and a list that can't be read hides everything.
    """
    with _ENV_LOCK:
        env = _read_env()
        listed = _read_hidden()
    rows = []
    for name in sorted(env):
        hidden = listed is None or name in listed or _looks_secret(name, env[name])
        row = {"name": name, "hidden": hidden, "value": None if hidden else env[name]}
        # Saved before it was refused: listed, so it can be removed, but never applied.
        if reason := env_refusal(name):
            row["refused"] = reason
        rows.append(row)
    return rows


def env_value(name: str) -> tuple[str, bool] | None:
    """Read a saved value and its visibility together for the provisioning API."""
    with _ENV_LOCK:
        value = _read_env().get(name)
        if value is None:
            return None
        listed = _read_hidden()
        return value, listed is None or name in listed or _looks_secret(name, value)


def set_env(name: str, value: str, *, hidden: bool = False) -> tuple[str, bool]:
    """Save a setting, refusing a bad name or value with the reason.

    Once hidden it stays hidden: a rotated token saved without ticking the box
    mustn't appear on the page. To show one again, remove it and add it back.
    """
    if not ENV_NAME.fullmatch(name):
        raise Refused("A setting's name is letters, digits and underscores, and doesn't start with a digit.")
    if reason := env_refusal(name):
        raise Refused(f"{name}: {reason}")
    value = value.strip()
    if not value:
        raise Refused("Give it a value, or use Remove.")
    if UNSAFE_IN_VALUE.search(value) or len(value) > MAX_ENV_VALUE:
        raise Refused("That value has a line break or a control character, or is too long.")
    with _ENV_LOCK:
        env = _read_env()
        listed = _read_hidden()
        # A list that couldn't be read means everything already there stays hidden.
        names = set(env) if listed is None else listed
        env[name] = value
        if hidden or _looks_secret(name, value):
            names.add(name)
        _save(env, names)
        return value, name in names


def remove_env(name: str) -> None:
    """Remove a setting, whatever put it there."""
    with _ENV_LOCK:
        env = _read_env()
        env.pop(name, None)
        listed = _read_hidden()
        names = set(env) if listed is None else listed & env.keys()
        # Remove the value before its hidden marker. A failed removal must
        # leave that marker in place as long as the old value is still there.
        _write_private(env_path(), "".join(f"{key}={value}\n" for key, value in env.items()))
        _write_private(_hidden_path(), json.dumps(sorted(names)))
