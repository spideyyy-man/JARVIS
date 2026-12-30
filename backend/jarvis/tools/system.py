"""Computer intelligence: performance, processes, disks, applications, dev environment."""
from __future__ import annotations

import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil

from ..security import Level, SecurityError
from .registry import Tool, ToolContext, ToolRegistry

GB = 1024 ** 3


def snapshot(interval: float = 0.0) -> dict:
    """Cheap metrics sample used by both the tool and the live dashboard."""
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    disk = psutil.disk_usage(str(Path.home()))
    net = psutil.net_io_counters()
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except (OSError, AttributeError):
        load = []
    return {
        "ts": time.time(),
        "cpu": {"percent": psutil.cpu_percent(interval=interval or None), "cores": psutil.cpu_count(), "load_avg": load},
        "memory": {"percent": vm.percent, "used_gb": round(vm.used / GB, 2), "total_gb": round(vm.total / GB, 2), "available_gb": round(vm.available / GB, 2)},
        "swap": {"percent": sw.percent, "used_gb": round(sw.used / GB, 2)},
        "disk": {"percent": disk.percent, "free_gb": round(disk.free / GB, 1), "total_gb": round(disk.total / GB, 1)},
        "net": {"sent_mb": round(net.bytes_sent / 1e6, 1), "recv_mb": round(net.bytes_recv / 1e6, 1)} if net else {},
    }


def _top_processes(sort_by: str = "cpu", limit: int = 8, name_filter: str = "", include_details: bool = True) -> list[dict]:
    """Two passes: the sort key for every process, then the costly fields (status, user, memory) only for
    the rows shown. On Windows each of those fields takes 2-3 s across a few hundred processes, which made
    one system_stats call take 15-20 s when they were read for everything."""
    nf = name_filter.lower()
    procs: list[tuple[psutil.Process, dict]] = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            info = dict(p.info)
            if info["pid"] == 0:  # Windows "System Idle Process": its CPU figure is idle time, not load
                continue
            if nf and nf not in (info["name"] or "").lower():
                if nf not in " ".join(p.as_dict(["cmdline"], ad_value=None)["cmdline"] or []).lower():
                    continue
            if sort_by == "cpu":
                p.cpu_percent(None)  # first sample; the second one below gives the percentage
            else:
                info["memory_percent"] = p.as_dict(["memory_percent"], ad_value=None)["memory_percent"]
            procs.append((p, info))
        except psutil.Error:
            continue
    if sort_by == "cpu":  # cpu_percent needs two samples to be meaningful
        time.sleep(0.25)
        for p, info in procs:
            try:
                info["cpu_percent"] = p.cpu_percent(None)
            except psutil.Error:
                info["cpu_percent"] = None
    key = "cpu_percent" if sort_by == "cpu" else "memory_percent"
    procs.sort(key=lambda pi: pi[1].get(key) or 0, reverse=True)
    rows = []
    for p, info in procs[:limit]:
        if include_details:
            try:
                more = p.as_dict(["username", "status", "cmdline"] + ([] if "memory_percent" in info else ["memory_percent"]), ad_value=None)
            except psutil.Error:
                more = {"username": None, "status": "exited", "cmdline": None}
        else:
            # The conversational summary only needs process names and percentages. Reading command lines,
            # usernames and statuses can be very slow or blocked for protected Windows processes.
            more = {"username": None, "status": "unknown", "cmdline": None}
        info.update(more)
        rows.append({"pid": info["pid"], "name": info["name"], "user": info["username"], "cpu_percent": round(info.get("cpu_percent") or 0, 1),
                     "memory_percent": round(info.get("memory_percent") or 0, 2), "status": info["status"],
                     "command": " ".join(info["cmdline"] or [])[:160]})
    return rows


