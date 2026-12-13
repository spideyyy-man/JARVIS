from __future__ import annotations

import sys
from pathlib import Path

import pytest

from jarvis.capability_runtime import (
    IsolationUnavailable,
    MCPProtocolError,
    RuntimePolicy,
    build_sandbox_command,
    validate_tool_schema,
)


@pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap command is Linux-only")
def test_sandbox_command_is_networkless_readonly_and_uses_isolated_python(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    command = build_sandbox_command(package, "demo.server", bwrap_path="/usr/bin/bwrap")
    assert command[0] == "/usr/bin/bwrap"
    assert "--unshare-all" in command
    assert "--ro-bind" in command
    assert "--tmpfs" in command
    assert "--setenv" in command
    assert "-I" in command
    assert command[-1].endswith("runpy.run_module('demo.server',run_name='__main__')")


def test_runtime_refuses_network_and_invalid_module(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    with pytest.raises(ValueError, match="Network access"):
        build_sandbox_command(package, "demo", RuntimePolicy(network=True), bwrap_path="/usr/bin/bwrap")
    with pytest.raises(ValueError, match="module"):
        build_sandbox_command(package, "../evil", bwrap_path="/usr/bin/bwrap")


def test_runtime_fails_closed_on_unsupported_platform(tmp_path, monkeypatch):
    package = tmp_path / "package"
    package.mkdir()
    monkeypatch.setattr("jarvis.capability_runtime.sys.platform", "win32")
    with pytest.raises(IsolationUnavailable, match="Linux bubblewrap"):
        build_sandbox_command(package, "demo", bwrap_path="/usr/bin/bwrap")


def test_runtime_fails_closed_without_bubblewrap(tmp_path, monkeypatch):
    package = tmp_path / "package"
    package.mkdir()
    monkeypatch.setattr("jarvis.capability_runtime.sys.platform", "linux")
    monkeypatch.setattr("jarvis.capability_runtime.shutil.which", lambda _: None)
    with pytest.raises(IsolationUnavailable, match="bubblewrap"):
        build_sandbox_command(package, "demo")


@pytest.mark.parametrize("schema", [
    {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"],
     "additionalProperties": False},
])
def test_tool_schema_accepts_bounded_subset(schema):
    assert validate_tool_schema(schema) == schema


@pytest.mark.parametrize("schema", [
    {"type": "object", "properties": {}, "additionalProperties": True},
    {"type": "object", "$ref": "https://evil/schema"},
    {"type": "object", "properties": {"x": {"type": "string", "pattern": ".*"}}},
    {"type": "object", "properties": {}, "required": ["missing"], "additionalProperties": False},
])
def test_tool_schema_rejects_unsupported_or_unsafe_shapes(schema):
    with pytest.raises(MCPProtocolError):
        validate_tool_schema(schema)


def test_tool_argument_validation_is_recursive():
    from jarvis.capability_runtime import _validate_value

    schema = {"type": "object", "properties": {
        "filters": {"type": "object", "properties": {
            "enabled": {"type": "boolean"},
        }, "required": ["enabled"], "additionalProperties": False},
        "tags": {"type": "array", "items": {"type": "string"}},
    }, "required": ["filters", "tags"], "additionalProperties": False}
    assert _validate_value({"filters": {"enabled": True}, "tags": ["a"]}, schema)
    assert not _validate_value({"filters": {}, "tags": ["a"]}, schema)
    assert not _validate_value({"filters": {"enabled": True}, "tags": [42]}, schema)
    assert not _validate_value({"filters": {"enabled": True, "extra": 1}, "tags": []}, schema)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows CI gate")
def test_native_windows_runtime_fails_closed(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    with pytest.raises(IsolationUnavailable, match="Linux bubblewrap"):
        build_sandbox_command(package, "demo")


def test_runtime_rejects_unsafe_resource_policy(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    with pytest.raises(ValueError, match="message limit"):
        build_sandbox_command(package, "demo", RuntimePolicy(max_message_bytes=128), bwrap_path="/usr/bin/bwrap")
    with pytest.raises(ValueError, match="timeouts"):
        build_sandbox_command(package, "demo", RuntimePolicy(timeout_seconds=0), bwrap_path="/usr/bin/bwrap")
