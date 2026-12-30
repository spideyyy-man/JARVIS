"""Index curated Obsidian Second Brain notes into JARVIS KnowledgeBase.

Allowed:
  Memory/**/*.md and Notes/**/*.md -> second-brain-curated-global
  Projects/<project>/<project>.md -> second-brain-curated-project-<slug>

Raw chat notes, imports, Inbox, scripts, Obsidian config and non-Markdown files are excluded.
Files containing secret-shaped or sensitive-identifier patterns are skipped.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
VAULT = Path(r"D:\spideyy\second-brain").resolve()
sys.path.insert(0, str(BACKEND))

from jarvis.config import load_settings
from jarvis.db import Database
from jarvis.knowledge import KnowledgeBase, make_embedder
from jarvis.security import looks_secret
from jarvis.tools.tab import SENSITIVE

GLOBAL_SPACE = "second-brain-curated-global"
PROJECT_PREFIX = "second-brain-curated-project-"
MAX_BYTES = 1_000_000


class SmallBatchEmbedder:
    """Keep local Ollama embedding requests small; large batches timed out on this machine."""
    def __init__(self, base, batch_size: int = 2):
        self.base = base
        self.batch_size = batch_size
        self.name = base.name
        self.dim = base.dim

    def embed(self, texts: list[str]) -> np.ndarray:
        parts = []
        for start in range(0, len(texts), self.batch_size):
            vecs = self.base.embed(texts[start:start + self.batch_size])
            self.dim = vecs.shape[1]
            parts.append(vecs)
        return np.concatenate(parts, axis=0) if parts else np.zeros((0, self.dim), dtype=np.float32)


def slug(value: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def allowed_files() -> list[tuple[Path, str]]:
    selected: list[tuple[Path, str]] = []
    for folder in ("Memory", "Notes"):
        root = VAULT / folder
        if root.is_dir():
            for path in root.rglob("*.md"):
                if path.is_file() and not path.is_symlink():
                    selected.append((path.resolve(), GLOBAL_SPACE))
    projects = VAULT / "Projects"
    if projects.is_dir():
        for project_dir in projects.iterdir():
            if not project_dir.is_dir() or project_dir.is_symlink():
                continue
            hub = project_dir / f"{project_dir.name}.md"
            if hub.is_file() and not hub.is_symlink():
                selected.append((hub.resolve(), PROJECT_PREFIX + slug(project_dir.name)))
    return sorted(set(selected), key=lambda item: str(item[0]).lower())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not VAULT.is_dir():
        raise SystemExit(f"Vault not found: {VAULT}")
    selected = allowed_files()
    report = {"vault": str(VAULT), "selected": len(selected), "dry_run": args.dry_run,
              "indexed": 0, "unchanged": 0, "skipped": [], "removed_stale": 0}
    eligible: list[tuple[Path, str]] = []
    for path, space in selected:
        try:
            if path.stat().st_size > MAX_BYTES:
                report["skipped"].append({"file": str(path), "reason": "over 1 MB"})
                continue
            content = path.read_text(encoding="utf-8-sig", errors="strict")
            if not content.strip():
                report["skipped"].append({"file": str(path), "reason": "empty"})
                continue
            if looks_secret(content) or SENSITIVE.search(content):
                report["skipped"].append({"file": str(path), "reason": "sensitive-pattern detected"})
                continue
            eligible.append((path, space))
        except (OSError, UnicodeError) as exc:
            report["skipped"].append({"file": str(path), "reason": type(exc).__name__})

    report["eligible"] = len(eligible)
    if args.dry_run:
        report["spaces"] = sorted({space for _path, space in eligible})
        print(json.dumps(report, indent=2))
        return 0

    settings = load_settings()
    backup_dir = settings.data_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"jarvis-pre-second-brain-{datetime.now():%Y%m%d-%H%M%S}.db"
    source_db = sqlite3.connect(str(settings.db_path))
    backup_db = sqlite3.connect(str(backup_path))
    source_db.backup(backup_db)
    backup_db.close()
    source_db.close()

    db = Database(settings.db_path)
    kb = KnowledgeBase(db, SmallBatchEmbedder(make_embedder(settings), batch_size=2))
    eligible_sources = {str(path) for path, _space in eligible}
    active_spaces = {space for _path, space in eligible}
    active_spaces.add(GLOBAL_SPACE)

    for path, space in eligible:
        result = kb.ingest_file(path, space)
        report["indexed" if result["status"] == "indexed" else "unchanged"] += 1

    # Reconcile only documents owned by this indexer. Skipped files are removed too.
    for item in kb.documents():
        space = item.get("space", "")
        source = str(item.get("source", ""))
        if (space == GLOBAL_SPACE or space.startswith(PROJECT_PREFIX)) and source.lower().startswith(str(VAULT).lower()):
            if source not in eligible_sources or space not in active_spaces:
                kb.delete_document(item["id"])
                report["removed_stale"] += 1

    report["backup"] = str(backup_path)
    report["spaces"] = kb.spaces()
    db.close()
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
