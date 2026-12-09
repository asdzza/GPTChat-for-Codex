"""Read allowlisted research files over local Streamable HTTP."""

import codecs
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import stat

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import PlainTextResponse


FILE_LIMIT = 2 * 1024 * 1024
PAGE_LIMIT = 60_000
READ_CHUNK = 4 * PAGE_LIMIT + 4
SAMPLE_SIZE = 8192
SENSITIVE_NAMES = {
    ".git", ".ssh", "__pycache__", "node_modules", ".venv", "venv", ".env",
    ".netrc", ".pypirc", "npmrc", ".npmrc", "authorized_keys", "credentials.json",
}
SENSITIVE_PATTERNS = (".env.*", "*.pem", "*.key", "*.p12", "id_rsa*", "id_ed25519*")
CONTROL_BYTES = re.compile(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]")
READONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)


def sensitive(parts):
    for part in parts:
        name = part.casefold()
        if name in SENSITIVE_NAMES or any(fnmatchcase(name, item) for item in SENSITIVE_PATTERNS):
            return True
    return False


def configured_roots(value):
    """Validate the colon-separated allowlist and return canonical roots in order."""
    roots = []
    for item in value.split(":"):
        path = Path(item)
        if not path.is_absolute() or sensitive(path.parts) or ".." in path.parts:
            raise ValueError("MCP_ROOTS must contain absolute, non-sensitive directory paths")
        if any(ord(char) < 32 for char in item):
            raise ValueError("MCP_ROOTS must not contain control characters")
        resolved = path.resolve(strict=True)
        if sensitive(resolved.parts) or not resolved.is_dir() or not os.access(
            resolved, os.R_OK | os.X_OK
        ):
            raise ValueError("each MCP root must be a readable, non-sensitive directory")
        roots.append(resolved)
    return tuple(dict.fromkeys(roots))


def resolve_path(value, roots):
    path = Path(value)
    if ".." in path.parts:
        raise ToolError("Access denied: parent traversal is forbidden")
    if sensitive(path.parts):
        raise ToolError("Access denied: sensitive path")
    if not path.is_absolute():
        path = roots[0] / path
    if not any(path.is_relative_to(root) for root in roots):
        raise ToolError("Access denied: path is outside allowed roots")
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError) as error:
        raise ToolError("Path cannot be resolved") from error
    if not any(resolved.is_relative_to(root) for root in roots):
        raise ToolError("Access denied: resolved path is outside allowed roots")
    if sensitive(resolved.parts):
        raise ToolError("Access denied: resolved path is sensitive")
    return resolved


@contextmanager
def pinned_path(path):
    """Open the checked canonical path component by component without following links."""
    flags = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/", flags | os.O_DIRECTORY)
    try:
        for index, part in enumerate(path.parts[1:], 2):
            directory_flag = os.O_DIRECTORY if index < len(path.parts) else 0
            child_fd = os.open(part, flags | directory_flag, dir_fd=fd)
            os.close(fd)
            fd = child_fd
        yield fd, os.fstat(fd)
    finally:
        os.close(fd)


@contextmanager
def open_target(path, kind):
    try:
        with pinned_path(path) as (fd, info):
            if kind == "file" and not stat.S_ISREG(info.st_mode):
                raise ToolError("Expected a regular file")
            if kind == "directory" and not stat.S_ISDIR(info.st_mode):
                raise ToolError("Expected a directory")
            # Reopen the pinned inode only after checking its type. In particular, opening
            # a FIFO or device for reading is never used to determine what kind of file it is.
            flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK
            opened = os.open(f"/proc/self/fd/{fd}", flags)
            try:
                yield opened, info
            finally:
                os.close(opened)
    except OSError as error:
        raise ToolError("Path is missing, unreadable, or changed during access") from error


def walk(directory, max_depth=None):
    pending = [(directory, 1)]
    while pending:
        parent, depth = pending.pop()
        try:
            with open_target(parent, "directory") as (fd, _), os.scandir(fd) as entries:
                for entry in entries:
                    if sensitive((entry.name,)):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    is_dir = stat.S_ISDIR(info.st_mode)
                    if not is_dir and not stat.S_ISREG(info.st_mode):
                        continue
                    child = parent / entry.name
                    yield child, info, is_dir
                    if is_dir and (max_depth is None or depth < max_depth):
                        pending.append((child, depth + 1))
        except ToolError:
            if parent == directory:
                raise


