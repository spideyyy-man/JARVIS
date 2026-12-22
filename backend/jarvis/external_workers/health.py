"""Read-only health probes for installed external worker CLIs.

This module does not dispatch work, inspect credentials, or modify runtime state.
Only fixed executable names and fixed version arguments are ever invoked.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Iterable

import psutil


MIN_AVAILABLE_MEMORY_GIB = 3.5
VERSION_TIMEOUT_SECONDS = 5.0
_VERSION_RE = re.compile(r"(?<!\d)(\d+\.\d+(?:\.\d+){0,2})(?!\d)")
_HEAVY_PROCESS_NAMES = frozenset({
    "ollama.exe",
    "llama-server.exe",
    "llama-server",
    "lmstudio.exe",
    "lm studio.exe",
    "blender.exe",
})


@dataclass(frozen=True)
class RuntimeSpec:
    id: str
    command: str
    version_args: tuple[str, ...]
    supported_major: int | None = None


DEFAULT_RUNTIMES = (
    RuntimeSpec("claude_code", "claude", ("--version",), supported_major=2),
    RuntimeSpec("gemini_cli", "gemini", ("--version",), supported_major=0),
    RuntimeSpec("antigravity_cli", "agy", ("--version",), supported_major=1),
)


def _minimal_environment() -> dict[str, str]:
    """Pass only variables required to locate and start a Windows executable."""
    allowed = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")
    return {key: os.environ[key] for key in allowed if os.environ.get(key)}


def _resource_snapshot() -> dict:
    memory = psutil.virtual_memory()
    heavy: set[str] = set()
    for process in psutil.process_iter(["name"]):
        try:
            name = str(process.info.get("name") or "").lower()
        except (psutil.Error, OSError):
            continue
        if name in _HEAVY_PROCESS_NAMES:
            heavy.add(name)

    available_gib = round(memory.available / (1024 ** 3), 2)
    reasons: list[str] = []
    if available_gib < MIN_AVAILABLE_MEMORY_GIB:
        reasons.append(f"available memory below {MIN_AVAILABLE_MEMORY_GIB:.1f} GiB")
    if heavy:
        reasons.append("heavy local workload active")

    try:
        cpu_percent = float(psutil.cpu_percent(interval=None))
    except (psutil.Error, OSError):
        cpu_percent = 0.0

    return {
        "ready": not reasons,
        "available_memory_gib": available_gib,
        "minimum_memory_gib": MIN_AVAILABLE_MEMORY_GIB,
        "cpu_percent": round(cpu_percent, 1),
        "heavy_processes": sorted(heavy),
        "reason": "; ".join(reasons) if reasons else None,
    }


def _version_probe(spec: RuntimeSpec) -> tuple[str | None, str | None]:
    executable = shutil.which(spec.command)
    if not executable:
        return None, "not_installed"

    try:
        completed = subprocess.run(
            [executable, *spec.version_args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=VERSION_TIMEOUT_SECONDS,
            check=False,
            shell=False,
            cwd=tempfile.gettempdir(),
            env=_minimal_environment(),
        )
    except subprocess.TimeoutExpired:
        return None, "probe_timeout"
    except OSError:
        return None, "probe_failed"

    if completed.returncode != 0:
        return None, "probe_failed"

    match = _VERSION_RE.search(completed.stdout or "")
    if not match:
        return None, "unsupported_version"
    return match.group(1), None


def collect_worker_health(runtimes: Iterable[RuntimeSpec] = DEFAULT_RUNTIMES) -> dict:
    """Return bounded runtime/version/resource metadata; never starts a worker."""
    resource = _resource_snapshot()
    results = []

    for spec in runtimes:
        version, probe_error = _version_probe(spec)
        if not probe_error and spec.supported_major is not None and int(version.split(".", 1)[0]) != spec.supported_major:
            probe_error = "unsupported_version"
        if probe_error:
            status = probe_error
            reason = {
                "not_installed": "Executable not found on PATH",
                "probe_timeout": "Version probe exceeded its time limit",
                "probe_failed": "Version probe failed",
                "unsupported_version": "Version output could not be verified",
            }[probe_error]
        elif not resource["ready"]:
            status = "blocked"
            reason = resource["reason"]
        else:
            status = "ready"
            reason = None

        results.append({
            "id": spec.id,
            "command": spec.command,
            "installed": probe_error != "not_installed",
            "version": version,
            "status": status,
            "ready": status == "ready",
            "reason": reason,
            # Stage 1 deliberately does not read auth files or inspect credential values.
            "auth_status": "not_checked",
        })

    return {
        "stage": "health_only",
        "dispatch_enabled": False,
        "resource": resource,
        "runtimes": results,
    }


def worker_health_snapshot() -> dict:
    """Default health snapshot used by JARVIS's authenticated read-only endpoint."""
    return collect_worker_health()
