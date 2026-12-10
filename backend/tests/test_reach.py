"""Open sites in the owner's own browser profile, WhatsApp through the control plane's gateway, and the project report
(2026-11-28: "open youtube in chrome then it should go into my account", "send whatsapp messages", "tell me about current
projects - what I did last, the progress, at what level")."""
import json
import subprocess
from pathlib import Path

import pytest

from conftest import run
from jarvis.llm.offline import Env, match_rules
from jarvis.tools import projects, system, whatsapp

ENV = Env(Path("/home/u"), lambda: "/proj", lambda: [])


def test_named_browser_uses_the_last_used_profile(monkeypatch, tmp_path):
    local = tmp_path / "local"
    (local / "Google" / "Chrome" / "Application").mkdir(parents=True)
    (local / "Google" / "Chrome" / "Application" / "chrome.exe").write_text("")
    (local / "Google" / "Chrome" / "User Data").mkdir(parents=True)
    (local / "Google" / "Chrome" / "User Data" / "Local State").write_text(json.dumps(
        {"profile": {"last_used": "Profile 3", "info_cache": {"Profile 3": {"name": "haaroon"}}}}))
    monkeypatch.setattr(system.platform, "system", lambda: "Windows")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "none"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "none"))
    launched = []
    monkeypatch.setattr(system.subprocess, "Popen", lambda cmd, **kw: launched.append(cmd))

    class Ctx:
        class app:
            class settings:
                port = 8765

    out = system.open_url(Ctx(), "youtube", "chrome")
    assert out == {"opened": "https://youtube.com", "browser": "Chrome", "profile": "haaroon"}
    assert launched[0][1:] == ["--profile-directory=Profile 3", "https://youtube.com"]
    assert "Chrome (your profile haaroon)" in system._open_url_preview({"url": "gmail", "browser": "chrome"})
    with pytest.raises(Exception):
        system.open_url(Ctx(), "javascript:alert(1)", "chrome")  # still only http(s)


def test_whatsapp_send_always_asks_and_never_for_the_task(jarvis):
    tool = jarvis.tools.get("whatsapp_send")
    assert tool.level.name == "CONFIRM" and tool.grantable is False and tool.trust_eligible is False


def test_whatsapp_picks_exactly_one_contact():
    rows = [{"id": "1@c.us", "name": "Ravi Kumar"}, {"id": "2@c.us", "name": "Ravi Shankar"}, {"id": "3@c.us", "name": "Amma"}]
    assert whatsapp.pick("amma", [rows[2]])[0]["id"] == "3@c.us"
    assert whatsapp.pick("Ravi Kumar", rows[:2])[0]["id"] == "1@c.us"
    target, why = whatsapp.pick("Ravi", rows[:2])
    assert target is None and "Ravi Kumar" in why and "Ravi Shankar" in why
    assert whatsapp.pick("nobody", [])[0] is None


def test_whatsapp_preview_shows_the_exact_contact_and_text(monkeypatch):
    monkeypatch.setattr(whatsapp, "find_contacts", lambda q: [{"id": "3@c.us", "name": "Amma"}])
    assert whatsapp._send_preview({"contact": "amma", "message": "I'll be late"}) == "SEND WHATSAPP MESSAGE\nTo: Amma\n\nI'll be late"
    monkeypatch.setattr(whatsapp, "find_contacts", lambda q: [{"id": "1", "name": "Ravi Kumar"}, {"id": "2", "name": "Ravi Shankar"}])
    assert whatsapp._send_preview({"contact": "Ravi", "message": "x"}).startswith("WILL NOT SEND")


def test_whatsapp_without_the_gateway_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(whatsapp, "TOKEN_FILE", str(tmp_path / "missing.token"))
    assert whatsapp._send_preview({"contact": "amma", "message": "hi"}).startswith("NOT READY")