def decode_text(data, *, start=False, partial=False):
    if CONTROL_BYTES.search(data):
        raise ToolError("Binary files cannot be read as text")
    encoding = "utf-8-sig" if start else "utf-8"
    try:
        return codecs.getincrementaldecoder(encoding)().decode(data, final=not partial)
    except UnicodeDecodeError as error:
        raise ToolError("Binary files or text with unsupported encoding cannot be read") from error


def read_page(stream, start_line, max_lines):
    sample = stream.read(SAMPLE_SIZE + 1)
    decode_text(sample[:SAMPLE_SIZE], start=True, partial=len(sample) > SAMPLE_SIZE)
    stream.seek(0)
    for _ in range(1, start_line):
        chunk = stream.readline(READ_CHUNK)
        while len(chunk) == READ_CHUNK and not chunk.endswith(b"\n"):
            chunk = stream.readline(READ_CHUNK)
        if not chunk and not stream.peek(1):
            return "No lines at or after start_line."

    rows = []
    used = 0
    # Reserve room for a pagination instruction, including the line number.
    budget = PAGE_LIMIT - 128
    for line_number in range(start_line, start_line + max_lines):
        raw = stream.readline(READ_CHUNK)
        if not raw:
            return "\n".join(rows) if rows else "No lines at or after start_line."
        partial = len(raw) == READ_CHUNK and not raw.endswith(b"\n")
        line = decode_text(raw, start=line_number == 1, partial=partial).rstrip("\r\n")
        row = f"{line_number}: {line}"
        if partial or used + len(row) + 1 > budget:
            if rows:
                rows.append(f"[More text. Continue with start_line={line_number}.]")
            else:
                rows.extend((row[:budget - 1] + "…",
                             f"[Line clipped. Continue with start_line={line_number + 1}.]"))
            return "\n".join(rows)
        rows.append(row)
        used += len(row) + 1
    if stream.peek(1):
        rows.append(f"[More text. Continue with start_line={start_line + max_lines}.]")
    return "\n".join(rows)


def search_file(file, size, pattern, label):
    if size > FILE_LIMIT:
        return
    try:
        with open_target(file, "file") as (fd, _), os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(FILE_LIMIT + 1)
        if len(data) > FILE_LIMIT:
            return
        text = decode_text(data, start=True)
    except ToolError:
        return

    for number, line in enumerate(text.split("\n"), 1):
        match = pattern.search(line)
        if match:
            start = max(0, match.start() - 80)
            end = start + 240
            before = "…" if start else ""
            after = "…" if end < len(line) else ""
            yield f"{label}:{number}: {before}{line[start:end].strip()}{after}"


