"""Fail-closed isolated MCP runtime for JARVIS-managed Python capabilities.

Only a verified package directory and a Python module entry point are accepted.
The runtime is Linux+bubblewrap only in this milestone; unsupported hosts stay disabled.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class IsolationUnavailable(RuntimeError):
    """The host cannot enforce the required isolation policy."""


class MCPProtocolError(RuntimeError):
    """The child process did not speak the expected MCP stdio protocol."""


@dataclass(frozen=True)
class RuntimePolicy:
    timeout_seconds: float = 20.0
    startup_timeout_seconds: float = 12.0
    max_message_bytes: int = 1_048_576
    memory_bytes: int = 256 * 1024 * 1024
    cpu_seconds: int = 30
    max_processes: int = 32
    max_temp_bytes: int = 64 * 1024 * 1024
    network: bool = False


def _resource_limits(policy: RuntimePolicy):
    """Return a POSIX pre-exec hook. Limits are defense-in-depth, not the sandbox."""
    def apply() -> None:
        import resource
        os.setsid()
        resource.setrlimit(resource.RLIMIT_CPU, (policy.cpu_seconds, policy.cpu_seconds))
        resource.setrlimit(resource.RLIMIT_AS, (policy.memory_bytes, policy.memory_bytes))
        resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024, 16 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    return apply


def build_sandbox_command(
    package_dir: str | Path,
    module: str,
    policy: RuntimePolicy | None = None,
    *,
    bwrap_path: str | None = None,
) -> list[str]:
    """Build a network-isolated, read-only bubblewrap command for one Python module."""
    policy = policy or RuntimePolicy()
    package = Path(package_dir).resolve(strict=True)
    if not package.is_dir():
        raise ValueError("Capability install path must be a directory")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,159}", module):
        raise ValueError("Invalid Python module entry point")
    if policy.network:
        raise ValueError("Network access is not supported by the initial runtime policy")
    if policy.max_message_bytes < 1024 or policy.max_message_bytes > 8 * 1024 * 1024:
        raise ValueError("MCP message limit must be between 1 KiB and 8 MiB")
    if policy.timeout_seconds <= 0 or policy.startup_timeout_seconds <= 0:
        raise ValueError("Runtime timeouts must be positive")
    if policy.memory_bytes < 64 * 1024 * 1024 or policy.cpu_seconds < 1:
        raise ValueError("Runtime resource limits are below safe minimums")
    if sys.platform != "linux":
        raise IsolationUnavailable("Capability runtime is disabled: Linux bubblewrap isolation is required")
    bwrap = bwrap_path or shutil.which("bwrap")
    if not bwrap:
        raise IsolationUnavailable("Capability runtime is disabled: bubblewrap is not installed")
    executable = str(Path(sys.executable).resolve(strict=True))
    # The package itself is mounted read-only. The only writable filesystem is an ephemeral /tmp.
    args = [
        bwrap, "--die-with-parent", "--new-session", "--unshare-all",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--dir", "/opt", "--dir", "/opt/jarvis",
        "--ro-bind", str(package), "/opt/jarvis/package",
    ]
    for system_path in ("/usr", "/bin", "/lib", "/lib64", "/etc"):
        if Path(system_path).exists():
            args.extend(["--ro-bind", system_path, system_path])
    args.extend([
        "--setenv", "HOME", "/tmp",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "PYTHONNOUSERSITE", "1",
        "--chdir", "/tmp",
        "--", executable, "-I", "-c",
        "import runpy,sys;sys.path.insert(0,'/opt/jarvis/package');runpy.run_module(" + repr(module) + ",run_name='__main__')",
    ])
    return args


def _schema_type_ok(value: Any, expected: str) -> bool:
    checks = {
        "object": lambda x: isinstance(x, dict),
        "array": lambda x: isinstance(x, list),
        "string": lambda x: isinstance(x, str),
        "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
        "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
        "boolean": lambda x: isinstance(x, bool),
        "null": lambda x: x is None,
    }
    return expected in checks and checks[expected](value)


def validate_tool_schema(schema: Any, *, depth: int = 0) -> dict:
    """Accept a deliberately small JSON Schema subset; reject refs and unknown keywords."""
    if depth > 12 or not isinstance(schema, dict):
        raise MCPProtocolError("Tool input schema must be a bounded JSON object")
    allowed = {"type", "properties", "required", "additionalProperties", "items", "description", "enum"}
    if set(schema) - allowed:
        raise MCPProtocolError("Tool schema contains unsupported keywords")
    kind = schema.get("type")
    if kind not in {"object", "array", "string", "integer", "number", "boolean"}:
        raise MCPProtocolError("Tool schema has an unsupported type")
    if "description" in schema and not isinstance(schema["description"], str):
        raise MCPProtocolError("Tool schema description must be text")
    if "enum" in schema and (not isinstance(schema["enum"], list) or len(schema["enum"]) > 100):
        raise MCPProtocolError("Tool schema enum is invalid")
    if kind == "object":
        props = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(props, dict) or len(props) > 100 or not isinstance(required, list):
            raise MCPProtocolError("Tool object schema is malformed")
        if any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", k) for k in props):
            raise MCPProtocolError("Tool schema property name is invalid")
        if any(k not in props for k in required):
            raise MCPProtocolError("Tool schema requires an unknown property")
        for child in props.values():
            validate_tool_schema(child, depth=depth + 1)
        if schema.get("additionalProperties", False) is not False:
            raise MCPProtocolError("Tool schemas must set additionalProperties=false")
    if kind == "array":
        if "items" not in schema:
            raise MCPProtocolError("Tool array schema must define items")
        validate_tool_schema(schema["items"], depth=depth + 1)
    return schema


def _validate_value(value: Any, schema: dict, *, depth: int = 0) -> bool:
    if depth > 12 or not _schema_type_ok(value, schema["type"]):
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if schema["type"] == "object":
        props = schema.get("properties", {})
        if set(value) - set(props) or any(key not in value for key in schema.get("required", [])):
            return False
        return all(_validate_value(item, props[key], depth=depth + 1) for key, item in value.items())
    if schema["type"] == "array":
        return len(value) <= 1000 and all(_validate_value(item, schema["items"], depth=depth + 1) for item in value)
    return True


class IsolatedMCPProcess:
    """One isolated MCP stdio process. Never started implicitly at JARVIS startup."""

    def __init__(self, package_dir: str | Path, module: str, policy: RuntimePolicy | None = None):
        self.package_dir = Path(package_dir)
        self.module = module
        self.policy = policy or RuntimePolicy()
        self.process: asyncio.subprocess.Process | None = None
        self._windows_runtime = None
        self._next_id = 1
        self.tools: dict[str, dict] = {}

    async def _read_message(self, timeout: float) -> dict:
        if not self.process or not self.process.stdout:
            raise MCPProtocolError("MCP process is not running")
        try:
            line = await asyncio.wait_for(self.process.stdout.readline(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise MCPProtocolError("MCP response timed out") from exc
        except ValueError as exc:
            raise MCPProtocolError("MCP message exceeds the configured size limit") from exc
        if not line:
            code = await self.process.wait()
            raise MCPProtocolError(f"MCP process exited before replying (exit code {code})")
        if len(line) > self.policy.max_message_bytes:
            raise MCPProtocolError("MCP message exceeds the configured size limit")
        try:
            message = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MCPProtocolError("MCP process emitted invalid JSON on stdout") from exc
        if not isinstance(message, dict):
            raise MCPProtocolError("MCP message must be a JSON object")
        return message

    async def _request(self, method: str, params: dict, timeout: float | None = None) -> dict:
        if not self.process or not self.process.stdin:
            raise MCPProtocolError("MCP process is not running")
        request_id = self._next_id
        self._next_id += 1
        payload = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
                             separators=(",", ":")).encode() + b"\n"
        if len(payload) > self.policy.max_message_bytes:
            raise MCPProtocolError("MCP request exceeds the configured size limit")
        self.process.stdin.write(payload)
        await self.process.stdin.drain()
        deadline = time.monotonic() + (timeout or self.policy.timeout_seconds)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPProtocolError("MCP response timed out")
            message = await self._read_message(remaining)
            if message.get("id") != request_id:
                # Notifications and unrelated messages are ignored; responses must match the request.
                continue
            if message.get("jsonrpc") != "2.0":
                raise MCPProtocolError("Invalid JSON-RPC version")
            if "error" in message:
                raise MCPProtocolError("MCP request failed: " + str(message["error"])[:500])
            result = message.get("result")
            if not isinstance(result, dict):
                raise MCPProtocolError("MCP response result must be an object")
            return result

    async def start(self) -> list[dict]:
        if self.process and self.process.returncode is None:
            raise MCPProtocolError("MCP process is already running")
        if self._windows_runtime and self._windows_runtime.is_running:
            raise MCPProtocolError("MCP process is already running")
        if self._windows_runtime is not None:
            runtime, self._windows_runtime = self._windows_runtime, None
            await runtime.stop()
        if sys.platform == "win32":
            from .capability_runtime_windows import WindowsAppContainerProcess
            self._windows_runtime = WindowsAppContainerProcess(self.package_dir, self.module, self.policy)
            try:
                self.tools = {item["name"]: item for item in await self._windows_runtime.start()}
                return list(self.tools.values())
            except Exception:
                await self._windows_runtime.stop()
                self._windows_runtime = None
                self.tools = {}
                raise
        command = build_sandbox_command(self.package_dir, self.module, self.policy)
        try:
            self.process = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, cwd="/tmp",
                env={"PATH": "/usr/bin:/bin", "PYTHONNOUSERSITE": "1"},
                preexec_fn=_resource_limits(self.policy), start_new_session=False,
                limit=self.policy.max_message_bytes + 1,
            )
            await self._request("initialize", {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "JARVIS", "version": "1"},
            }, timeout=self.policy.startup_timeout_seconds)
            assert self.process.stdin
            self.process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            await self.process.stdin.drain()
            result = await self._request("tools/list", {}, timeout=self.policy.startup_timeout_seconds)
            tools = result.get("tools")
            if not isinstance(tools, list) or len(tools) > 128:
                raise MCPProtocolError("MCP tools/list returned an invalid tool collection")
            accepted: dict[str, dict] = {}
            for item in tools:
                if not isinstance(item, dict):
                    raise MCPProtocolError("MCP tool definition must be an object")
                name = item.get("name")
                description = item.get("description", "")
                if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name):
                    raise MCPProtocolError("MCP tool name is invalid")
                if name in accepted or not isinstance(description, str) or len(description) > 2000:
                    raise MCPProtocolError("MCP tool metadata is invalid")
                schema = validate_tool_schema(item.get("inputSchema"))
                accepted[name] = {"name": name, "description": description, "inputSchema": schema}
            self.tools = accepted
            return list(accepted.values())
        except Exception:
            await self.stop()
            raise

    async def call_tool(self, name: str, arguments: dict) -> dict:
        if self._windows_runtime is not None:
            return await self._windows_runtime.call_tool(name, arguments)
        if name not in self.tools:
            raise MCPProtocolError("Tool is not in the validated tools/list inventory")
        schema = self.tools[name]["inputSchema"]
        if not _schema_type_ok(arguments, "object"):
            raise MCPProtocolError("Tool arguments must be an object")
        if not _validate_value(arguments, schema):
            raise MCPProtocolError("Tool arguments do not match the validated input schema")
        result = await self._request("tools/call", {"name": name, "arguments": arguments})
        # MCP tool output is untrusted data. Keep a bounded structured response.
        encoded = json.dumps(result, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > self.policy.max_message_bytes:
            raise MCPProtocolError("MCP tool output exceeds the configured size limit")
        return {"untrusted": True, "result": result}

    async def stop(self) -> None:
        if self._windows_runtime is not None:
            runtime, self._windows_runtime = self._windows_runtime, None
            await runtime.stop()
            self.tools = {}
            return
        process, self.process = self.process, None
        self.tools = {}
        if not process or process.returncode is not None:
            return
        try:
            if process.stdin:
                process.stdin.close()
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.wait(), timeout=2)
        except asyncio.TimeoutError:
            pass
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if process.returncode is None:
                await process.wait()
