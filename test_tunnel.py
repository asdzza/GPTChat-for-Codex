#!/usr/bin/env python3
"""Read the private setup file, initialize the tunnel, and check readiness."""

from configparser import ConfigParser, Error as ConfigError
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from yaml import YAMLError, safe_load


HERE = Path(__file__).resolve().parent
SYSTEMCTL = ["systemctl", "--user"]
TUNNEL_ID = re.compile(r"tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}\Z")


def private_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError(f"{path.name} 必须是当前用户所有、权限为 600 的普通文件。")


def read_settings(path):
    private_file(path)
    config = ConfigParser(interpolation=None)
    try:
        with path.open(encoding="utf-8") as source:
            config.read_file(source)
        section = config["tunnel"]
        tunnel_id = section["tunnel_id"].strip()
        new_key = section["runtime_api_key"].strip()
    except (ConfigError, UnicodeError, KeyError) as error:
        raise ValueError("setup.ini 格式有误，请保留 [tunnel] 和两个原始字段。") from error
    if not TUNNEL_ID.fullmatch(tunnel_id):
        raise ValueError("请在 setup.ini 的 tunnel_id 一栏填写完整的隧道 ID。")
    if new_key and not all(33 <= ord(char) <= 126 and char not in "\"'" for char in new_key):
        raise ValueError("runtime_api_key 一栏只填写 key 本身，无需加引号。")
    return tunnel_id, new_key


def read_profile(path):
    private_file(path)
    try:
        data = safe_load(path.read_text(encoding="utf-8"))
        return data["control_plane"]["tunnel_id"], data["health"]["listen_addr"]
    except (YAMLError, UnicodeError, TypeError, KeyError) as error:
        raise ValueError("现有 research-readonly.yaml 无法解析。") from error


def write_key(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".runtime-key-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def initialize(folder, tunnel_id, new_key, profile):
    key_path = folder / "runtime.key"
    try:
        private_file(key_path)
        prior_key = key_path.read_bytes()
    except FileNotFoundError:
        prior_key = None
    active_key = new_key.encode("ascii") if new_key else (prior_key or b"").strip()
    if not active_key or not all(33 <= value <= 126 for value in active_key):
        raise ValueError("请填写 runtime_api_key，或提供已有的单行 runtime.key。")

    had_profile = profile.exists() or profile.is_symlink()
    if had_profile and read_profile(profile)[0] != tunnel_id:
        raise ValueError("setup.ini 的 tunnel_id 与已有的 research-readonly 配置不一致。")

    replaced = prior_key is None or active_key != prior_key.strip()
    if replaced:
        write_key(key_path, active_key + b"\n")
    try:
        print("正在运行隧道初始化和 doctor 检查。", flush=True)
        check = subprocess.run(
            [HERE / "init_tunnel.sh", tunnel_id], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90,
        )
        if check.returncode:
            details = check.stdout.replace(active_key, b"[redacted]").decode("utf-8", errors="replace")
            print(details.rstrip(), file=sys.stderr)
            raise ValueError(f"隧道初始化或 doctor 检查失败，退出码为 {check.returncode}。")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        if replaced:
            if prior_key is None:
                key_path.unlink(missing_ok=True)
            else:
                write_key(key_path, prior_key)
        if not had_profile:
            profile.unlink(missing_ok=True)
        raise


def main():
    folder = Path.home() / ".config/tunnel-client"
    profile = folder / "research-readonly.yaml"
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("~/.config/tunnel-client 必须由当前用户所有，权限为 700。")
        fcntl.flock(directory, fcntl.LOCK_EX)
        tunnel_id, new_key = read_settings(folder / "setup.ini")
        subprocess.run([*SYSTEMCTL, "start", "mcp-readonly.service"], check=True, timeout=30)
        initialize(folder, tunnel_id, new_key, profile)
        _, health = read_profile(profile)
        if not isinstance(health, str) or not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", health):
            raise ValueError("隧道健康检查地址必须绑定 127.0.0.1。")
        subprocess.run([*SYSTEMCTL, "enable", "mcp-tunnel.service"], check=True, timeout=30)
        subprocess.run([*SYSTEMCTL, "restart", "mcp-tunnel.service"], check=True, timeout=30)
        readiness_url = f"http://{health}/readyz"
        ready = subprocess.run(
            ["curl", "--noproxy", "127.0.0.1,localhost", "--silent", "--fail",
             "--output", "/dev/null", "--retry", "15", "--retry-connrefused",
             "--retry-delay", "2", "--max-time", "4", "--write-out", "%{http_code}",
             readiness_url],
            stdout=subprocess.PIPE, timeout=95,
        )
        if ready.returncode or ready.stdout != b"200":
            raise ValueError("隧道服务已启动，/readyz 尚未通过。可查看 journalctl --user -u mcp-tunnel.service。")
        print(f"PASS doctor 和 {readiness_url}，隧道已就绪。")
    finally:
        os.close(directory)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
