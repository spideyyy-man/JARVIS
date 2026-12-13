"""Windows AppContainer + Job Object launcher for untrusted MCP servers.

This module deliberately uses Win32 APIs directly. Any setup failure aborts launch.
No network capabilities are granted. Only the capability package and a private
per-run temporary directory receive explicit AppContainer ACL entries.
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import re
import subprocess
import sys
import time
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any


class WindowsIsolationError(RuntimeError):
    """Windows could not establish the complete isolation boundary."""


# Win32 constants.
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NO_WINDOW = 0x08000000
STARTF_USESTDHANDLES = 0x00000100
HANDLE_FLAG_INHERIT = 0x00000001
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x00000080
WAIT_TIMEOUT = 258
ERROR_BROKEN_PIPE = 109
ERROR_NO_DATA = 232
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION = 15
JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_CPU_RATE_CONTROL_ENABLE = 0x00000001
JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP = 0x00000004
TOKEN_QUERY = 0x0008
TOKEN_IS_APPCONTAINER = 29
TOKEN_QUERY = 0x0008
TOKEN_IS_APPCONTAINER = 29


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL)]


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [("AppContainerSid", wintypes.LPVOID), ("Capabilities", wintypes.LPVOID),
                ("CapabilityCount", wintypes.DWORD), ("Reserved", wintypes.DWORD)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_ubyte)), ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", wintypes.LPVOID)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in
                ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                 "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JOBOBJECT_CPU_RATE_CONTROL_INFORMATION(ctypes.Structure):
    _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]


class WindowsAppContainerProcess:
    """A single MCP server launched with no AppContainer capabilities and job limits."""

    def __init__(self, package_dir: str | Path, module: str, policy: Any):
        self.package_dir = Path(package_dir)
        self.module = module
        self.policy = policy
        self.process_handle = None
        self.thread_handle = None
        self.job_handle = None
        self.stdin_write = None
        self.stdout_read = None
        self._buffer = bytearray()
        self._next_id = 1
        self.tools: dict[str, dict] = {}
        self._profile_name = None
        self._sid_string = None
        self._acl_paths: list[Path] = []
        self._temp_dir: Path | None = None
        self._profile_folder: Path | None = None
        self._profile_created = False
        self._profile_sid = None
        self._temp_monitor_task = None
        self._temp_quota_exceeded = False
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._userenv = ctypes.WinDLL("userenv", use_last_error=True)
        self._advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        self._bind_apis()

    def _bind_apis(self):
        k = self._kernel
        k.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD]
        k.CreatePipe.restype = wintypes.BOOL
        k.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
        k.SetHandleInformation.restype = wintypes.BOOL
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.CreateFileW.restype = wintypes.HANDLE
        k.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        k.ReadFile.restype = wintypes.BOOL
        k.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        k.WriteFile.restype = wintypes.BOOL
        k.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.LPVOID, wintypes.LPVOID, wintypes.BOOL, wintypes.DWORD, wintypes.LPVOID, wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOEXW), ctypes.POINTER(PROCESS_INFORMATION)]
        k.CreateProcessW.restype = wintypes.BOOL
        k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k.SetInformationJobObject.restype = wintypes.BOOL
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.AssignProcessToJobObject.restype = wintypes.BOOL
        k.ResumeThread.argtypes = [wintypes.HANDLE]
        k.ResumeThread.restype = wintypes.DWORD
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.TerminateJobObject.restype = wintypes.BOOL
        k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.TerminateProcess.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        k.LocalFree.argtypes = [ctypes.c_void_p]
        k.LocalFree.restype = ctypes.c_void_p
        k.InitializeProcThreadAttributeList.argtypes = [wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
        k.InitializeProcThreadAttributeList.restype = wintypes.BOOL
        k.UpdateProcThreadAttribute.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.c_size_t, wintypes.LPVOID, ctypes.c_size_t, wintypes.LPVOID, ctypes.POINTER(ctypes.c_size_t)]
        k.UpdateProcThreadAttribute.restype = wintypes.BOOL
        k.DeleteProcThreadAttributeList.argtypes = [wintypes.LPVOID]
        self._userenv.CreateAppContainerProfile.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID)]
        self._userenv.CreateAppContainerProfile.restype = ctypes.c_long
        self._userenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
        self._userenv.DeleteAppContainerProfile.restype = ctypes.c_long
        self._userenv.GetAppContainerFolderPath.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPWSTR)]
        self._userenv.GetAppContainerFolderPath.restype = ctypes.c_long
        self._ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        self._ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        self._ole32.CoTaskMemFree.restype = None
        self._advapi.FreeSid.argtypes = [wintypes.LPVOID]
        self._advapi.FreeSid.restype = wintypes.LPVOID
        self._advapi.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
        self._advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
        self._advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        self._advapi.OpenProcessToken.restype = wintypes.BOOL
        self._advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        self._advapi.GetTokenInformation.restype = wintypes.BOOL

    @staticmethod
    def _raise_last_error(label: str):
        code = ctypes.get_last_error()
        raise WindowsIsolationError(f"{label} failed (Win32 error {code})")

    def _grant(self, path: Path, permission: str, recursive: bool = True):
        icacls = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "icacls.exe"
        ace = f"*{self._sid_string}:{'(OI)(CI)' if recursive else ''}({permission})"
        completed = subprocess.run([str(icacls), str(path), "/grant", ace, "/T", "/C", "/Q"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, shell=False, timeout=90, check=False)
        if completed.returncode != 0:
            raise WindowsIsolationError(f"Could not grant AppContainer access to {path}")
        self._acl_paths.append(path)

    def _remove_acl(self, path: Path):
        icacls = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "icacls.exe"
        subprocess.run([str(icacls), str(path), "/remove", f"*{self._sid_string}", "/T", "/C", "/Q"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, shell=False, timeout=90, check=False)

    def _create_profile(self):
        self._profile_name = "JARVIS.Capability." + uuid.uuid4().hex
        sid = wintypes.LPVOID()
        hr = self._userenv.CreateAppContainerProfile(
            self._profile_name, "JARVIS isolated capability", "JARVIS untrusted MCP capability",
            None, 0, ctypes.byref(sid))
        if hr < 0 or not sid:
            raise WindowsIsolationError(f"CreateAppContainerProfile failed (HRESULT 0x{hr & 0xffffffff:08x})")
        self._profile_created = True
        self._profile_sid = sid
        sid_text = wintypes.LPWSTR()
        if not self._advapi.ConvertSidToStringSidW(sid, ctypes.byref(sid_text)):
            self._raise_last_error("ConvertSidToStringSidW")
        try:
            self._sid_string = sid_text.value
        finally:
            self._kernel.LocalFree(ctypes.cast(sid_text, ctypes.c_void_p))

        folder = wintypes.LPWSTR()
        hr = self._userenv.GetAppContainerFolderPath(self._sid_string, ctypes.byref(folder))
        if hr < 0 or not folder:
            raise WindowsIsolationError(f"GetAppContainerFolderPath failed (HRESULT 0x{hr & 0xffffffff:08x})")
        try:
            profile_folder = Path(folder.value)
        finally:
            self._ole32.CoTaskMemFree(ctypes.cast(folder, ctypes.c_void_p))
        self._profile_folder = profile_folder
        self._temp_dir = profile_folder / "Temp"
        self._temp_dir.mkdir(parents=True, exist_ok=True)

        self._grant(self.package_dir, "RX")
        runtime_root = Path(sys.base_prefix).resolve(strict=True)
        self._grant(runtime_root, "RX")
        self._grant(Path(sys.executable).resolve(strict=True), "RX", recursive=False)
        self._grant(self._temp_dir, "M")

    def _create_job(self):
        job = self._kernel.CreateJobObjectW(None, None)
        if not job:
            self._raise_last_error("CreateJobObjectW")
        self.job_handle = job
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            JOB_OBJECT_LIMIT_JOB_TIME | JOB_OBJECT_LIMIT_ACTIVE_PROCESS |
            JOB_OBJECT_LIMIT_JOB_MEMORY | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        info.BasicLimitInformation.PerJobUserTimeLimit = int(self.policy.cpu_seconds * 10_000_000)
        info.BasicLimitInformation.ActiveProcessLimit = int(self.policy.max_processes)
        info.JobMemoryLimit = int(self.policy.memory_bytes)
        if not self._kernel.SetInformationJobObject(
            job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        ):
            self._raise_last_error("SetInformationJobObject(extended limits)")
        cpu = JOBOBJECT_CPU_RATE_CONTROL_INFORMATION()
        cpu.ControlFlags = JOB_OBJECT_CPU_RATE_CONTROL_ENABLE | JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP
        cpu.CpuRate = 2000
        if not self._kernel.SetInformationJobObject(
            job, JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION, ctypes.byref(cpu), ctypes.sizeof(cpu)
        ):
            self._raise_last_error("SetInformationJobObject(CPU rate)")

    def _create_pipe(self):
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
        stdin_read, stdin_write = wintypes.HANDLE(), wintypes.HANDLE()
        stdout_read, stdout_write = wintypes.HANDLE(), wintypes.HANDLE()
        if not self._kernel.CreatePipe(ctypes.byref(stdin_read), ctypes.byref(stdin_write), ctypes.byref(sa), 0):
            self._raise_last_error("CreatePipe(stdin)")
        if not self._kernel.CreatePipe(ctypes.byref(stdout_read), ctypes.byref(stdout_write), ctypes.byref(sa), 0):
            self._kernel.CloseHandle(stdin_read); self._kernel.CloseHandle(stdin_write)
            self._raise_last_error("CreatePipe(stdout)")
        if not self._kernel.SetHandleInformation(stdin_write, HANDLE_FLAG_INHERIT, 0):
            for handle in (stdin_read, stdin_write, stdout_read, stdout_write):
                self._kernel.CloseHandle(handle)
            self._raise_last_error("SetHandleInformation(stdin)")
        if not self._kernel.SetHandleInformation(stdout_read, HANDLE_FLAG_INHERIT, 0):
            for handle in (stdin_read, stdin_write, stdout_read, stdout_write):
                self._kernel.CloseHandle(handle)
            self._raise_last_error("SetHandleInformation(stdout)")
        nul = self._kernel.CreateFileW("NUL", GENERIC_WRITE, 0x3, ctypes.byref(sa),
                                       OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
        if nul == wintypes.HANDLE(-1).value:
            for handle in (stdin_read, stdin_write, stdout_read, stdout_write):
                self._kernel.CloseHandle(handle)
            self._raise_last_error("CreateFileW(NUL)")
        self.stdin_write, self.stdout_read = stdin_write, stdout_read
        return stdin_read, stdout_write, nul

    def _launch(self):
        if not self._profile_sid:
            raise WindowsIsolationError("AppContainer profile SID is unavailable")
        stdin_child, stdout_child, stderr_child = self._create_pipe()
        attribute_size = ctypes.c_size_t(0)
        self._kernel.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(attribute_size))
        if not attribute_size.value:
            for handle in (stdin_child, stdout_child, stderr_child):
                self._kernel.CloseHandle(handle)
            self._raise_last_error("InitializeProcThreadAttributeList(size)")
        attribute_buffer = ctypes.create_string_buffer(attribute_size.value)
        attr = ctypes.cast(attribute_buffer, wintypes.LPVOID)
        if not self._kernel.InitializeProcThreadAttributeList(attr, 2, 0, ctypes.byref(attribute_size)):
            for handle in (stdin_child, stdout_child, stderr_child):
                self._kernel.CloseHandle(handle)
            self._raise_last_error("InitializeProcThreadAttributeList")
        sid = self._profile_sid
        security = SECURITY_CAPABILITIES(sid, None, 0, 0)
        handles = (wintypes.HANDLE * 3)(stdin_child, stdout_child, stderr_child)
        try:
            if not self._kernel.UpdateProcThreadAttribute(
                attr, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(security), ctypes.sizeof(security), None, None
            ):
                self._raise_last_error("UpdateProcThreadAttribute(AppContainer)")
            if not self._kernel.UpdateProcThreadAttribute(
                attr, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                ctypes.byref(handles), ctypes.sizeof(handles), None, None
            ):
                self._raise_last_error("UpdateProcThreadAttribute(handle list)")

            startup = STARTUPINFOEXW()
            startup.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = stdin_child
            startup.StartupInfo.hStdOutput = stdout_child
            startup.StartupInfo.hStdError = stderr_child
            startup.lpAttributeList = attr

            code = (
                "import runpy,sys;"
                "sys.path.insert(0," + repr(str(self.package_dir)) + ");"
                "runpy.run_module(" + repr(self.module) + ",run_name='__main__')"
            )
            command = subprocess.list2cmdline([sys.executable, "-I", "-S", "-c", code])
            command_buffer = ctypes.create_unicode_buffer(command)
            env = {
                "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
                "WINDIR": os.environ.get("WINDIR", r"C:\Windows"),
                "PATH": str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"),
                # Pass the host LocalAppData root. Windows rewrites it to this
                # AppContainer's profile path and derives TEMP/TMP from that.
                "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")),
                "PYTHONNOUSERSITE": "1", "PYTHONUTF8": "1",
            }
            env_block = ctypes.create_unicode_buffer(
                "\0".join(f"{k}={v}" for k, v in sorted(env.items(), key=lambda x: x[0].upper())) + "\0\0"
            )
            pi = PROCESS_INFORMATION()
            ok = self._kernel.CreateProcessW(
                sys.executable, command_buffer, None, None, True,
                EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW,
                env_block, str(self._temp_dir), ctypes.byref(startup), ctypes.byref(pi)
            )
            if not ok:
                self._raise_last_error("CreateProcessW(AppContainer)")
            self.process_handle, self.thread_handle = pi.hProcess, pi.hThread
            if not self._kernel.AssignProcessToJobObject(self.job_handle, self.process_handle):
                self._raise_last_error("AssignProcessToJobObject")
            if self._kernel.ResumeThread(self.thread_handle) == 0xFFFFFFFF:
                self._raise_last_error("ResumeThread")
        finally:
            self._kernel.DeleteProcThreadAttributeList(attr)
            self._advapi.FreeSid(sid)
            self._profile_sid = None
            self._kernel.CloseHandle(stdin_child)
            self._kernel.CloseHandle(stdout_child)
            self._kernel.CloseHandle(stderr_child)

    @property
    def is_running(self) -> bool:
        return bool(self.process_handle and self._kernel.WaitForSingleObject(self.process_handle, 0) == WAIT_TIMEOUT)

    def _read_line_sync(self) -> bytes:
        while b"\n" not in self._buffer:
            chunk = ctypes.create_string_buffer(4096)
            count = wintypes.DWORD()
            ok = self._kernel.ReadFile(self.stdout_read, chunk, len(chunk), ctypes.byref(count), None)
            if not ok:
                err = ctypes.get_last_error()
                if err in (ERROR_BROKEN_PIPE, ERROR_NO_DATA):
                    raise EOFError("MCP process closed stdout")
                self._raise_last_error("ReadFile(MCP stdout)")
            if count.value == 0:
                raise EOFError("MCP process closed stdout")
            self._buffer.extend(chunk.raw[:count.value])
            if len(self._buffer) > self.policy.max_message_bytes and b"\n" not in self._buffer:
                raise ValueError("MCP message exceeds configured size")
        line, _, rest = self._buffer.partition(b"\n")
        self._buffer = bytearray(rest)
        if len(line) + 1 > self.policy.max_message_bytes:
            raise ValueError("MCP message exceeds configured size")
        return bytes(line)

    def _write_sync(self, payload: bytes):
        offset = 0
        while offset < len(payload):
            written = wintypes.DWORD()
            chunk = payload[offset:]
            buffer = ctypes.create_string_buffer(chunk)
            if not self._kernel.WriteFile(self.stdin_write, ctypes.byref(buffer), len(chunk), ctypes.byref(written), None):
                self._raise_last_error("WriteFile(MCP stdin)")
            if written.value <= 0:
                raise WindowsIsolationError("MCP stdin pipe accepted zero bytes")
            offset += written.value

    async def _read_message(self, timeout: float) -> dict:
        from .capability_runtime import MCPProtocolError
        try:
            line = await asyncio.wait_for(asyncio.to_thread(self._read_line_sync), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise MCPProtocolError("MCP response timed out") from exc
        except (EOFError, ValueError) as exc:
            raise MCPProtocolError(str(exc)) from exc
        try:
            message = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MCPProtocolError("MCP process emitted invalid JSON") from exc
        if not isinstance(message, dict):
            raise MCPProtocolError("MCP message must be an object")
        return message

    async def _request(self, method: str, params: dict, timeout: float | None = None) -> dict:
        from .capability_runtime import MCPProtocolError
        request_id = self._next_id
        self._next_id += 1
        payload = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
                             separators=(",", ":")).encode() + b"\n"
        if len(payload) > self.policy.max_message_bytes:
            raise MCPProtocolError("MCP request exceeds configured size")
        deadline = time.monotonic() + (timeout or self.policy.timeout_seconds)
        try:
            await asyncio.wait_for(asyncio.to_thread(self._write_sync, payload),
                                   timeout=max(0.001, deadline - time.monotonic()))
        except asyncio.TimeoutError as exc:
            raise MCPProtocolError("MCP stdin write timed out") from exc
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPProtocolError("MCP response timed out")
            message = await self._read_message(remaining)
            if message.get("id") != request_id:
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
        from .capability_runtime import MCPProtocolError, validate_tool_schema
        if sys.platform != "win32":
            raise WindowsIsolationError("Windows AppContainer launcher is available only on Windows")
        package = self.package_dir
        if package.is_symlink() or not package.resolve(strict=True).is_dir():
            raise WindowsIsolationError("Capability package path must be a real directory")
        self.package_dir = package.resolve(strict=True)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:[.][A-Za-z_][A-Za-z0-9_]*)*", self.module):
            raise WindowsIsolationError("Invalid Python module entry point")
        if self.policy.network:
            raise WindowsIsolationError("Network capabilities are not supported")
        if self.policy.max_message_bytes < 1024 or self.policy.max_message_bytes > 8 * 1024 * 1024:
            raise WindowsIsolationError("Invalid MCP message size policy")
        if (self.policy.max_processes < 1 or self.policy.memory_bytes < 64 * 1024 * 1024
                or self.policy.max_temp_bytes < 1024 * 1024
                or self.policy.cpu_seconds < 1):
            raise WindowsIsolationError("Invalid resource policy")
        try:
            self._create_profile()
            self._create_job()
            self._launch()
            self._temp_monitor_task = asyncio.create_task(self._monitor_temp())
            await self._request("initialize", {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "JARVIS", "version": "1"},
            }, timeout=self.policy.startup_timeout_seconds)
            await asyncio.to_thread(self._write_sync, b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            result = await self._request("tools/list", {}, timeout=self.policy.startup_timeout_seconds)
            raw_tools = result.get("tools")
            if not isinstance(raw_tools, list) or len(raw_tools) > 128:
                raise MCPProtocolError("MCP tools/list returned an invalid collection")
            accepted = {}
            for item in raw_tools:
                if not isinstance(item, dict):
                    raise MCPProtocolError("MCP tool definition must be an object")
                name, description = item.get("name"), item.get("description", "")
                if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name):
                    raise MCPProtocolError("MCP tool name is invalid")
                if name in accepted or not isinstance(description, str) or len(description) > 2000:
                    raise MCPProtocolError("MCP tool metadata is invalid")
                accepted[name] = {"name": name, "description": description,
                                  "inputSchema": validate_tool_schema(item.get("inputSchema"))}
            self.tools = accepted
            return list(accepted.values())
        except Exception:
            await self.stop()
            raise

    def _temp_size(self) -> int:
        if not self._temp_dir or not self._temp_dir.exists():
            return 0
        total = 0
        for root, _, files in os.walk(self._temp_dir):
            for filename in files:
                try:
                    total += (Path(root) / filename).stat().st_size
                except OSError:
                    continue
        return total

    async def _monitor_temp(self):
        limit = int(self.policy.max_temp_bytes)
        while self.is_running:
            size = await asyncio.to_thread(self._temp_size)
            if size > limit:
                self._temp_quota_exceeded = True
                if self.job_handle:
                    self._kernel.TerminateJobObject(self.job_handle, 1223)
                return
            await asyncio.sleep(0.25)

    async def call_tool(self, name: str, arguments: dict) -> dict:
        if self._temp_quota_exceeded:
            raise RuntimeError("Capability exceeded its private temporary-storage limit and was terminated")
        from .capability_runtime import MCPProtocolError, _schema_type_ok, _validate_value
        if name not in self.tools:
            raise MCPProtocolError("Tool is not in the validated tools/list inventory")
        schema = self.tools[name]["inputSchema"]
        if not _schema_type_ok(arguments, "object") or not _validate_value(arguments, schema):
            raise MCPProtocolError("Tool arguments do not match the validated input schema")
        result = await self._request("tools/call", {"name": name, "arguments": arguments})
        if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > self.policy.max_message_bytes:
            raise MCPProtocolError("MCP tool output exceeds configured size")
        return {"untrusted": True, "result": result}

    def _cleanup_security(self):
        for path in reversed(self._acl_paths):
            self._remove_acl(path)
        self._acl_paths.clear()
        if self._temp_dir:
            import shutil
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = None
        if self._profile_sid:
            self._advapi.FreeSid(self._profile_sid)
            self._profile_sid = None
        if self._profile_created and self._profile_name:
            self._userenv.DeleteAppContainerProfile(self._profile_name)
            self._profile_created = False

    async def stop(self):
        self.tools = {}
        if self._temp_monitor_task:
            task, self._temp_monitor_task = self._temp_monitor_task, None
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self.job_handle:
            self._kernel.TerminateJobObject(self.job_handle, 1)
        if self.process_handle:
            self._kernel.TerminateProcess(self.process_handle, 1)
            await asyncio.to_thread(self._kernel.WaitForSingleObject, self.process_handle, 3000)
        for handle_name in ("stdin_write", "stdout_read", "thread_handle", "process_handle", "job_handle"):
            handle = getattr(self, handle_name)
            if handle:
                self._kernel.CloseHandle(handle)
                setattr(self, handle_name, None)
        await asyncio.to_thread(self._cleanup_security)

    def is_appcontainer(self) -> bool:
        if not self.process_handle:
            return False
        token = wintypes.HANDLE()
        if not self._advapi.OpenProcessToken(self.process_handle, TOKEN_QUERY, ctypes.byref(token)):
            self._raise_last_error("OpenProcessToken")
        try:
            value = wintypes.DWORD()
            size = wintypes.DWORD()
            if not self._advapi.GetTokenInformation(token, TOKEN_IS_APPCONTAINER,
                                                    ctypes.byref(value), ctypes.sizeof(value),
                                                    ctypes.byref(size)):
                self._raise_last_error("GetTokenInformation(TokenIsAppContainer)")
            return bool(value.value)
        finally:
            self._kernel.CloseHandle(token)
