from __future__ import annotations

from types import SimpleNamespace

import pytest

from jarvis.external_workers import health


def _runtime():
    return (health.RuntimeSpec("claude_code", "claude", ("--version",), supported_major=2),)


def _fake_process(name: str):
    return SimpleNamespace(info={"name": name})


def _patch_resources(monkeypatch, *, available_gib=4.0, heavy=()):
    monkeypatch.setattr(health.psutil, "virtual_memory", lambda: SimpleNamespace(available=int(available_gib * 1024**3)))
    monkeypatch.setattr(health.psutil, "cpu_percent", lambda interval=None: 12.5)
    monkeypatch.setattr(health.psutil, "process_iter", lambda attrs: [_fake_process(name) for name in heavy])


def test_version_probe_uses_fixed_argv_shell_false_and_minimal_environment(monkeypatch):
    calls = []
    monkeypatch.setattr(health.shutil, "which", lambda command: r"C:\Tools\claude.exe")

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="Claude Code 2.1.332\n", stderr="")

    monkeypatch.setattr(health.subprocess, "run", fake_run)
    _patch_resources(monkeypatch, available_gib=4.0)

    result = health.collect_worker_health(_runtime())
    runtime = result["runtimes"][0]

    assert runtime["status"] == "ready"
    assert runtime["version"] == "2.1.332"
    assert runtime["auth_status"] == "not_checked"
    assert calls[0][0] == [r"C:\Tools\claude.exe", "--version"]
    assert calls[0][1]["shell"] is False
    assert calls[0][1]["timeout"] == health.VERSION_TIMEOUT_SECONDS
    assert calls[0][1]["stdin"] is health.subprocess.DEVNULL
    assert "API_KEY" not in calls[0][1]["env"]
    assert result["resource"]["ready"] is True


def test_missing_runtime_is_blocked_without_running_a_process(monkeypatch):
    monkeypatch.setattr(health.shutil, "which", lambda command: None)
    monkeypatch.setattr(health.subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    _patch_resources(monkeypatch, available_gib=8.0)

    runtime = health.collect_worker_health(_runtime())["runtimes"][0]

    assert runtime["status"] == "not_installed"
    assert runtime["ready"] is False
    assert runtime["version"] is None


def test_unparseable_version_is_blocked(monkeypatch):
    monkeypatch.setattr(health.shutil, "which", lambda command: r"C:\Tools\claude.exe")
    monkeypatch.setattr(health.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="unknown build", stderr=""))
    _patch_resources(monkeypatch, available_gib=8.0)

    runtime = health.collect_worker_health(_runtime())["runtimes"][0]

    assert runtime["status"] == "unsupported_version"
    assert runtime["ready"] is False
    assert runtime["version"] is None


def test_version_probe_timeout_is_blocked_and_does_not_start_a_worker(monkeypatch):
    monkeypatch.setattr(health.shutil, "which", lambda command: r"C:\Tools\claude.exe")

    def timeout(*args, **kwargs):
        raise health.subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(health.subprocess, "run", timeout)
    _patch_resources(monkeypatch, available_gib=8.0)

    runtime = health.collect_worker_health(_runtime())["runtimes"][0]

    assert runtime["status"] == "probe_timeout"
    assert runtime["ready"] is False


def test_low_memory_blocks_readiness_even_when_cli_is_installed(monkeypatch):
    monkeypatch.setattr(health.shutil, "which", lambda command: r"C:\Tools\claude.exe")
    monkeypatch.setattr(health.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="Claude Code 2.1.332", stderr=""))
    _patch_resources(monkeypatch, available_gib=2.0)

    result = health.collect_worker_health(_runtime())

    assert result["resource"]["ready"] is False
    assert result["runtimes"][0]["status"] == "blocked"
    assert "memory" in result["runtimes"][0]["reason"].lower()


def test_active_local_model_server_blocks_readiness(monkeypatch):
    monkeypatch.setattr(health.shutil, "which", lambda command: r"C:\Tools\claude.exe")
    monkeypatch.setattr(health.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="Claude Code 2.1.332", stderr=""))
    _patch_resources(monkeypatch, available_gib=8.0, heavy=("ollama.exe",))

    result = health.collect_worker_health(_runtime())

    assert result["resource"]["ready"] is False
    assert "ollama.exe" in result["resource"]["heavy_processes"]
    assert result["runtimes"][0]["status"] == "blocked"


def test_nonzero_version_exit_is_blocked_without_exposing_output(monkeypatch):
    monkeypatch.setattr(health.shutil, "which", lambda command: r"C:\Tools\claude.exe")
    monkeypatch.setattr(health.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="token=secret", stderr="login failed: private"))
    _patch_resources(monkeypatch, available_gib=8.0)

    runtime = health.collect_worker_health(_runtime())["runtimes"][0]
    rendered = str(runtime)

    assert runtime["status"] == "probe_failed"
    assert "secret" not in rendered
    assert "private" not in rendered


def test_api_worker_health_endpoint_requires_existing_api_auth(client, monkeypatch):
    from jarvis import api

    monkeypatch.setattr(api, "worker_health_snapshot", lambda: {"resource": {"ready": False}, "runtimes": []})

    assert client.get("/api/workers/health").status_code == 401
    response = client.get("/api/workers/health", headers=client.auth_headers)
    assert response.status_code == 200
    assert response.json() == {"resource": {"ready": False}, "runtimes": []}


@pytest.fixture
def client(jarvis):
    from fastapi.testclient import TestClient
    from jarvis.api import create_app

    token = jarvis.settings.api_token()
    with TestClient(create_app(jarvis)) as test_client:
        test_client.auth_headers = {"Authorization": f"Bearer {token}"}
        yield test_client


def test_version_from_an_unsupported_major_is_blocked(monkeypatch):
    monkeypatch.setattr(health.shutil, "which", lambda command: r"C:\\Tools\\claude.exe")
    monkeypatch.setattr(health.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="Claude Code 3.0.0", stderr=""))
    _patch_resources(monkeypatch, available_gib=8.0)

    runtime = health.collect_worker_health(_runtime())["runtimes"][0]

    assert runtime["status"] == "unsupported_version"
    assert runtime["ready"] is False

def test_default_runtime_commands_are_fixed_and_dispatch_is_disabled():
    assert [(r.id, r.command, r.version_args) for r in health.DEFAULT_RUNTIMES] == [
        ("claude_code", "claude", ("--version",)),
        ("gemini_cli", "gemini", ("--version",)),
        ("antigravity_cli", "agy", ("--version",)),
    ]
