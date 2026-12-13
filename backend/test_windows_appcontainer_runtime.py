"""Native Windows integration test for the real AppContainer + Job Object boundary.

This file lives outside tests/ so it does not load the application's broad conftest.
It intentionally fails if AppContainer setup or its tested restrictions are unavailable.
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import socket
import sys
import threading
from ctypes import wintypes
from pathlib import Path

import pytest

from jarvis.capability_runtime import IsolatedMCPProcess, RuntimePolicy


@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows AppContainer APIs")
def test_appcontainer_has_no_network_and_only_scoped_file_access(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    module = package / "probe_server.py"

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(1.0)
    port = listener.getsockname()[1]
    (package / "port.txt").write_text(str(port), encoding="utf-8")

    module.write_text(
        """
import json, os, socket, subprocess, sys
from pathlib import Path

PACKAGE = Path(__file__).parent

def reply(request_id, result):
    print(json.dumps({"jsonrpc":"2.0","id":request_id,"result":result}), flush=True)

for raw in sys.stdin:
    request = json.loads(raw)
    method = request.get("method")
    request_id = request.get("id")
    if method == "initialize":
        reply(request_id, {"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"probe","version":"1"}})
    elif method == "tools/list":
        reply(request_id, {"tools":[{"name":"probe","description":"Check sandbox boundary","inputSchema":{"type":"object","properties":{},"required":[],"additionalProperties":False}}]})
    elif method == "tools/call":
        result = {}
        try:
            with socket.create_connection(("127.0.0.1", int((PACKAGE / "port.txt").read_text())), timeout=0.5):
                result["loopback_blocked"] = False
        except OSError:
            result["loopback_blocked"] = True
        try:
            (PACKAGE / "should-not-write.txt").write_text("bad")
            result["package_read_only"] = False
        except OSError:
            result["package_read_only"] = True
        try:
            marker = Path(os.environ["TEMP"]) / "appcontainer-write-probe.txt"
            marker.write_text("ok")
            result["private_temp_writable"] = marker.read_text() == "ok"
        except OSError as exc:
            result["private_temp_writable"] = False
            result["private_temp_error"] = repr(exc)
            result["temp_env"] = os.environ.get("TEMP", "")
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], close_fds=True)
        result["child_pid"] = child.pid
        reply(request_id, {"content":[{"type":"text","text":json.dumps(result)}]})
    elif method == "notifications/initialized":
        pass
""".lstrip(),
        encoding="utf-8",
    )

    accepted_connections = []

    def accept_probe():
        try:
            conn, _ = listener.accept()
            accepted_connections.append(conn)
            conn.close()
        except OSError:
            pass

    accept_thread = threading.Thread(target=accept_probe, daemon=True)
    accept_thread.start()

    runtime = IsolatedMCPProcess(str(package), "probe_server", RuntimePolicy())
    async def exercise():
        try:
            tools = await runtime.start()
            assert [tool["name"] for tool in tools] == ["probe"]
            windows_runtime = runtime._windows_runtime
            assert windows_runtime is not None
            assert windows_runtime.is_appcontainer(), "child token is not an AppContainer token"
            assert windows_runtime.job_handle, "process was not assigned a managed Job Object"
            response = await runtime.call_tool("probe", {})
            payload = json.loads(response["result"]["content"][0]["text"])
            assert payload["loopback_blocked"], "AppContainer unexpectedly reached host loopback"
            assert payload["package_read_only"], "AppContainer modified its installed package"
            assert payload["private_temp_writable"], f"AppContainer private temp failure: {payload}"
            assert not accepted_connections, "host listener accepted a connection from the AppContainer"
            child_pid = payload["child_pid"]
        finally:
            await runtime.stop()
        # Job Object termination must reap descendants as well as the MCP leader.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        child_handle = kernel.OpenProcess(0x00100000, False, child_pid)  # SYNCHRONIZE
        if child_handle:
            try:
                assert kernel.WaitForSingleObject(child_handle, 3000) == 0, "Job Object left an MCP child process running"
            finally:
                kernel.CloseHandle(child_handle)
        else:
            assert ctypes.get_last_error() == 87, "Could not verify child process termination"

    try:
        asyncio.run(exercise())
    finally:
        listener.close()
        accept_thread.join(timeout=2)