def system_stats(ctx: ToolContext) -> dict:
    snap = snapshot(interval=0.4)
    issues = []
    if snap["cpu"]["percent"] > 85:
        issues.append(f"CPU is heavily loaded ({snap['cpu']['percent']}%).")
    if snap["memory"]["percent"] > 85:
        issues.append(f"Memory pressure is high ({snap['memory']['percent']}% used).")
    if snap["swap"]["percent"] > 50:
        issues.append("Significant swap usage - the machine is short on RAM.")
    if snap["disk"]["percent"] > 90:
        issues.append(f"Disk is nearly full ({snap['disk']['free_gb']} GB free).")
    snap.update({
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "uptime_hours": round((time.time() - psutil.boot_time()) / 3600, 1),
        "top_cpu": _top_processes("cpu", 5, include_details=False),
        "top_memory": _top_processes("memory", 5, include_details=False),
        "assessment": issues or ["No performance problems detected."],
        "history": ctx.app.monitor.summary() if ctx.app.monitor else {},
    })
    return snap


def list_processes(ctx: ToolContext, sort_by: str = "cpu", limit: int = 15, name_filter: str = "") -> dict:
    return {"total": len(psutil.pids()), "processes": _top_processes(sort_by, min(limit, 100), name_filter)}


def disk_usage(ctx: ToolContext, path: str = "") -> dict:
    parts = []
    for p in psutil.disk_partitions(all=False):
        try:
            u = psutil.disk_usage(p.mountpoint)
            parts.append({"mount": p.mountpoint, "fs": p.fstype, "total_gb": round(u.total / GB, 1), "free_gb": round(u.free / GB, 1), "percent": u.percent})
        except OSError:
            continue
    out: dict = {"partitions": parts}
    if path:
        root = ctx.app.guard.resolve(path)
        sizes, deadline = [], time.time() + 15
        for child in root.iterdir():
            total = 0
            try:
                if child.is_symlink() or ctx.app.guard.is_sensitive(child):
                    continue
                if child.is_file():
                    total = child.stat().st_size
                else:
                    for dirpath, _dirs, files in os.walk(child):
                        for f in files:
                            try:
                                total += os.lstat(os.path.join(dirpath, f)).st_size
                            except OSError:
                                pass
                        if time.time() > deadline:
                            break
            except OSError:
                continue
            sizes.append({"name": child.name, "is_dir": child.is_dir(), "size_mb": round(total / 1e6, 2)})
        sizes.sort(key=lambda s: s["size_mb"], reverse=True)
        out["largest_in"] = {"path": str(root), "entries": sizes[:20], "truncated": time.time() > deadline}
    return out


DEV_TOOLS = ["python3", "pip", "node", "npm", "pnpm", "yarn", "git", "docker", "go", "cargo", "rustc", "java", "gcc", "make", "code", "cursor", "nvim", "vim", "uv", "poetry", "pytest"]


def _desktop_apps() -> list[dict]:
    apps: list[dict] = []
    system = platform.system()
    if system == "Linux":
        for base in ["/usr/share/applications", str(Path.home() / ".local/share/applications"), "/var/lib/flatpak/exports/share/applications"]:
            for entry in Path(base).glob("*.desktop") if Path(base).is_dir() else []:
                name = exec_ = ""
                try:
                    for line in entry.read_text(errors="ignore").splitlines():
                        if line.startswith("Name=") and not name:
                            name = line[5:]
                        elif line.startswith("Exec=") and not exec_:
                            exec_ = line[5:]
                except OSError:
                    continue
                if name:
                    apps.append({"name": name, "exec": exec_, "source": str(entry)})
    elif system == "Darwin":
        for base in ["/Applications", str(Path.home() / "Applications")]:
            for entry in Path(base).glob("*.app") if Path(base).is_dir() else []:
                apps.append({"name": entry.stem, "exec": str(entry), "source": str(entry)})
    elif system == "Windows":
        for base in [os.environ.get("ProgramData", "") + r"\Microsoft\Windows\Start Menu\Programs", os.environ.get("APPDATA", "") + r"\Microsoft\Windows\Start Menu\Programs"]:
            for entry in Path(base).rglob("*.lnk") if Path(base).is_dir() else []:
                apps.append({"name": entry.stem, "exec": str(entry), "source": str(entry)})
    return apps


