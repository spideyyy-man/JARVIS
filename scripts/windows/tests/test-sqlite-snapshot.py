#!/usr/bin/env python3
"""Verify online snapshots work while another SQLite connection is open."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    helper = Path(__file__).resolve().parents[1] / "sqlite-snapshot.py"
    with tempfile.TemporaryDirectory(prefix="jarvis-sqlite-snapshot-") as temp:
        root = Path(temp)
        source = root / "source.sqlite"
        snapshot = root / "snapshot.sqlite"
        connection = sqlite3.connect(source, timeout=10.0)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE checks (value TEXT NOT NULL)")
            connection.execute("INSERT INTO checks(value) VALUES ('preserve-me')")
            connection.commit()
            connection.execute("BEGIN")
            assert connection.execute("SELECT value FROM checks").fetchone()[0] == "preserve-me"
            result = subprocess.run(
                [sys.executable, str(helper), str(source), str(snapshot)],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode:
                raise RuntimeError(result.stderr or result.stdout or "SQLite snapshot failed")
            copy = sqlite3.connect(snapshot)
            try:
                value = copy.execute("SELECT value FROM checks").fetchone()[0]
            finally:
                copy.close()
            if value != "preserve-me":
                raise AssertionError("Snapshot did not preserve the committed database contents.")
        finally:
            connection.close()
    print("PASS: SQLite online backup succeeds while the source DB remains open.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
