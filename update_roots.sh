#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# != 1 ]]; then
    printf 'Usage: %s "/path1:/path2"\n' "$0" >&2
    exit 2
fi

here=$(cd -- "$(dirname -- "$0")" && pwd -P)
cd -- "$here"
exec .venv/bin/python -B - "$1" <<'PY'
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from readonly_mcp import configured_roots


config = Path.home() / ".config/mcp-readonly.env"
root_line = re.compile(r"^[ \t]*MCP_ROOTS[ \t]*=.*$", re.MULTILINE)


def replace_config(content):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=config.parent,
                                         prefix=".mcp-readonly.", delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, config)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def select_restart():
    unit = ["systemctl", "--user"]
    if subprocess.run(
        [*unit, "is-active", "--quiet", "mcp-readonly.service"], stderr=subprocess.DEVNULL
    ).returncode == 0:
        return [*unit, "restart", "mcp-readonly.service"]
    if subprocess.run(
        ["tmux", "-L", "mcp-readonly", "has-session", "-t", "=research-readonly"],
        stderr=subprocess.DEVNULL,
    ).returncode == 0:
        return [str(Path.cwd() / "start_tmux.sh"), "restart-mcp"]
    load_state = subprocess.run(
        [*unit, "show", "mcp-readonly.service", "--property=LoadState", "--value"],
        capture_output=True, text=True,
    )
    if load_state.returncode == 0 and load_state.stdout.strip() == "loaded":
        return [*unit, "restart", "mcp-readonly.service"]
    raise ValueError("No installed user MCP service or running tmux fallback was found")


def update(configured):
    roots = tuple(map(str, configured_roots(configured)))
    if any(":" in root or any(ord(char) < 32 for char in root) for root in roots):
        raise ValueError("Resolved root paths cannot contain colons or control characters")
    value = ":".join(roots)
    if not re.fullmatch(r"[A-Za-z0-9_./:-]+", value):
        escaped = "".join("\\" + char if char in '\\\"$\x60' else char for char in value)
        value = '"' + escaped + '"'
    info = config.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise ValueError("MCP environment file must be a regular, user-owned file with mode 0600")
    old_content = config.read_text(encoding="utf-8")
    new_content, matches = root_line.subn(lambda _: "MCP_ROOTS=" + value, old_content)
    if matches != 1:
        raise ValueError("Expected one MCP_ROOTS assignment in the environment file")
    restart = select_restart()
    replace_config(new_content)
    try:
        subprocess.run(restart, check=True)
    except (OSError, subprocess.CalledProcessError):
        replace_config(old_content)
        subprocess.run(restart, check=False)
        raise
    print("MCP_ROOTS updated and local MCP service restarted.")


directory_fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
try:
    fcntl.flock(directory_fd, fcntl.LOCK_EX)
    update(sys.argv[1])
except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
    sys.exit(str(error))
finally:
    os.close(directory_fd)
PY