def make_server(roots):
    server = FastMCP("Research Read Only", mask_error_details=True)

    @server.tool(annotations=READONLY)
    def list_dir(path: str = "", max_depth: int = 2, max_entries: int = 200) -> dict:
        """List allowed directories and regular files. With multiple roots, omit path to find them."""
        if max_depth < 0 or max_entries < 1:
            raise ToolError("max_depth must be nonnegative and max_entries must be positive")
        if not path and len(roots) > 1:
            return {"roots": [{"name": root.name or "/", "path": str(root)} for root in roots]}
        directory = resolve_path(path, roots)
        entries = []
        truncated = False
        with open_target(directory, "directory"):
            if max_depth:
                for child, info, is_dir in walk(directory, max_depth):
                    if len(entries) == max_entries:
                        truncated = True
                        break
                    entries.append({
                        "path": str(child.relative_to(directory)),
                        "type": "directory" if is_dir else "file",
                        "size_bytes": None if is_dir else info.st_size,
                    })
        return {"directory": str(directory), "entries": entries, "truncated": truncated}

    @server.tool(annotations=READONLY)
    def file_info(path: str) -> dict:
        """Get file size, UTC modification time and line count when inexpensive and text."""
        file = resolve_path(path, roots)
        with open_target(file, "file") as (fd, info):
            total_lines = None
            status = "skipped for large file (over 2 MiB)"
            if info.st_size <= FILE_LIMIT:
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    data = stream.read(FILE_LIMIT + 1)
                if len(data) <= FILE_LIMIT:
                    try:
                        text = decode_text(data, start=True)
                    except ToolError:
                        status = "unavailable for binary or unsupported encoding"
                    else:
                        total_lines = text.count("\n") + bool(text and not text.endswith("\n"))
                        status = "counted"
        seconds, nanoseconds = divmod(info.st_mtime_ns, 1_000_000_000)
        modified = datetime.fromtimestamp(seconds, timezone.utc) + timedelta(
            microseconds=nanoseconds // 1000
        )
        return {
            "path": str(file),
            "size_bytes": info.st_size,
            "modified_utc": modified.isoformat(),
            "total_lines": total_lines,
            "line_count_status": status,
        }

    @server.tool(annotations=READONLY)
    def read_file(path: str, start_line: int = 1, max_lines: int = 300) -> str:
        """Read numbered UTF-8 text lines. Use the returned start_line for the next page."""
        if start_line < 1 or max_lines < 1:
            raise ToolError("start_line and max_lines must be positive")
        file = resolve_path(path, roots)
        with open_target(file, "file") as (fd, _), os.fdopen(fd, "rb", closefd=False) as stream:
            return read_page(stream, start_line, max_lines)

    @server.tool(annotations=READONLY)
    def search_text(query: str, path: str = "", file_glob: str = "*",
                    case_sensitive: bool = False, max_matches: int = 50) -> str:
        """Search for literal text under a directory or in one file. Results are path:line: excerpt."""
        if not query or max_matches < 1:
            raise ToolError("query must be nonempty and max_matches must be positive")
        target = resolve_path(path, roots)
        pattern = re.compile(re.escape(query), 0 if case_sensitive else re.IGNORECASE)
        try:
            with pinned_path(target) as (_, info):
                is_dir = stat.S_ISDIR(info.st_mode)
                if not is_dir and not stat.S_ISREG(info.st_mode):
                    raise ToolError("Expected a regular file or directory")
        except OSError as error:
            raise ToolError("Search path is missing or unreadable") from error
        files = walk(target) if is_dir else ((target, info, False),)
        matches = []
        for file, metadata, directory in files:
            if directory:
                continue
            label = str(file.relative_to(target)) if is_dir else file.name
            if not (fnmatchcase(file.name, file_glob) or fnmatchcase(label, file_glob)):
                continue
            for match in search_file(file, metadata.st_size, pattern, label):
                matches.append(match)
                if len(matches) == max_matches:
                    return "\n".join(matches)
        return "\n".join(matches) if matches else "No matches."

    return server


class LocalOriginMiddleware:
    def __init__(self, app, port):
        self.app = app
        self.origins = {f"http://127.0.0.1:{port}".encode(), f"http://localhost:{port}".encode()}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and any(
            name == b"origin" and value not in self.origins for name, value in scope["headers"]
        ):
            await PlainTextResponse("Origin is not allowed", status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def main():
    host = os.environ.get("MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_PORT", "8767"))
    path = os.environ.get("MCP_PATH", "/mcp")
    if host != "127.0.0.1":
        raise SystemExit("MCP_HOST must be 127.0.0.1")
    if not 1 <= port <= 65535:
        raise SystemExit("MCP_PORT must be between 1 and 65535")
    if not re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", path):
        raise SystemExit("MCP_PATH must be a slash-prefixed HTTP path")
    try:
        roots = configured_roots(os.environ.get("MCP_ROOTS", ""))
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"Invalid MCP_ROOTS: {error}") from error
    make_server(roots).run(
        transport="streamable-http", host=host, port=port, path=path,
        stateless_http=True, show_banner=False,
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"]),
            Middleware(LocalOriginMiddleware, port=port),
        ],
        uvicorn_config={"access_log": False, "proxy_headers": False},
    )


if __name__ == "__main__":
    main()
