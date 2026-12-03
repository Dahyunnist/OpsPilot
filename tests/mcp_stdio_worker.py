"""Bounded MCP stdio Client worker, launched by test_mcp_stdio_bounded."""

from __future__ import annotations

import anyio
import asyncio
import faulthandler
from pathlib import Path
import sys

pid_file = Path(sys.argv[1])
status_file = Path(sys.argv[2])
root = Path(sys.argv[3])
status_file.write_text("worker-start", encoding="ascii")
from mcp import Client, StdioServerParameters
import mcp.client.stdio as stdio
status_file.write_text("imports-done", encoding="ascii")


async def main() -> None:
    status_file.write_text("main-enter", encoding="ascii")
    original = stdio.create_windows_process if sys.platform == "win32" else stdio.anyio.open_process

    async def capture(*args, **kwargs):
        process = await original(*args, **kwargs)
        pid_file.write_text(str(process.pid), encoding="ascii")
        return process

    async def capture_spawn(*args, **kwargs):
        process = await original_spawn(*args, **kwargs)
        pid_file.write_text(str(process.pid), encoding="ascii")
        return process

    original_spawn = stdio.anyio.open_process
    stdio.anyio.open_process = capture_spawn

    if sys.platform == "win32":
        stdio.create_windows_process = capture
    else:
        stdio.anyio.open_process = capture

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "opspilot.mcp_servers", "logs", "--data", str(root / "data/incidents.jsonl")],
        env={"PYTHONPATH": str(root)},
    )
    status_file.write_text("before-client", encoding="ascii")
    with anyio.fail_after(5):
        async with Client(params) as client:
            status_file.write_text("client-entered", encoding="ascii")
            tools = await client.list_tools()
            assert [tool.name for tool in tools.tools] == ["query_logs"]
            result = await client.call_tool("query_logs", {
                "incident_id": "pool-01", "start": "2026-10-19T09:00:00Z",
                "end": "2026-10-19T09:15:00Z", "limit": 10,
            })
            assert "pool-01-l1" in result.content[0].text


if __name__ == "__main__":
    status_file.write_text("before-asyncio", encoding="ascii")
    faulthandler.dump_traceback_later(3, file=sys.stderr)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    status_file.write_text("loop-created", encoding="ascii")
    loop.run_until_complete(main())