def test_whatsapp_send_is_queued_not_sent(jarvis, monkeypatch):
    sent = []
    monkeypatch.setattr(whatsapp, "find_contacts", lambda q: [{"id": "3@c.us", "name": "Amma"}])
    monkeypatch.setattr(whatsapp, "_call", lambda *a, **k: sent.append(a) or {"to": "Amma"})
    r = run(jarvis.chat("send a whatsapp message to Amma saying I'll be late"))
    assert not [c for c in sent if c[0] == "POST"]  # nothing goes out before "yes"
    assert r["pending_approvals"]  # waiting for the owner, with the exact contact and text in the preview


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "Automation and Agents" / "Demo"
    repo.mkdir(parents=True)
    git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, check=True)  # noqa: E731
    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (repo / "a.txt").write_text("1")
    git("add", ".")
    git("commit", "-q", "-m", "Add the first screen")
    (repo / "b.txt").write_text("2")
    (repo / ".planning").mkdir()
    (repo / ".planning" / "ROADMAP.md").write_text("- [x] login\n- [x] dashboard\n- [ ] export\n- [ ] billing\n")
    return repo


def test_project_report_from_git_plan_and_sessions(jarvis, monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    monkeypatch.setattr(projects, "_control_plane", lambda: {
        "projects": [{"name": "Demo", "path": str(repo)}],
        "activity": {"confirmed": [{"app": "Claude Code", "project": "Demo", "updatedAt": "2026-11-28T10:00:00+00:00"}], "idle": [], "attention": []}})
    monkeypatch.setattr(jarvis.workspace, "_groups", lambda: {})
    monkeypatch.setattr(jarvis.guard, "resolve", lambda p: Path(p))
    out = projects.project_report(type("C", (), {"app": jarvis})(), "")
    p = out["projects"][0]
    assert p["name"] == "Demo" and p["now"][0].startswith("Claude Code working")
    assert p["last_commits"][0]["what"] == "Add the first screen"
    assert p["uncommitted"] == 2  # b.txt and .planning/
    assert p["progress"] == ".planning/ROADMAP.md: 2 of 4 done (50%)"
    assert "Add the first screen" in out["summary"] and "50%" in out["summary"]


def test_project_report_never_reads_outside_the_allowed_roots(jarvis, monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    monkeypatch.setattr(projects, "_control_plane", lambda: {"projects": [{"name": "Demo", "path": str(repo)}],
                                                             "activity": {"confirmed": [{"app": "Codex", "project": "Demo", "updatedAt": ""}]}})
    monkeypatch.setattr(jarvis.workspace, "_groups", lambda: {})
    out = projects.project_report(type("C", (), {"app": jarvis})(), "")
    assert "last_commits" not in out["projects"][0]  # tmp_path is outside the test JARVIS's roots: no git, no files


@pytest.mark.parametrize("phrase,tool", [("open youtube in chrome", "open_url"), ("tell me about current projects", "project_report"),
                                         ("whatsapp Ravi, I'm on my way", "whatsapp_send")])
def test_routes(phrase, tool):
    assert match_rules(phrase, ENV)[1][0] == tool


def test_open_a_site_inside_google_on_my_account():
    """2026-12-07: "open instagram inside google on my account" - google = Chrome, the owner's signed-in profile."""
    assert match_rules("open instagram inside google on my account", ENV)[1] == ("open_url", {"url": "instagram", "browser": "chrome"})
    assert match_rules("open instagram", ENV)[1] == ("open_url", {"url": "instagram"})
    assert match_rules("change the colour", ENV) is None  # an open-ended job goes to the model, which has run_script


@pytest.mark.parametrize("phrase", ["open instagram inside google on my account", "open youtube.com", "open claude website"])
def test_site_requests_reach_open_url_in_a_real_turn(jarvis, phrase):
    """Live 2026-12-08: the site rules were routed to the computer agent, which does not hold open_url, so the turn
    answered "could not map this request". The orchestrator owns open_url; the turn must queue it for approval."""
    r = run(jarvis.chat(phrase, "c-site"))
    pending = [a for a in jarvis.db.query("SELECT tool FROM approvals WHERE status='pending'")]
    assert r.get("pending_approvals") and pending and pending[-1]["tool"] == "open_url", r["text"]


def test_run_script_runs_and_reports(jarvis):
    ctx = type("C", (), {"app": jarvis})()
    out = system.run_script(ctx, "print(6 * 7)", "python")
    assert out["ok"] and out["output"] == "42" and out["script"].endswith(".py")
    bad = system.run_script(ctx, "raise SystemExit('nope')", "python")
    assert not bad["ok"] and "nope" in bad["output"]  # the error comes back so the model can fix the script


def test_run_script_always_asks_and_stays_off_jarvis_data(jarvis):
    tool = jarvis.tools.get("run_script")
    assert tool.level.name == "CONFIRM" and tool.grantable is False and not tool.trust_eligible
    assert "print(1)" in system._script_preview({"code": "print(1)", "language": "python"})
    ctx = type("C", (), {"app": jarvis})()
    with pytest.raises(Exception):  # scripts may not edit JARVIS's own approvals, settings or tokens
        system.run_script(ctx, f"open(r'{jarvis.settings.data_dir / 'jarvis.db'}', 'w')", "python")
    with pytest.raises(Exception):
        system.run_script(ctx, "Remove-Item $env:USERPROFILE\\.jarvis\\api_token")
    assert "run_script" in __import__("jarvis.agents", fromlist=["FLAT_CORE"]).FLAT_CORE


def test_windows_settings_are_exact_steps():
    """2026-12-07: the 4B model's own scripts set wrong keys for "accent colour" and "dark mode"; these are the real ones."""
    from jarvis.tools import desktop

    dark = desktop.windows_setting_plan("dark_mode")
    assert ("reg", desktop.PERSONALIZE, "AppsUseLightTheme", "dword", 0) in dark
    assert ("reg", desktop.PERSONALIZE, "SystemUsesLightTheme", "dword", 0) in dark and dark[-1][0] == "broadcast"
    assert desktop.windows_setting_plan("light_mode")[0][-1] == 1
    accent = {s[2]: s[4] for s in desktop.windows_setting_plan("accent_color", "green") if s[0] == "reg"}
    assert accent["AccentColor"] == 0xFF3E8910  # green #10893e as ABGR
    assert accent["ColorizationColor"] == 0xC410893E and accent["AutoColorization"] == "0"
    assert desktop.windows_setting_plan("accent_color", "#22AA55")[1][4] == 0xFF55AA22
    assert desktop.windows_setting_plan("wallpaper", "blue") == [("reg", r"Control Panel\Colors", "Background", "sz", "0 120 212"), ("wallpaper", "")]
    assert desktop.windows_setting_plan("wallpaper", r"C:\pics\sea.jpg") == [("wallpaper", r"C:\pics\sea.jpg")]
    with pytest.raises(ValueError):
        desktop.windows_setting_plan("accent_color", "sparkly")
    with pytest.raises(ValueError):
        desktop.windows_setting_plan("font_size", "12")


def test_windows_setting_asks_and_can_be_trusted(jarvis):
    tool = jarvis.tools.get("windows_setting")
    assert tool.level.name == "CONFIRM" and tool.trust_eligible  # bounded and undoable, unlike run_script
    assert tool.preview({"setting": "accent_color", "value": "green"}) == "Set the Windows accent colour to green"


@pytest.mark.parametrize("phrase,args", [
    ("switch to dark mode", {"setting": "dark_mode"}), ("Jarvis, turn on dark mode", {"setting": "dark_mode"}),
    ("turn off dark mode", {"setting": "light_mode"}), ("light mode please", {"setting": "light_mode"}),
    ("change the colour to green", {"setting": "accent_color", "value": "green"}),
    ("change my accent colour to #22aa55", {"setting": "accent_color", "value": "#22aa55"}),
    ("set my wallpaper to blue", {"setting": "wallpaper", "value": "blue"}),
    (r"change the wallpaper to C:\pics\sea.jpg", {"setting": "wallpaper", "value": r"C:\pics\sea.jpg"}),
])
def test_settings_routes(phrase, args):
    assert match_rules(phrase, ENV)[1] == ("windows_setting", args)


def test_settings_rules_leave_other_colour_requests_alone():
    hit = match_rules("change the colour of the text in my document to red", ENV)
    assert not hit or hit[1][0] != "windows_setting"
    assert match_rules("change the colour", ENV) is None  # no colour named: the model asks or decides