def list_installed_apps(ctx: ToolContext, name_filter: str = "") -> dict:
    apps = [a for a in _desktop_apps() if name_filter.lower() in a["name"].lower()]
    cli = [{"name": t, "path": shutil.which(t)} for t in DEV_TOOLS if shutil.which(t) and name_filter.lower() in t]
    return {"desktop_applications": sorted(apps, key=lambda a: a["name"].lower())[:200], "developer_tools_on_path": cli}


def _version(cmd: list[str]) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        lines = [l for l in (out.stdout or out.stderr).strip().splitlines() if not l.startswith("Picked up")]
        return lines[0][:80]
    except Exception:
        return ""


def dev_environment(ctx: ToolContext, projects_root: str = "") -> dict:
    tools = {}
    for name, cmd in {"python": [sys.executable, "--version"], "node": ["node", "--version"], "npm": ["npm", "--version"], "git": ["git", "--version"],
                      "docker": ["docker", "--version"], "go": ["go", "version"], "rust": ["rustc", "--version"], "java": ["java", "-version"]}.items():
        if shutil.which(cmd[0]) or cmd[0] == sys.executable:
            tools[name] = _version(cmd)
    root = ctx.app.guard.resolve(projects_root or str(ctx.app.settings.allowed_roots[0]))
    markers = {"pyproject.toml": "python", "requirements.txt": "python", "package.json": "node", "Cargo.toml": "rust", "go.mod": "go", "pom.xml": "java"}
    projects = []
    for dirpath, dirs, files in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "venv", "__pycache__", "dist", "build")] if depth < 3 else []
        kinds = sorted({markers[f] for f in files if f in markers})
        is_git = (Path(dirpath) / ".git").exists()
        if kinds or is_git:
            projects.append({"path": dirpath, "stack": kinds, "git": is_git})
            dirs[:] = []
        if len(projects) >= 40:
            break
    return {"toolchains": tools, "editors": [e for e in ("code", "cursor", "nvim", "vim", "idea", "pycharm") if shutil.which(e)],
            "shell": os.environ.get("SHELL", ""), "projects_root": str(root), "projects": projects}


_TRAILING = re.compile(r"\s+(?:which|that|who|it'?s|it is|that'?s|for me|please|now|again|already|app|application|window|program)\b.*$", re.I)


def clean_app_name(raw: str) -> str:
    """'claude which is already open !' -> 'claude' (said to JARVIS 2026-11-20; the whole sentence was taken as the name)."""
    name = re.sub(r"^(?:the|my)\s+", "", raw.strip(), flags=re.I)
    name = _TRAILING.sub("", name)
    return name.strip(" \t!.?,;:'\"").strip()


_START_APPS: dict = {"at": 0.0, "apps": []}


def _start_apps() -> list[dict]:
    """Windows: every app in the Start menu, including Store apps that have no .exe on PATH or Start-menu shortcut
    (Claude, Notepad, WhatsApp...), as [{"name", "appid"}]. Cached for 10 minutes (the lookup takes ~1.6 s)."""
    if platform.system() != "Windows":
        return []
    if time.time() - _START_APPS["at"] < 600:
        return _START_APPS["apps"]
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
                             capture_output=True, text=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        import json

        data = json.loads(out or "[]")
        apps = [{"name": a["Name"], "appid": a["AppID"]} for a in (data if isinstance(data, list) else [data]) if a.get("Name") and a.get("AppID")]
    except Exception:  # noqa: BLE001 - fall back to the other lookups
        apps = []
    _START_APPS.update(at=time.time(), apps=apps)
    return apps


def _resolve_app(name: str) -> list[str]:
    name = clean_app_name(name)
    if not name:
        raise SecurityError("No application name given")
    for app in _desktop_apps():
        if app["name"].lower() == name.lower() or name.lower() in app["name"].lower():
            if platform.system() == "Darwin":
                return ["open", app["exec"]]
            if platform.system() == "Windows":
                return ["cmd", "/c", "start", "", app["exec"]]
            # strip desktop-entry field codes (%U, %f...)
            return [tok for tok in shlex.split(app["exec"]) if not tok.startswith("%")]
    apps = _start_apps()
    for test in (lambda n: n == name.lower(), lambda n: n.startswith(name.lower()), lambda n: name.lower() in n):
        hit = next((a for a in apps if test(a["name"].lower())), None)
        if hit:
            return ["explorer.exe", f"shell:AppsFolder\\{hit['appid']}"]
    exe = shutil.which(name)
    if exe:
        return [exe]
    raise SecurityError(f"No installed application matches '{name}'")


