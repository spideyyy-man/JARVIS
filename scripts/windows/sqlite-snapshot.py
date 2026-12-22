#!/usr/bin/env python3
"""Create a consistent read-only SQLite backup for updater integrity checks."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: sqlite-snapshot.py SOURCE_DB DESTINATION_DB", file=sys.stderr)
        return 2
    source_path = Path(sys.argv[1]).resolve()
    destination_path = Path(sys.argv[2]).resolve()
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    source_uri = source_path.as_uri() + "?mode=ro"
    source = sqlite3.connect(source_uri, uri=True, timeout=15.0)
    destination = sqlite3.connect(str(destination_path), timeout=15.0)
    try:
        source.backup(destination, pages=256, sleep=0.05)
        destination.commit()
    finally:
        destination.close()
        source.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
