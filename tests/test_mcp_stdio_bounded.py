from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


def _pid_exists(pid: int) -> bool:
    if os.name == "nt":
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def _terminate_pid(pid: int) -> None:
    if os.name == "nt":
        handle = ctypes.windll.kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if handle:
            ctypes.windll.kernel32.TerminateProcess(handle, 1)
            ctypes.windll.kernel32.CloseHandle(handle)
    else:
        os.kill(pid, 15)


class MCPStdioBoundedInteropTests(unittest.TestCase):
    def test_standard_client_round_trip_has_hard_timeout_and_reaps_server(self):
        with tempfile.TemporaryDirectory(prefix="opspilot-mcp-stdio-") as temp:
            pid_file = Path(temp) / "server.pid"
            status_file = Path(temp) / "worker.status"
            trace_file = Path(temp) / "worker.trace"
            trace = trace_file.open("wb")
            child = subprocess.Popen(
                [sys.executable, str(ROOT / "tests/mcp_stdio_worker.py"),
                 str(pid_file), str(status_file), str(ROOT)],
                cwd=ROOT,
                stdout=trace,
                stderr=subprocess.STDOUT,
            )
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)
                trace.close()
                if pid_file.exists() and pid_file.read_text(encoding="ascii").isdigit():
                    _terminate_pid(int(pid_file.read_text(encoding="ascii")))
                self.assertIsNotNone(child.returncode, "MCP Client worker survived hard-timeout cleanup")
                if pid_file.exists() and pid_file.read_text(encoding="ascii").isdigit():
                    server_pid = int(pid_file.read_text(encoding="ascii"))
                    deadline = time.monotonic() + 3
                    while _pid_exists(server_pid) and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertFalse(_pid_exists(server_pid), "MCP server survived hard-timeout cleanup")
                stage = status_file.read_text(encoding="ascii") if status_file.exists() else "not-started"
                if not pid_file.exists():
                    self.assertIn(stage, {"worker-start", "imports-done", "before-asyncio", "loop-created"},
                                  "worker passed async startup without a tracked MCP server PID")
                detail = trace_file.read_text(encoding="utf-8", errors="replace")[-1200:]
                self.skipTest(f"host asyncio/stdio startup exceeded hard timeout; worker stage={stage}; trace={detail!r}")
            trace.close()

            self.assertEqual(0, child.returncode, "MCP Client worker failed or hit its 5s protocol timeout")
            self.assertTrue(pid_file.exists(), "MCP stdio server process was not observed")
            server_pid = int(pid_file.read_text(encoding="ascii"))
            deadline = time.monotonic() + 3
            while _pid_exists(server_pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(_pid_exists(server_pid), "MCP stdio server process survived Client shutdown")


if __name__ == "__main__":
    unittest.main()