def _open_window_of(name: str) -> dict | None:
    """An already-open window that belongs to app `name`: its title is the name, starts with it, or ends with
    '- Name' (e.g. 'notes.txt - Notepad'). A browser tab merely mentioning the name does not count."""
    if platform.system() != "Windows":
        return None
    try:
        from .desktop import _windows
    except Exception:  # noqa: BLE001
        return None
    q = clean_app_name(name).lower()
    if not q:
        return None
    for w in sorted(_windows(), key=lambda w: len(w["title"])):
        t = w["title"].lower().strip()
        if t == q or t.startswith(q + " ") or t.endswith(("- " + q, "— " + q)) or (q == "chrome" and t.endswith("- google chrome")):
            return w
    return None


def open_application(ctx: ToolContext, name: str, target: str = "") -> dict:
    if not target:  # already open: bring it to the front instead of starting a second copy
        win = _open_window_of(name)
        if win:
            from .desktop import focus_window

            return {"opened": clean_app_name(name), "already_open": True, **focus_window(ctx, win["title"])}
    cmd = _resolve_app(name)
    if target:
        cmd.append(str(ctx.app.guard.resolve(target)))
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return {"opened": clean_app_name(name), "launched": cmd, "pid": proc.pid}


def normalize_url(url: str) -> str:
    url = url.strip().strip("'\"")
    if re.match(r"^(javascript|data|vbscript|file|about|chrome|edge|ms-[\w-]+):", url, re.I):
        raise SecurityError("Only web addresses (http/https) can be opened in the browser")
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        url = "https://" + url
    from urllib.parse import urlparse

    u = urlparse(url)
    try:
        u.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError as e:
        raise SecurityError("Not a valid web address") from e
    if u.scheme not in ("http", "https") or not u.hostname or " " in u.netloc or "." not in u.hostname and u.hostname != "localhost":
        raise SecurityError("Only web addresses (http/https) can be opened in the browser")
    return u.geturl()


# Well-known sites by the name people say ("open youtube in chrome"); anything else needs a real address.
SITES = {"youtube": "youtube.com", "youtube music": "music.youtube.com", "gmail": "mail.google.com", "google": "google.com",
         "google drive": "drive.google.com", "drive": "drive.google.com", "google docs": "docs.google.com",
         "google calendar": "calendar.google.com", "google maps": "maps.google.com", "maps": "maps.google.com",
         "whatsapp web": "web.whatsapp.com", "github": "github.com", "chatgpt": "chatgpt.com", "claude": "claude.ai",
         "gemini": "gemini.google.com", "linkedin": "linkedin.com", "instagram": "instagram.com", "facebook": "facebook.com",
         "twitter": "x.com", "netflix": "netflix.com", "amazon": "amazon.in", "flipkart": "flipkart.com",
         "wikipedia": "wikipedia.org", "reddit": "reddit.com", "stack overflow": "stackoverflow.com", "outlook": "outlook.live.com",
         "vercel": "vercel.com", "supabase": "supabase.com", "figma": "figma.com", "canva": "canva.com", "notion": "notion.so"}
# browser -> (folder under Program Files / LocalAppData, exe, profile data folder under LocalAppData, display name)
BROWSERS = {"chrome": (r"Google\Chrome\Application", "chrome.exe", r"Google\Chrome\User Data", "Chrome"),
            "edge": (r"Microsoft\Edge\Application", "msedge.exe", r"Microsoft\Edge\User Data", "Edge")}


def browser_name(value: str) -> str:
    v = (value or "").lower()
    return "chrome" if "chrome" in v else "edge" if "edge" in v else ""


