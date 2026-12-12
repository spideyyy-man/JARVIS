from __future__ import annotations

import json

from jarvis.capabilities import _safe


def test_discovery_reads_mcp_config_as_data_and_redacts_secrets(jarvis, home, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    config = home / ".claude.json"
    config.write_text(json.dumps({"mcpServers": {
        "safe-server": {"command": "npx", "args": ["-y", "safe-mcp"], "env": {"API_TOKEN": "super-secret", "MODE": "local"}}
    }}), encoding="utf-8")

    items = jarvis.capabilities_manager.discover()
    server = next(x for x in items if x["name"] == "safe-server")
    assert server["kind"] == "mcp_server"
    assert server["status"] == "configured"
    assert server["env"]["API_TOKEN"] == "[REDACTED]"
    assert server["env"]["MODE"] == "local"


def test_capability_install_plan_requires_exact_version_https_and_explicit_decision(jarvis):
    manager = jarvis.capabilities_manager
    for version in ("latest", "^1.2.3", "*", ">=1.0"):
        try:
            manager.request_install(name="test", package="safe-mcp", version=version,
                                    source="https://registry.example/safe-mcp", reason="needed",
                                    permissions=["filesystem:read"], dependencies=[], risk="low")
        except ValueError:
            pass
        else:
            raise AssertionError(f"floating version accepted: {version}")

    try:
        manager.request_install(name="test", package="safe-mcp", version="1.2.3",
                                source="http://registry.example/safe-mcp", reason="needed",
                                permissions=[], dependencies=[], risk="low")
    except ValueError:
        pass
    else:
        raise AssertionError("non-HTTPS source accepted")

    request = manager.request_install(name="safe", package="safe-mcp", version="1.2.3",
                                      source="https://registry.example/safe-mcp", reason="needed",
                                      permissions=["filesystem:read"], dependencies=["python>=3.11"], risk="medium")
    assert request["status"] == "pending"
    assert manager.requests()[0]["permissions"] == ["filesystem:read"]
    approved = manager.decide(request["id"], True, "Reviewed")
    assert approved["status"] == "approved_for_install"
    assert approved["decision_note"] == "Reviewed"
    try:
        manager.decide(request["id"], True)
    except ValueError:
        pass
    else:
        raise AssertionError("double decision accepted")


def test_secret_redaction_helper_preserves_environment_references():
    assert _safe({"API_KEY": "literal-secret", "MODE": "${SAFE_MODE}"}) == {
        "API_KEY": "[REDACTED]", "MODE": "${SAFE_MODE}"
    }
