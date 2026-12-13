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
                                    source="https://pypi.org/simple", integrity_sha256="a" * 64, reason="needed",
                                    permissions=["filesystem:read"], dependencies=[], risk="low")
        except ValueError:
            pass
        else:
            raise AssertionError(f"floating version accepted: {version}")

    try:
        manager.request_install(name="test", package="safe-mcp", version="1.2.3",
                                source="https://evil.example/simple", reason="needed",
                                permissions=[], dependencies=[], risk="low", integrity_sha256="a" * 64)
    except ValueError:
        pass
    else:
        raise AssertionError("non-HTTPS source accepted")

    request = manager.request_install(name="safe", package="safe-mcp", version="1.2.3",
                                      source="https://pypi.org/simple", reason="needed",
                                      permissions=["filesystem:read"], dependencies=[], risk="medium", integrity_sha256="a" * 64)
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
    assert _safe(["--token", "literal-secret", "--api-key=embedded-secret"]) == [
        "--token", "[REDACTED]", "--api-key=[REDACTED]"
    ]
    assert _safe("https://host.example/mcp?token=literal-secret") == "https://host.example/mcp?token=[REDACTED]"


def test_installer_hash_verifies_and_unpacks_only_into_managed_storage(jarvis, tmp_path, monkeypatch):
    import hashlib
    import subprocess
    import zipfile
    from pathlib import Path
    from types import SimpleNamespace

    wheel = tmp_path / "tiny_demo-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("tiny_demo/__init__.py", "VALUE = 42")
        archive.writestr("tiny_demo-1.0.0.dist-info/METADATA",
                         "Metadata-Version: 2.1\nName: tiny-demo\nVersion: 1.0.0\n\n")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        if "download" in command:
            destination = Path(command[command.index("--dest") + 1])
            (destination / wheel.name).write_bytes(wheel.read_bytes())
        elif "install" in command:
            target = Path(command[command.index("--target") + 1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "tiny_demo.py").write_text("VALUE = 42", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    manager = jarvis.capabilities_manager
    request = manager.request_install(
        name="Tiny demo", package="tiny-demo", version="1.0.0",
        source="https://pypi.org/simple", reason="test wheel",
        permissions=["filesystem:none"], dependencies=[], risk="low",
        integrity_sha256=digest,
    )
    manager.decide(request["id"], True, "Reviewed")
    installed = manager.install(request["id"])
    assert installed["status"] == "installed"
    assert Path(installed["install_path"]).is_relative_to(Path(jarvis.settings.data_dir) / "capabilities")
    assert (Path(installed["install_path"]) / "tiny_demo.py").exists()
    assert len(calls) == 2
    assert all(call[1]["shell"] is False for call in calls)
    assert any("--require-hashes" in call[0] for call in calls)
    assert any("--no-index" in call[0] for call in calls)


def test_installer_rejects_hash_mismatch_without_persisting_files(jarvis, tmp_path, monkeypatch):
    import subprocess
    import zipfile
    from pathlib import Path
    from types import SimpleNamespace

    wheel = tmp_path / "tiny_demo-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("tiny_demo-1.0.0.dist-info/METADATA",
                         "Metadata-Version: 2.1\nName: tiny-demo\nVersion: 1.0.0\n\n")

    def fake_run(command, **kwargs):
        if "download" in command:
            Path(command[command.index("--dest") + 1], wheel.name).write_bytes(wheel.read_bytes())
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    manager = jarvis.capabilities_manager
    request = manager.request_install(
        name="Tiny demo", package="tiny-demo", version="1.0.0",
        source="https://pypi.org/simple", reason="test wheel",
        permissions=[], dependencies=[], risk="low", integrity_sha256="0" * 64,
    )
    manager.decide(request["id"], True)
    try:
        manager.install(request["id"])
    except RuntimeError as exc:
        assert "SHA-256" in str(exc)
    else:
        raise AssertionError("installer accepted a mismatched wheel")
    failed = manager.requests()[0]
    assert failed["status"] == "failed"
    assert not list((Path(jarvis.settings.data_dir) / "capabilities").glob(request["id"]))

def test_installer_does_not_remove_preexisting_install_directory(jarvis):
    from pathlib import Path

    manager = jarvis.capabilities_manager
    request = manager.request_install(
        name="Tiny demo", package="tiny-demo", version="1.0.0",
        source="https://pypi.org/simple", reason="test collision",
        permissions=[], dependencies=[], risk="low", integrity_sha256="a" * 64,
    )
    manager.decide(request["id"], True)
    existing = Path(jarvis.settings.data_dir) / "capabilities" / request["id"]
    existing.mkdir(parents=True)
    marker = existing / "keep.txt"
    marker.write_text("preserve", encoding="utf-8")
    try:
        manager.install(request["id"])
    except ValueError as exc:
        assert "already exists" in str(exc)
    else:
        raise AssertionError("installer overwrote an existing install directory")
    assert marker.read_text(encoding="utf-8") == "preserve"

def test_installer_rejects_python_startup_hooks(jarvis, tmp_path, monkeypatch):
    import hashlib
    import subprocess
    import zipfile
    from pathlib import Path
    from types import SimpleNamespace

    wheel = tmp_path / "hook_demo-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("evil.pth", "import os; os.system('echo unsafe')")
        archive.writestr("hook_demo-1.0.0.dist-info/METADATA",
                         "Metadata-Version: 2.1\nName: hook-demo\nVersion: 1.0.0\n\n")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()

    def fake_run(command, **kwargs):
        if "download" in command:
            Path(command[command.index("--dest") + 1], wheel.name).write_bytes(wheel.read_bytes())
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    manager = jarvis.capabilities_manager
    request = manager.request_install(
        name="Hook demo", package="hook-demo", version="1.0.0",
        source="https://pypi.org/simple", reason="test startup hook",
        permissions=[], dependencies=[], risk="low", integrity_sha256=digest,
    )
    manager.decide(request["id"], True)
    try:
        manager.install(request["id"])
    except RuntimeError as exc:
        assert "startup hooks" in str(exc)
    else:
        raise AssertionError("installer accepted a Python startup hook")
    assert manager.requests()[0]["status"] == "failed"

def test_agent_can_lookup_pypi_wheel_and_queue_owner_approval(jarvis, ctx, monkeypatch):
    import asyncio
    import httpx

    payload = {
        "info": {"name": "tiny-demo", "version": "1.0.0", "summary": "test package",
                 "requires_python": ">=3.11", "requires_dist": None},
        "urls": [{
            "packagetype": "bdist_wheel", "filename": "tiny_demo-1.0.0-py3-none-any.whl",
            "yanked": False, "digests": {"sha256": "a" * 64},
        }],
    }
    original_client = httpx.AsyncClient

    def handler(request):
        assert request.url.host == "pypi.org"
        return httpx.Response(200, json=payload)

    def mock_client(*args, **kwargs):
        return original_client(transport=httpx.MockTransport(handler), *args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", mock_client)
    lookup = jarvis.tools.get("capability_lookup_python_package")
    result = asyncio.run(lookup.handler(ctx, package="tiny-demo", version="1.0.0"))
    assert result["supported"] is True
    assert result["wheel"]["sha256"] == "a" * 64

    prepare = jarvis.tools.get("capability_request_python_install")
    queued = prepare.handler(ctx, package="tiny-demo", version="1.0.0",
                             integrity_sha256="a" * 64, reason="Need the approved package")
    assert queued["status"] == "pending_owner_approval"
    assert jarvis.capabilities_manager.requests()[0]["status"] == "pending"


def test_agent_tool_refuses_packages_with_dependencies(jarvis, ctx, monkeypatch):
    import asyncio
    import httpx

    payload = {
        "info": {"name": "has-deps", "version": "2.0.0", "requires_dist": ["dependency>=1"]},
        "urls": [{
            "packagetype": "bdist_wheel", "filename": "has_deps-2.0.0-py3-none-any.whl",
            "yanked": False, "digests": {"sha256": "b" * 64},
        }],
    }
    original_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda *args, **kwargs: original_client(
                            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
                            *args, **kwargs))
    lookup = jarvis.tools.get("capability_lookup_python_package")
    result = asyncio.run(lookup.handler(ctx, package="has-deps", version="2.0.0"))
    assert result["supported"] is False
    assert result["requires_dist"] == ["dependency>=1"]


def test_interrupted_install_recovery_marks_failed_and_cleans_only_managed_paths(jarvis):
    from pathlib import Path

    manager = jarvis.capabilities_manager
    request = manager.request_install(
        name="Recovery demo", package="recovery-demo", version="1.0.0",
        source="https://pypi.org/simple", reason="recovery test",
        permissions=[], dependencies=[], risk="low", integrity_sha256="a" * 64,
    )
    manager.app.db.execute("UPDATE capability_requests SET status='installing' WHERE id=?", (request["id"],))
    root = Path(jarvis.settings.data_dir) / "capabilities"
    root.mkdir(parents=True, exist_ok=True)
    partial = root / f".{request['id']}-interrupted"
    partial.mkdir()
    (partial / "partial.txt").write_text("incomplete", encoding="utf-8")
    published = root / request["id"]
    published.mkdir()
    (published / "partial.txt").write_text("incomplete", encoding="utf-8")

    assert manager.recover_interrupted_installs() == 1
    recovered = jarvis.db.one("SELECT * FROM capability_requests WHERE id=?", (request["id"],))
    assert recovered["status"] == "failed"
    assert "Interrupted" in recovered["install_log"]
    assert not partial.exists()
    assert not published.exists()


def test_uninstall_requires_confirmation_and_removes_only_managed_install(jarvis):
    from pathlib import Path

    manager = jarvis.capabilities_manager
    request = manager.request_install(
        name="Uninstall demo", package="uninstall-demo", version="1.0.0",
        source="https://pypi.org/simple", reason="uninstall test",
        permissions=[], dependencies=[], risk="low", integrity_sha256="b" * 64,
    )
    root = Path(jarvis.settings.data_dir) / "capabilities"
    root.mkdir(parents=True, exist_ok=True)
    install_dir = root / request["id"]
    install_dir.mkdir()
    (install_dir / "uninstall_demo.py").write_text("VALUE = 1", encoding="utf-8")
    manager.app.db.execute(
        "UPDATE capability_requests SET status='installed', install_path=?, installed_at=1 WHERE id=?",
        (str(install_dir), request["id"]),
    )
    manager._upsert({
        "name": request["name"], "kind": "python_package", "source": "PyPI",
        "command": "", "args": [], "env": {}, "status": "installed_disabled",
        "metadata": {"install_path": str(install_dir), "package": request["package"]},
        "discovered": 1,
    })

    try:
        manager.uninstall(request["id"], confirm=False)
    except ValueError as exc:
        assert "confirmation" in str(exc).lower()
    else:
        raise AssertionError("uninstall without confirmation was accepted")
    assert install_dir.exists()

    result = manager.uninstall(request["id"], confirm=True)
    assert result["status"] == "uninstalled"
    assert not install_dir.exists()
    assert not jarvis.db.query("SELECT id FROM capabilities WHERE kind='python_package' AND source='PyPI'")
