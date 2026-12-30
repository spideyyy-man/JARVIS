"""Create a WAL-safe JARVIS/control-plane backup and run an isolated restore/rollback drill.

This script never restores over the live JARVIS database. The drill uses a temporary database.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


DEVICE_ROOT = Path(r"D:\spideyy")
JARVIS_DB = Path.home() / ".jarvis" / "jarvis.db"
LEDGER = DEVICE_ROOT / ".agent-control" / "agent-events.jsonl"
DIAGNOSTICS = DEVICE_ROOT / ".agent-control" / "hook-diagnostics.jsonl"
HOOK_SESSIONS = DEVICE_ROOT / ".agent-control" / "hook-sessions"
CONTROL_PLANE = DEVICE_ROOT / "agent-control-plane"
PROJECT_REGISTRY = DEVICE_ROOT / "PROJECT_REGISTRY.json"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def open_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )]
    return {name: int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]) for name in names}


def verify_database(path: Path) -> dict:
    conn = open_readonly(path)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_key_check").fetchall()
        return {
            "integrity": integrity,
            "foreign_key_violations": len(foreign_keys),
            "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
            "tables": table_counts(conn),
        }
    finally:
        conn.close()


def online_backup(source: Path, destination: Path) -> dict:
    src = open_readonly(source)
    dst = sqlite3.connect(destination)
    try:
        src.backup(dst, pages=256, sleep=0.05)
        dst.commit()
        # Keep the portable snapshot self-contained: no live WAL/SHM sidecars.
        dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        dst.execute("PRAGMA journal_mode=DELETE")
    finally:
        dst.close()
        src.close()
    report = verify_database(destination)
    if report["integrity"] != "ok" or report["foreign_key_violations"]:
        raise RuntimeError(f"Backup verification failed: {report}")
    return report


def jsonl_stats(path: Path) -> dict:
    if not path.exists():
        return {"present": False, "lines": 0, "valid": 0, "malformed": 0}
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    valid, malformed = [], 0
    for line in lines:
        if not line.strip():
            continue
        try:
            valid.append(json.loads(line))
        except (ValueError, TypeError):
            malformed += 1
    latest = {}
    for row in valid:
        task_id, stamp = row.get("task_id"), row.get("timestamp")
        if task_id and stamp and (task_id not in latest or stamp >= latest[task_id].get("timestamp", "")):
            latest[task_id] = row
    return {
        "present": True,
        "lines": len(lines),
        "valid": len(valid),
        "malformed": malformed,
        "distinct_tasks": len(latest),
        "event_counts": dict(Counter(str(r.get("event", "")) for r in valid)),
        "latest_state_counts": dict(Counter(str(r.get("event", "")) for r in latest.values())),
    }


def copy_if_present(source: Path, destination: Path, copied: list[Path]) -> None:
    if source.is_file():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied.append(destination)


def restore_to_test_target(backup: Path, target: Path, expected_sha: str) -> Path | None:
    """Atomic restore used only by the isolated drill; caller must keep target closed."""
    if sha256(backup) != expected_sha:
        raise ValueError("Backup checksum mismatch; target was not touched")
    if Path(str(target) + "-wal").exists() or Path(str(target) + "-shm").exists():
        raise RuntimeError("Target has SQLite sidecars; close/checkpoint it before restore")
    try:
        verified = verify_database(backup)
    except sqlite3.DatabaseError as exc:
        raise ValueError("Backup is not a valid SQLite database") from exc
    if verified["integrity"] != "ok" or verified["foreign_key_violations"]:
        raise ValueError("Backup failed SQLite integrity checks")
    stage = target.with_name(target.name + ".stage-" + uuid.uuid4().hex)
    src = open_readonly(backup)
    dst = sqlite3.connect(stage)
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()
    staged_report = verify_database(stage)
    if staged_report["integrity"] != "ok" or staged_report["tables"] != verified["tables"]:
        stage.unlink(missing_ok=True)
        raise RuntimeError("Staged restore does not match the verified backup")
    rollback = None
    if target.exists():
        rollback = target.with_name(target.name + ".rollback-" + uuid.uuid4().hex)
        os.replace(target, rollback)
    try:
        os.replace(stage, target)
    except Exception:
        if rollback and rollback.exists():
            os.replace(rollback, target)
        stage.unlink(missing_ok=True)
        raise
    return rollback


def restore_rollback_drill(backup: Path, expected_counts: dict[str, int]) -> dict:
    with tempfile.TemporaryDirectory(prefix="jarvis-restore-drill-") as temp:
        target = Path(temp) / "target.sqlite"
        conn = sqlite3.connect(target)
        conn.execute("CREATE TABLE rollback_marker (value TEXT NOT NULL)")
        conn.execute("INSERT INTO rollback_marker VALUES ('pre-restore-state')")
        conn.commit()
        conn.close()

        expected = sha256(backup)
        bad = Path(temp) / "corrupt.sqlite"
        bad.write_bytes(b"not a SQLite database")
        for bad_expected in (expected, sha256(bad)):
            try:
                restore_to_test_target(bad, target, bad_expected)
                raise AssertionError("Corrupt backup was unexpectedly accepted")
            except ValueError:
                pass
            conn = sqlite3.connect(target)
            marker_survived = conn.execute("SELECT value FROM rollback_marker").fetchone()[0] == "pre-restore-state"
            conn.close()
            if not marker_survived:
                raise AssertionError("Rejected restore modified the existing target")

        rollback = restore_to_test_target(backup, target, expected)
        restored = verify_database(target)
        if restored["tables"] != expected_counts:
            raise AssertionError("Restored table counts do not match the backup")
        if not rollback:
            raise AssertionError("Restore did not retain a rollback copy")

        restore_to_test_target(rollback, target, sha256(rollback))
        conn = sqlite3.connect(target)
        rollback_worked = conn.execute("SELECT value FROM rollback_marker").fetchone()[0] == "pre-restore-state"
        conn.close()
        if not rollback_worked:
            raise AssertionError("Rollback did not recover the pre-restore target")

        restore_to_test_target(backup, target, expected)
        final = verify_database(target)
        if final["tables"] != expected_counts or final["integrity"] != "ok":
            raise AssertionError("Reapplying the verified backup failed")
        return {
            "corrupt_backup_rejected_without_target_change": True,
            "restore_integrity": restored["integrity"],
            "rollback_recovered_pre_restore_state": True,
            "reapply_verified_backup": True,
        }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup-root", type=Path, default=Path.home() / ".jarvis" / "backups")
    parser.add_argument("--db", type=Path, default=JARVIS_DB)
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = args.backup_root / f"platform-state-{stamp}"
    destination.mkdir(parents=True, exist_ok=False)

    db_copy = destination / "jarvis.db"
    db_report = online_backup(args.db, db_copy)
    copied: list[Path] = [db_copy]
    copy_if_present(LEDGER, destination / "agent-events.jsonl", copied)
    copy_if_present(DIAGNOSTICS, destination / "hook-diagnostics.jsonl", copied)
    copy_if_present(PROJECT_REGISTRY, destination / "PROJECT_REGISTRY.json", copied)
    copy_if_present(CONTROL_PLANE / "project-catalog.json", destination / "project-catalog.json", copied)
    if HOOK_SESSIONS.is_dir():
        target_sessions = destination / "hook-sessions"
        shutil.copytree(HOOK_SESSIONS, target_sessions)
        copied.extend(p for p in target_sessions.rglob("*") if p.is_file())

    files = {
        str(p.relative_to(destination)): {"bytes": p.stat().st_size, "sha256": sha256(p)}
        for p in sorted(copied)
    }
    ledger_report = jsonl_stats(destination / "agent-events.jsonl")
    diagnostics_report = jsonl_stats(destination / "hook-diagnostics.jsonl")
    drill = restore_rollback_drill(db_copy, db_report["tables"])
    manifest = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_database": str(args.db),
        "database": db_report,
        "activity_ledger": ledger_report,
        "hook_diagnostics": diagnostics_report,
        "restore_rollback_drill": drill,
        "files": files,
        "secrets_excluded": True,
        "live_database_modified": False,
    }
    manifest_path = destination / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": "PASS",
        "backup_directory": str(destination),
        "database_integrity": db_report["integrity"],
        "ledger_valid_lines": ledger_report.get("valid", 0),
        "ledger_malformed_lines": ledger_report.get("malformed", 0),
        "restore_rollback_drill": drill,
        "manifest": str(manifest_path),
        "live_database_modified": False,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