def browser_profile(browser: str) -> tuple[str | None, str, str]:
    """(exe, profile folder, profile name) of an installed browser: the profile the owner used last, so a site opens
    signed in to their own account. (None, "", "") when the browser is not installed (or not on Windows)."""
    import json

    spec = BROWSERS.get(browser)
    if not spec or platform.system() != "Windows":
        return None, "", ""
    folder, exe_name, data, _label = spec
    exe = None
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                 os.environ.get("LOCALAPPDATA", "")):
        p = Path(base) / folder / exe_name
        if base and p.exists():
            exe = str(p)
            break
    if not exe:
        return None, "", ""
    profile, name = "Default", ""
    try:
        state = json.loads((Path(os.environ.get("LOCALAPPDATA", "")) / data / "Local State").read_text(encoding="utf-8"))
        profile = state.get("profile", {}).get("last_used") or "Default"
        name = state.get("profile", {}).get("info_cache", {}).get(profile, {}).get("name", "")
    except (OSError, ValueError):
        pass
    return exe, profile, name


def site_url(url: str) -> str:
    """'youtube' -> youtube.com; anything with a dot or a scheme is left as it is."""
    key = re.sub(r"\s+", " ", url.strip().lower().removesuffix(" website").removesuffix(" site"))
    return SITES.get(key, url)


def open_url(ctx: ToolContext, url: str, browser: str = "") -> dict:
    """In the user's own browser, where they are signed in (JARVIS's automated browser is a separate, signed-out
    profile - "open google.com in my account" went there on 2026-11-20). With a browser named ("in chrome"), that
    browser's last-used profile - the owner's own account - instead of the default browser."""
    target = normalize_url(site_url(url))
    host = (re.match(r"https?://([^/:]+)", target) or [None, ""])[1]
    if host in ("127.0.0.1", "localhost", "::1") and f":{ctx.app.settings.port}" in target:
        raise SecurityError("JARVIS will not open its own control interface")
    which = browser_name(browser)
    if which:
        exe, profile, name = browser_profile(which)
        if exe:
            subprocess.Popen([exe, f"--profile-directory={profile}", target], stdout=subprocess.DEVNULL,  # noqa: S603
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return {"opened": target, "browser": BROWSERS[which][3], "profile": name or profile}
    if platform.system() == "Windows":
        os.startfile(target)  # noqa: S606 - the default browser
    else:
        import webbrowser

        webbrowser.open(target)
    out = {"opened": target}
    if which:
        out["note"] = f"{BROWSERS[which][3]} is not installed, so it opened in your default browser"
    return out


def _open_url_preview(a: dict) -> str:
    target = normalize_url(site_url(a["url"]))
    which = browser_name(a.get("browser", ""))
    if which:
        exe, profile, name = browser_profile(which)
        if exe:
            return f"Open {target} in {BROWSERS[which][3]} (your profile {name or profile})"
    return f"Open {target} in your browser"


SCRIPT_LANGUAGES = {"powershell": ".ps1", "python": ".py"}


def _script_refusal(ctx: ToolContext, code: str) -> str:
    """Why a script must not run, or "". Scripts run as the user, so PathGuard cannot follow them; this at least keeps
    them off the folders the user blocked and off JARVIS's own data (its approvals, settings, tokens)."""
    low = code.lower().replace("/", "\\")
    for p in [*ctx.app.guard.blocked, ctx.app.settings.data_dir]:
        if str(p).lower().rstrip("\\") in low or (p == ctx.app.settings.data_dir and ".jarvis\\" in low):
            return f"The script touches {p}, which JARVIS scripts may not use"
    return ""


def run_script(ctx: ToolContext, code: str, language: str = "powershell", timeout_s: int = 60) -> dict:
    """The general tool for small jobs no other tool covers (change a setting, a colour, convert a file...). The script
    is saved under JARVIS's data folder, runs as the user with a time limit, and its output comes back so the model can
    see whether it worked. Always shown to the user first; never approvable for a whole task."""
    why = _script_refusal(ctx, code)
    if why:
        raise SecurityError(why)
    ext = SCRIPT_LANGUAGES.get(language)
    if not ext:
        raise ValueError("language must be powershell or python")
    folder = ctx.app.settings.data_dir / "scripts"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (time.strftime("%Y%m%d-%H%M%S") + ext)
    path.write_text(code, encoding="utf-8")
    cmd = (["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)] if ext == ".ps1"
           else [sys.executable, str(path)])
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ctx.app.settings.allowed_roots[0]),
                           timeout=min(max(timeout_s, 5), 300), creationflags=0x08000000 if sys.platform == "win32" else 0)
    except subprocess.TimeoutExpired:
        return {"ok": False, "exit_code": None, "output": f"Stopped after {timeout_s} s (time limit).", "script": str(path)}
    out = (p.stdout + ("\n" + p.stderr if p.stderr.strip() else "")).strip()
    return {"ok": p.returncode == 0, "exit_code": p.returncode, "output": out[-3000:] or "(no output)", "script": str(path)}


