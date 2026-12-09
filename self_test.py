"""Exercise the local Streamable HTTP endpoint without editing project files."""

import argparse
import asyncio
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
SERVER = HERE / "readonly_mcp.py"
ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}


def verify(name, condition):
    print(f"{'PASS' if condition else 'FAIL'} {name}", flush=True)
    return bool(condition)


@asynccontextmanager
async def running_client(roots, port, path):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
    env = dict(os.environ, MCP_ROOTS=":".join(map(str, roots)),
               MCP_HOST="127.0.0.1", MCP_PORT=str(port), MCP_PATH=path)
    with tempfile.TemporaryFile(mode="w+", dir=HERE) as startup_log:
        proc = subprocess.Popen(
            [sys.executable, str(SERVER)], cwd=HERE, env=env,
            stdout=startup_log, stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(150):
                if proc.poll() is not None:
                    startup_log.seek(0)
                    # Server startup diagnostics may contain a configured HTTP path.
                    log = startup_log.read(8192).replace(path, "<MCP_PATH>")
                    raise RuntimeError(f"test server exited during startup ({proc.returncode}): {log}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except ConnectionRefusedError:
                    await asyncio.sleep(0.1)
            else:
                raise RuntimeError("test server did not begin listening")

            url = f"http://127.0.0.1:{port}{path}"
            async with streamablehttp_client(url) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    yield client
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def response_text(result):
    return "".join(block.text for block in result.content if block.type == "text")


async def project_checks(client, root, sample):
    try:
        from json import loads

        relative_path = str(sample.relative_to(root))
        lines = sample.read_text(encoding="utf-8-sig").splitlines()
        line_number, query = next(
            (index, line) for index, line in enumerate(lines, 1) if line.strip()
        )
        tool_list = await client.list_tools()
        actual = {tool.name for tool in tool_list.tools}
        statuses = [
            verify("tools/list contains exactly the four tools",
                   len(tool_list.tools) == 4 and actual ==
                   {"list_dir", "file_info", "read_file", "search_text"}),
            verify("all four annotations on every tool",
                   len(tool_list.tools) == 4 and all(
                       tool.annotations is not None
                       and tool.annotations.model_dump(by_alias=True, exclude_none=True) == ANNOTATIONS
                       for tool in tool_list.tools)),
        ]
        result = await client.call_tool("list_dir", {
            "path": str(sample.parent.relative_to(root)), "max_depth": 1,
        })
        entries = loads(response_text(result))["entries"] if not result.isError else []
        statuses.append(verify("list_dir in the research project", any(
            item["path"] == sample.name and item["size_bytes"] == sample.stat().st_size
            for item in entries)))
        result = await client.call_tool("file_info", {"path": str(sample)})
        info = loads(response_text(result)) if not result.isError else {}
        statuses.append(verify("file_info size, UTC mtime and line count",
                               info.get("size_bytes") == sample.stat().st_size
                               and info.get("total_lines") == len(lines)
                               and datetime.fromisoformat(info["modified_utc"]).timestamp()
                               == sample.stat().st_mtime_ns // 1000 / 1000000))
        result = await client.call_tool("read_file", {"path": relative_path, "max_lines": 1})
        statuses.append(verify("read_file relative path and line number",
                               not result.isError
                               and response_text(result).splitlines()[0] == f"1: {lines[0]}"))
        result = await client.call_tool("search_text", {"query": query, "path": relative_path})
        statuses.append(verify("search_text in the research project",
                               not result.isError
                               and f"{sample.name}:{line_number}:" in response_text(result)))
        for path, reason in (
            ("/etc/passwd", "outside allowed roots"),
            ("../../.ssh/id_rsa", "parent traversal"),
            (".env", "sensitive"),
        ):
            result = await client.call_tool("read_file", {"path": path})
            statuses.append(verify(f"read_file rejects {path}",
                                   result.isError and reason in response_text(result).lower()))
        return all(statuses)
    except (KeyError, ValueError, IndexError, StopIteration) as error:
        return verify(f"research project tool responses ({type(error).__name__})", False)


async def fixture_checks(port, path):
    from json import loads

    with tempfile.TemporaryDirectory(prefix=".self-test-", dir=HERE) as temporary:
        base = Path(temporary)
        first, second = base / "one", base / "two words"
        first.mkdir()
        second.mkdir()
        (first / "notes.txt").write_text("one\nNeedle two\nNeedle three\n", encoding="utf-8")
        (first / "chunk.txt").write_text("甲" * 60050 + "\nnext\n", encoding="utf-8")
        (first / "archive.txt").write_text("Needle\n" + "x" * 2_097_152, encoding="utf-8")
        (first / "binary.txt").write_bytes(b"Needle\x00\xff\n")
        (first / "notes.log").write_text("Needle other extension\n", encoding="utf-8")
        (first / ".env").write_text("Needle hidden\n", encoding="utf-8")
        (first / "hidden.txt").symlink_to(".env")
        (first / "inside.txt").symlink_to("notes.txt")
        (first / "outside.txt").symlink_to("../outside.txt")
        (base / "outside.txt").write_text("Needle outside\n", encoding="utf-8")
        (second / "second.txt").write_text("second project\n", encoding="utf-8")
        os.mkfifo(first / "pipe")
        statuses = []
        async with running_client((first, second), port, path) as client:
            result = await client.call_tool("list_dir", {})
            roots = loads(response_text(result))["roots"] if not result.isError else []
            statuses.append(verify("list_dir discovers both allowed roots",
                                   {(item["name"], item["path"]) for item in roots}
                                   == {("one", str(first)), ("two words", str(second))}))
            result = await client.call_tool("read_file", {"path": str(second / "second.txt")})
            statuses.append(verify("absolute path in the second root",
                                   not result.isError and response_text(result) == "1: second project"))
            result = await client.call_tool("list_dir", {"path": "."})
            entries = loads(response_text(result))["entries"] if not result.isError else []
            names = {entry["path"] for entry in entries}
            statuses.append(verify("directory output hides sensitive paths and unsafe entries",
                                   "notes.txt" in names and not
                                   {".env", "outside.txt", "hidden.txt", "pipe"} & names))
            for tool in ("list_dir", "file_info", "read_file", "search_text"):
                args = {"path": "outside.txt"}
                if tool == "search_text":
                    args["query"] = "Needle"
                result = await client.call_tool(tool, args)
                statuses.append(verify(f"{tool} rejects an outward symlink",
                                       result.isError and
                                       "outside allowed roots" in response_text(result).lower()))
            for file, reason in (("hidden.txt", "sensitive"), ("binary.txt", "binary"),
                                 ("pipe", "regular file")):
                result = await client.call_tool("read_file", {"path": file})
                statuses.append(verify(f"read_file rejects {file}",
                                       result.isError and reason in response_text(result).lower()))
            result = await client.call_tool("read_file", {"path": "inside.txt", "max_lines": 1})
            statuses.append(verify("an internal symlink resolves to an allowed file",
                                   not result.isError and response_text(result).startswith("1: one\n")))
            result = await client.call_tool("file_info", {"path": "archive.txt"})
            info = loads(response_text(result)) if not result.isError else {}
            statuses.append(verify("large file metadata skips line counting",
                                   info.get("total_lines", 0) is None and info.get("size_bytes", 0)
                                   > 2_097_152))
            result = await client.call_tool("read_file", {"path": "chunk.txt"})
            page = response_text(result)
            next_page = await client.call_tool("read_file", {"path": "chunk.txt", "start_line": 2})
            statuses.append(verify("character cap and resume after a clipped line",
                                   not result.isError and len(page) <= 60000
                                   and "start_line=2" in page and not next_page.isError
                                   and response_text(next_page) == "2: next"))
            result = await client.call_tool("search_text", {"query": "needle", "file_glob": "*.txt"})
            statuses.append(verify("search honors the glob and skips binary, large and sensitive files",
                                   not result.isError and response_text(result).splitlines()
                                   == ["notes.txt:2: Needle two", "notes.txt:3: Needle three"]))
            result = await client.call_tool("search_text", {
                "query": "Needle", "path": "notes.txt", "case_sensitive": True, "max_matches": 1,
            })
            statuses.append(verify("search respects max_matches",
                                   not result.isError and response_text(result) == "notes.txt:2: Needle two"))
            result = await client.call_tool("search_text", {
                "query": "needle", "path": "notes.txt", "case_sensitive": True,
            })
            statuses.append(verify("search respects case_sensitive",
                                   not result.isError and response_text(result) == "No matches."))
        return all(statuses)


async def main(port, path, root, sample):
    if not verify("test server script is present", SERVER.is_file()):
        return 1
    if port == 0:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
    project = tempfile.TemporaryDirectory(prefix=".self-test-", dir=HERE) if root is None else nullcontext(root)
    with project as directory:
        test_root = Path(directory).resolve(strict=True)
        if root is None:
            (test_root / "README.md").write_text("MCP self-test fixture\nSecond line\n", encoding="utf-8")
        sample_file = (test_root / sample).resolve(strict=True)
        if not sample_file.is_relative_to(test_root) or not sample_file.is_file():
            verify("sample is a regular file inside the test root", False)
            return 1
        async with running_client((test_root,), port, path) as client:
            project_ok = await project_checks(client, test_root, sample_file)
            import httpx

            async with httpx.AsyncClient(trust_env=False) as http:
                url = f"http://127.0.0.1:{port}{path}"
                result = await http.post(url, headers={"Origin": "https://example.invalid"})
                origin_ok = verify("HTTP endpoint rejects an unrelated browser origin",
                                   result.status_code == 403)
                result = await http.post(url, headers={"Host": "example.invalid"})
                host_ok = verify("HTTP endpoint rejects a non-loopback Host",
                                 result.status_code == 400)
    fixtures_ok = await fixture_checks(port, path)
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
    verify("temporary servers stopped and port released", True)
    return 0 if project_ok and origin_ok and host_ok and fixtures_ok else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0, help="Use 0 to select an unused loopback port")
    parser.add_argument("--path", default=os.getenv("MCP_PATH", "/mcp"))
    parser.add_argument("--root", type=Path, help="Optional real project to test in read-only mode")
    parser.add_argument("--sample", type=Path, default=Path("README.md"),
                        help="UTF-8 sample file relative to --root")
    arguments = parser.parse_args()
    if not 0 <= arguments.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if arguments.root is None and arguments.sample != Path("README.md"):
        parser.error("--sample requires --root")
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
    try:
        sys.exit(asyncio.run(asyncio.wait_for(
            main(arguments.port, arguments.path, arguments.root, arguments.sample), timeout=70
        )))
    except Exception as error:
        print(f"FAIL test execution: {type(error).__name__}", file=sys.stderr)
        if isinstance(error, RuntimeError):
            print(str(error).replace(arguments.path, "<MCP_PATH>"), file=sys.stderr)
        sys.exit(1)
