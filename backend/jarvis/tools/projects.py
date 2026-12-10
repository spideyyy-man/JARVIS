"""Project report: what is happening on the owner's projects, what was done last and how far each has got.

Built from facts, not guesses (no model call):
- the agent control plane's activity (D:\\spideyy\\agent-control-plane, `/api/status`): which AI sessions are working,
  idle or stale on each project, from the AI apps' own hooks;
- JARVIS's own process scan (workspace.py): AI agents running right now and in which folder;
- git: branch, last commits (what was done last, when), uncommitted files, commits not pushed;
- planning files when the project has them: GSD `.planning/STATE.md` (phase/status), a roadmap's checkboxes
  (done of total), or the number of open items in CLAUDE.md.
Folders outside the allowed roots or blocked (PathGuard) are skipped; HYATT projects never appear.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from ..security import SecurityError
from .registry import Tool, ToolContext, ToolRegistry

CONTROL_PLANE = "http://127.0.0.1:8790"
MAX_PROJECTS = 6
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW: no console flashes from git


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _control_plane() -> dict:
    try:
        with urllib.request.urlopen(CONTROL_PLANE + "/api/status", timeout=40) as r:  # noqa: S310 - loopback
            return json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError):
        return {}


def _git(folder: Path, *args: str) -> str:
    try:
        p = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=15,
                           creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
        return p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def git_facts(folder: Path) -> dict:
    if not _git(folder, "rev-parse", "--is-inside-work-tree"):
        return {}
    log = [line.split("\x1f") for line in _git(folder, "log", "-5", "--format=%h\x1f%cr\x1f%s").splitlines() if line]
    facts = {"branch": _git(folder, "branch", "--show-current") or "(detached)",
             "last_commits": [{"when": w, "what": s[:120]} for _h, w, s in log],
             "uncommitted": len([ln for ln in _git(folder, "status", "--porcelain").splitlines() if ln.strip()])}
    ahead = _git(folder, "rev-list", "--count", "@{u}..HEAD")
    if ahead.isdigit():
        facts["not_pushed"] = int(ahead)
    return facts


SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", ".cache", ".private", "coverage"}


def recent_files(folder: Path, guard, limit: int = 3, max_entries: int = 4000) -> list[dict]:
    """The most recently changed files (name and when), 3 levels deep at most - for folders without git."""
    import os

    found: list[tuple[float, str]] = []
    seen = 0
    stack = [(folder, 0)]
    while stack and seen < max_entries:
        d, depth = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            seen += 1
            p = Path(e.path)
            if guard.is_sensitive(p):
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    if depth < 3 and e.name not in SKIP_DIRS and not e.name.startswith("."):
                        stack.append((p, depth + 1))
                elif e.is_file(follow_symlinks=False):
                    found.append((e.stat().st_mtime, str(p.relative_to(folder))))
            except (OSError, ValueError):
                continue
    found.sort(reverse=True)
    out = []
    for mtime, name in found[:limit]:
        mins = int((time.time() - mtime) / 60)
        out.append({"file": name, "when": "just now" if mins < 1 else f"{mins} min ago" if mins < 60 else
                    f"{mins // 60} h ago" if mins < 2880 else f"{mins // 1440} days ago"})
    return out


def progress_facts(folder: Path) -> str:
    """How far the project has got, from its own planning files (first that exists)."""
    state = folder / ".planning" / "STATE.md"
    if state.is_file():
        text = state.read_text(encoding="utf-8", errors="replace")[:6000]
        bits = []
        for key in ("Phase", "Current Phase", "Status", "Progress", "Plan"):
            m = re.search(rf"^\s*(?:\*\*|-\s*)?{key}(?:\*\*)?\s*[:|]\s*(.+)$", text, re.I | re.M)
            if m:
                bits.append(f"{key.lower()}: {m.group(1).strip(' *|')[:80]}")
        if bits:
            return "; ".join(bits[:3])
    for name in (".planning/ROADMAP.md", "ROADMAP.md", "docs/ROADMAP.md", "TODO.md"):
        f = folder / name
        if f.is_file():
            text = f.read_text(encoding="utf-8", errors="replace")[:60000]
            done = len(re.findall(r"^\s*[-*]\s*\[[xX]\]", text, re.M))
            todo = len(re.findall(r"^\s*[-*]\s*\[ \]", text, re.M))
            if done + todo:
                return f"{name}: {done} of {done + todo} done ({round(100 * done / (done + todo))}%)"
    claude = folder / "CLAUDE.md"
    if claude.is_file():
        text = claude.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^##\s*Known open items\s*$(.+?)(?=^##\s|\Z)", text, re.M | re.S)
        if m:
            items = len(re.findall(r"^\d+\.\s", m.group(1), re.M))
            if items:
                return f"{items} open items listed in CLAUDE.md"
    return ""


def _ago(iso: str) -> str:
    try:
        from datetime import datetime

        mins = int((time.time() - datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()) / 60)
    except (ValueError, TypeError):
        return ""
    return "just now" if mins < 1 else f"{mins} min ago" if mins < 60 else f"{mins // 60} h ago" if mins < 2880 else f"{mins // 1440} days ago"


def project_report(ctx: ToolContext, name: str = "") -> dict:
    status = _control_plane()
    activity = status.get("activity") or {}
    catalog = {_norm(p.get("name", "")): p for p in status.get("projects", []) if p.get("path")}
    for p in status.get("projects", []):
        if p.get("path"):
            catalog.setdefault(_norm(Path(p["path"]).name), p)

    # project -> what the hooks say (sessions) and what JARVIS sees running
    rows: dict[str, dict] = {}

    def row(label: str, folder: str = "") -> dict:
        key = _norm(label)
        cat = catalog.get(key)
        r = rows.setdefault(key, {"name": (cat or {}).get("name") or label, "folder": folder or (cat or {}).get("path", ""),
                                  "sessions": [], "running": [], "last_seen": ""})
        if not r["folder"] and folder:
            r["folder"] = folder
        return r

    rank = {"working": 3, "open, idle": 2}
    for group, label in (("confirmed", "working"), ("idle", "open, idle"), ("attention", None)):
        for t in activity.get(group, []):
            proj = t.get("project") or ""
            if proj == "Unassigned":
                proj = t.get("workspace") or ""
            if re.fullmatch(r"g-p-[0-9a-f]{16,}", proj):  # Codex desktop's folder for a ChatGPT project
                proj = "a ChatGPT project"
            if not proj:
                continue
            r = row(proj)
            r["sessions"].append(f"{t.get('app', 'AI')} {label or t.get('status', '')} ({_ago(t.get('updatedAt', ''))})")
            r["rank"] = max(r.get("rank", 0), rank.get(label or "", 1))
            if t.get("updatedAt", "") > r["last_seen"]:
                r["last_seen"] = t["updatedAt"]
    for key, g in ctx.app.workspace._groups().items():
        if key in ("private",) or key.startswith("nofolder:"):
            continue
        r = row(g["name"], g.get("folder", ""))
        r["running"] = sorted({a["kind"] + (" busy" if a["busy"] else "") for a in g["agents"]})
        r["rank"] = max(r.get("rank", 0), 3 if any(a["busy"] for a in g["agents"]) else 2)

    if name:
        want = _norm(name)
        hits = {k: v for k, v in rows.items() if want in k or k in want}
        if not hits:  # a project with nothing running: look it up in the catalog
            cat = next((p for k, p in catalog.items() if want and (want in k or k in want)), None)
            if cat:
                hits = {_norm(cat["name"]): {"name": cat["name"], "folder": cat["path"], "sessions": [], "running": [], "last_seen": ""}}
        rows = hits
    # working now first, then open/idle, then stale; newest activity first within each
    chosen = sorted(rows.values(), key=lambda r: (r.get("rank", 0), r["last_seen"]), reverse=True)[:MAX_PROJECTS]

    projects = []
    for r in chosen:
        folder = None
        if r["folder"]:
            try:  # only inside the allowed roots, never a blocked or credential folder
                folder = ctx.app.guard.resolve(r["folder"])
            except SecurityError:
                folder = None
            if folder and not folder.is_dir():
                folder = None
        item = {"name": r["name"], "now": r["sessions"][:3] or (["running: " + ", ".join(r["running"])] if r["running"] else ["no AI working on it"])}
        if folder:
            item.update(git_facts(folder))
            if not item.get("last_commits"):  # no git: what changed last is the newest files
                recent = recent_files(folder, ctx.app.guard)
                if recent:
                    item["recent_files"] = recent
            prog = progress_facts(folder)
            if prog:
                item["progress"] = prog
        projects.append(item)
    if not projects:
        return {"projects": [], "summary": f"I couldn't find a project called {name}." if name else
                "No project has AI activity right now, and I can't see any agent running."}
    return {"projects": projects, "summary": describe(projects),
            "source_note": "" if status else "The agent control plane is not answering, so hook sessions are missing."}


def describe(projects: list[dict]) -> str:
    parts = []
    for p in projects:
        bits = [", ".join(p["now"])]
        if p.get("last_commits"):
            c = p["last_commits"][0]
            bits.append(f"last commit {c['when']}: \"{c['what']}\"")
        elif p.get("recent_files"):
            f = p["recent_files"][0]
            bits.append(f"last changed {f['file']} {f['when']}")
        if p.get("uncommitted"):
            bits.append(f"{p['uncommitted']} uncommitted file{'s' if p['uncommitted'] != 1 else ''}")
        if p.get("not_pushed"):
            bits.append(f"{p['not_pushed']} commit{'s' if p['not_pushed'] != 1 else ''} not pushed")
        if p.get("progress"):
            bits.append(p["progress"])
        parts.append(f"{p['name']}: " + "; ".join(bits) + ".")
    head = f"{len(projects)} project{'s' if len(projects) != 1 else ''}. " if len(projects) > 1 else ""
    return head + " ".join(parts)


def register(reg: ToolRegistry) -> None:
    reg.register(Tool("project_report", "Report on the user's projects: which AI sessions work on each now, what was done last "
                      "(recent commits), uncommitted or unpushed work, and progress from the project's plan. Optional name = one project.",
                      {"name": {"type": "string"}}, project_report, timeout=90))