def _script_preview(a: dict) -> str:
    return f"RUN {a.get('language', 'powershell').upper()} SCRIPT\n\n{a['code'][:3000]}"


def running_projects(ctx: ToolContext) -> dict:
    from ..workspace import describe

    snap = ctx.app.workspace.snapshot()
    return {**snap, "summary": describe(snap)}


def register(reg: ToolRegistry) -> None:
    reg.register(Tool("running_projects", "Which of the user's projects have AI agents (Claude Code, Codex, Gemini CLI, Antigravity...) "
                      "running right now, how many per project, and which are working or idle.", {}, running_projects))
    reg.register(Tool("system_stats", "Current CPU, memory, swap, disk, load, uptime, the heaviest processes and a health assessment. Use for any question about computer performance.", {}, system_stats, retry_safe=True))
    reg.register(Tool("list_processes", "List running processes sorted by cpu or memory.", {
        "sort_by": {"type": "string", "enum": ["cpu", "memory"]}, "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        "name_filter": {"type": "string", "description": "Only processes whose name/command contains this"}}, list_processes, retry_safe=True))
    reg.register(Tool("disk_usage", "Disk partitions and free space. With `path`, also the largest entries inside that folder.", {"path": {"type": "string"}}, disk_usage, timeout=40, retry_safe=True))
    reg.register(Tool("list_installed_apps", "Installed desktop applications and developer tools on PATH.", {"name_filter": {"type": "string"}}, list_installed_apps))
    reg.register(Tool("dev_environment", "Detect installed toolchains/editors and find software projects under a folder.", {"projects_root": {"type": "string"}}, dev_environment))
    reg.register(Tool("open_application", "Launch an installed application, optionally with a file/folder to open.", {
        "name": {"type": "string"}, "target": {"type": "string", "description": "File or folder to open with it"}}, open_application, required=["name"],
        level=Level.CONFIRM, trust_eligible=True, preview=_open_preview))
    reg.register(Tool("open_url", "Open a website in the user's own web browser, where they are signed in (e.g. google.com, youtube.com). "
                      "Set browser to chrome or edge when the user names one.",
                      {"url": {"type": "string"}, "browser": {"type": "string", "enum": ["", "chrome", "edge"]}}, open_url, required=["url"],
                      level=Level.CONFIRM, trust_eligible=True, preview=_open_url_preview))
    script = Tool("run_script", "Do a small job on this computer that no other tool covers (change a setting, colour or theme, "
                  "convert a file...) with a short PowerShell (default) or Python script. Its output comes back.",
                  {"code": {"type": "string"}, "language": {"type": "string", "enum": ["powershell", "python"]},
                   "timeout_s": {"type": "integer", "minimum": 5, "maximum": 300}},
                  run_script, required=["code"], level=Level.CONFIRM, timeout=320, preview=_script_preview, untrusted_output=True)
    script.grantable = False  # code runs as the user: every script is shown and needs its own "yes"
    reg.register(script)


def _open_preview(a: dict) -> str:
    if not a.get("target"):
        win = _open_window_of(a["name"])
        if win:
            return f"Switch to {win['title']} (already open)"
    return f"Open {clean_app_name(a['name'])}: {' '.join(_resolve_app(a['name']))} {a.get('target', '')}".strip()
