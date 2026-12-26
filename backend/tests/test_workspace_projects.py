"""Running projects (workspace.py): which projects have AI agents working on them - for the icon's hover and the
running_projects tool. Process data is faked here; a live scan on the owner's laptop found Claude Code in EDIT2, Jarvis
and linkedin, Antigravity in forge-ai and Gemini CLI in the home folder (2026-11-27)."""
import gc
from pathlib import Path

import pytest

from conftest import run
from jarvis.llm.offline import Env, match_rules
from jarvis.workspace import Agent, WorkspaceWatcher, classify, describe, pick_folder, project_for

DESKTOP_CLAUDE = r"C:\Program Files\WindowsApps\Claude_6.28899.6.0_x64__pzs8sxrjxfjjc\app\Claude.exe"
SESSION_CLAUDE = r"C:\Users\GOD\AppData\Roaming\Claude\claude-code\2.1.330\9424831ad51c\claude.exe"


@pytest.fixture(autouse=True)
def _free_tk_here():
    """Tk objects freed by a garbage collection on another thread (the API test's server) abort the whole run."""
    yield
    gc.collect()


@pytest.mark.parametrize("name,exe,cmd,kind", [
    ("claude.exe", SESSION_CLAUDE, f"{SESSION_CLAUDE} --output-format stream-json --verbose", "Claude Code"),  # a desktop-app session
    ("claude.exe", r"C:\Users\GOD\.local\bin\claude.exe", "claude", "Claude Code"),  # the terminal CLI
    ("claude.exe", DESKTOP_CLAUDE, f"{DESKTOP_CLAUDE} --type=renderer --user-data-dir=x", None),  # the app window
    ("claude.exe", DESKTOP_CLAUDE, DESKTOP_CLAUDE, None),
    ("codex.exe", r"C:\Program Files\WindowsApps\OpenAI.Codex\app\resources\codex.exe", "codex.exe sandbox -c x", "Codex"),
    ("codex.exe", r"C:\Program Files\WindowsApps\OpenAI.Codex\app\resources\codex.exe", "codex.exe -c a app-server --analytics", None),
    ("node.exe", r"C:\node\node.exe", r"node C:\x\node_modules\@google\gemini-cli\dist\index.js", "Gemini CLI"),
    ("node.exe", r"C:\node\node.exe", r"node C:\x\node_modules\@anthropic-ai\claude-code\cli.js", "Claude Code"),
    ("node.exe", r"C:\node\node.exe", r"node C:\proj\node_modules\.bin\vite.js --port 5173", None),  # a dev server is not an AI
    ("language_server.exe", r"C:\Users\GOD\AppData\Local\Programs\Antigravity\resources\language_server.exe", "", "Antigravity"),
    ("python.exe", r"C:\Python313\python.exe", "python -m aider --model x", "Aider"),
    ("python.exe", r"C:\Python313\python.exe", "python -m jarvis.desktop_app", None),
])
def test_agents_are_recognised_and_app_windows_are_not(name, exe, cmd, kind):
    assert classify(name, exe, cmd) == kind


def test_the_folder_comes_from_where_the_agent_works():
    # a Claude CLI started in the department folder whose shell works inside EDIT2 is counted for EDIT2
    assert pick_folder(r"D:\spideyy\Automation and Agents", [r"D:\spideyy\Automation and Agents\EDIT2\apps\web\src", r"C:\WINDOWS\system32"]) \
        == r"D:\spideyy\Automation and Agents\EDIT2\apps\web\src"
    # an agent server whose own folder says nothing: its child's project folder
    assert pick_folder(r"C:\Users\GOD\AppData\Local\Programs\Antigravity", [r"D:\code\forge-ai\services\local-agent", r"C:\Users\GOD\.gemini\config\plugins\x"]) \
        == r"D:\code\forge-ai\services\local-agent"
    assert pick_folder(r"C:\WINDOWS\system32", []) == ""


def test_projects_are_named_by_department_repository_or_task():
    roots, home = [r"C:\Users\GOD", r"D:\spideyy"], r"C:\Users\GOD"
    assert project_for(r"D:\spideyy\Automation and Agents\EDIT2\apps\web\src", roots, home)[:2] == ("EDIT2", "Automation and Agents")
    assert project_for(r"D:\spideyy\Marketing Content\linkedin", roots, home)[:2] == ("linkedin", "Marketing Content")
    assert project_for(r"C:\Users\GOD", roots, home)[:2] == ("Home folder", "")
    assert project_for(r"C:\Users\GOD\Documents\Codex\2026-11-25\fix-login-page", roots, home)[:2] == ("fix-login-page", "Codex task")
    repo = lambda f: r"D:\HAAROON_FILES\VIBE-CODING\forge-ai" if "forge-ai" in f else ""  # noqa: E731
    assert project_for(r"D:\HAAROON_FILES\VIBE-CODING\forge-ai\services\local-agent", roots, home, repo=repo)[:2] == ("forge-ai", "VIBE-CODING")
    assert project_for("", roots, home)[0] == "No folder"


def _watcher(agents, private=lambda p: False, extra=lambda: []):
    w = WorkspaceWatcher(roots=[r"C:\Users\GOD", r"D:\spideyy"], home=r"C:\Users\GOD", is_private=private, extra=extra)
    w._latest = {"agents": agents, "at": 1.0}
    return w


def test_the_snapshot_counts_projects_and_working_ais():
    snap = _watcher([Agent("Claude Code", 1, r"D:\spideyy\Automation and Agents\Jarvis\backend", True),
                     Agent("Codex", 2, r"D:\spideyy\Automation and Agents\Jarvis", False),
                     Agent("Claude Code", 3, r"D:\spideyy\Automation and Agents\EDIT2", True),
                     Agent("Gemini CLI", 4, r"C:\Users\GOD", False)]).snapshot()
    assert (snap["projects_count"], snap["agents"], snap["working"]) == (3, 4, 2)
    jarvis = next(g for g in snap["projects"] if g["name"] == "Jarvis")
    assert jarvis["total"] == 2 and jarvis["working"] == 1 and {a["kind"] for a in jarvis["agents"]} == {"Claude Code", "Codex"}
    assert snap["projects"][-1]["name"] == "Home folder"  # idle projects sort last
    text = describe(snap)
    assert text.startswith("4 AI agents on 3 projects, 2 working right now.") and "- Home folder: Gemini CLI, idle" in text


def test_blocked_folders_are_never_named_and_jarvis_counts_its_own_agents():
    snap = _watcher([Agent("Claude Code", 1, r"D:\spideyy\.account\secret-project", True)], private=lambda p: ".account" in p,
                    extra=lambda: [{"name": "JARVIS", "kind": "JARVIS assistant"}]).snapshot()
    names = [g["name"] for g in snap["projects"]]
    assert "private folder" in names and not any("secret" in n or ".account" in n for n in names)
    assert "JARVIS" in names and snap["agents"] == 2
    assert describe(_watcher([]).snapshot()) == "No AI agents are running on your projects right now."


@pytest.mark.parametrize("phrase", ["what projects are running", "which projects are my agents working on", "how many AIs are working",
                                    "what are my agents doing", "is claude working", "show running projects"])
def test_asking_about_projects_routes_to_the_tool(phrase):
    hit = match_rules(phrase, Env(Path("/home/u"), lambda: "", lambda: []))
    assert hit and hit[1][0] == "running_projects", phrase


@pytest.mark.parametrize("phrase,tool", [("what's running", "list_processes"), ("run the tests", "run_tests"), ("open notepad", "open_application")])
def test_other_requests_are_not_taken(phrase, tool):
    hit = match_rules(phrase, Env(Path("/home/u"), lambda: "", lambda: []))
    assert hit and hit[1][0] == tool


def test_the_tool_answers_instantly_from_the_scan(jarvis):
    jarvis.workspace._latest = {"agents": [Agent("Claude Code", 1, r"D:\spideyy\Automation and Agents\EDIT2", True)], "at": 1.0}
    assert "running_projects" not in jarvis.NOT_FAST  # with a model configured it still answers on the fast path
    r = run(jarvis.chat("what projects are running"))
    assert r["provider"] == "offline" and "EDIT2" in r["text"] and "1 working" in r["text"]


def test_the_icon_gets_the_projects(jarvis):
    from fastapi.testclient import TestClient

    from jarvis.api import create_app

    jarvis.workspace._latest = {"agents": [Agent("Codex", 9, r"D:\spideyy\Automation and Agents\Jarvis", False)], "at": 1.0}
    h = {"Authorization": f"Bearer {jarvis.settings.api_token()}"}
    with TestClient(create_app(jarvis)) as c:
        assert jarvis.workspace._thread is None  # only the desktop app scans the real machine (settings.watch_agents)
        proj = c.get("/api/overlay", headers=h).json()["projects"]
        assert proj["projects"][0]["name"] == "Jarvis" and proj["working"] == 0
        assert c.get("/api/projects", headers=h).json()["agents"] == 1


def test_the_hover_panel_lists_projects_with_a_dot_per_ai():
    tk = pytest.importorskip("tkinter")
    from jarvis.overlay import PROJECT_ROWS, Overlay

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    o = Overlay.__new__(Overlay)  # only the panel - no icon window, no polling
    o.root, o._texts, o.pinned, o.history_open, o.data = root, {}, False, False, None
    try:
        o._build_panel()
        snap = _watcher([Agent("Claude Code", 1, r"D:\spideyy\Automation and Agents\Jarvis", True),
                         Agent("Claude Code", 2, r"D:\spideyy\Automation and Agents\Jarvis", False),
                         Agent("Codex", 3, r"D:\spideyy\Automation and Agents\EDIT2", False)]
                        + [Agent("Gemini CLI", 10 + i, rf"D:\spideyy\Research\p{i}", False) for i in range(4)]).snapshot()
        o._render_projects(snap)
        row, dot, name, kinds, pips = o.proj_rows[0]
        assert name.cget("text") == "Jarvis" and kinds.cget("text") == "2 Claude Code"
        jarvis = next(g for g in snap["projects"] if g["name"] == "Jarvis")
        assert row.project_key == jarvis["key"]  # a click opens this project's window
        assert dot.itemcget(dot.find_all()[0], "fill") == jarvis["color"]  # the row wears the project's colour
        assert len(pips.find_all()) == 2  # one dot per AI
        assert {o.proj_rows[i][1].itemcget(o.proj_rows[i][1].find_all()[0], "fill") for i in range(3)} == \
            {g["color"] for g in snap["projects"][:3]}  # different colours for different projects
        assert o.proj_more.cget("text") == f"{snap['projects_count'] - PROJECT_ROWS} more project" + ("s" if snap["projects_count"] - PROJECT_ROWS > 1 else "")
        o._render_projects(_watcher([]).snapshot())
        assert o.proj_empty.winfo_manager() and not o.proj_rows[0][0].winfo_manager()
    finally:
        root.destroy()


def test_spideyy_acts_out_the_state_and_takes_clicks():
    from jarvis.orb import ACTS, FACE_S, FPS, SIZE, OrbState, act, frames, render, resting

    for clip in FPS:
        assert len(frames(clip)) >= 20, clip  # every clip ships with the package
    seen = {s: render(OrbState(state=s, t=1.0)).tobytes() for s in ("waiting", *ACTS, "offline")}
    assert len(set(seen.values())) == 1 + len(set(ACTS.values())) + 1  # one look per act, and grey when off
    img = render(OrbState(state="waiting", t=1.0))
    assert all(img.getpixel((x, y))[3] > 0 for x in range(24, 41, 8) for y in range(12, 45, 8))  # no click falls through
    assert [resting(t)[0] for t in (0, FACE_S - 0.1, FACE_S + 0.1, FACE_S + 1.1, FACE_S + 7.5)] == ["face", "face", "grow", "idle", "grow"]
    assert resting(FACE_S + 0.05)[1] < resting(FACE_S + 0.9)[1] and resting(FACE_S + 7.5)[1] > resting(FACE_S + 8.3)[1]  # out, then back in
    assert img.size == (SIZE, SIZE) and img.getpixel((0, 0))[3] == 0
    assert act(OrbState(hover=True)) == "hover" and act(OrbState(state="thinking", hover=True)) == "think"
    assert act(OrbState(state="thinking", approval=True)) == "alert"  # needing a yes comes first
    assert render(OrbState(state="thinking", t=1.0)).tobytes() != render(OrbState(state="thinking", t=1.2)).tobytes()
    quiet, loud = (render(OrbState(state="listening", t=1.0, level=v)).getpixel((40, SIZE - 4)) for v in (0.0, 1.0))
    assert quiet[2] > quiet[0] and loud[0] > 180 and loud[1] < 90  # the red meter follows the microphone


def test_the_icon_cannot_be_left_off_screen_and_captions_say_what_is_happening():
    pytest.importorskip("tkinter")
    from jarvis.overlay import ORB, caption_for, keep_on_screen

    x, y = keep_on_screen(1330, 146, (0, 0, 1366, 728))  # the position found on the owner's laptop
    assert x + ORB - 4 <= 1366 and y == 146
    assert keep_on_screen(-500, 9000, (0, 0, 1366, 728)) == (-4, 728 - ORB)
    data = {"last": {"request": "open notepad", "reply": "Opening it."}}
    assert caption_for("thinking", data)[1] == "open notepad"
    assert caption_for("speaking", data)[1] == "Opening it."
    assert caption_for("waiting", data) == ("", "")


def test_each_project_keeps_its_own_colour():
    from jarvis.workspace import PROJECT_COLORS, assign_colors

    keys = [r"d:\spideyy\a\jarvis", r"d:\spideyy\a\edit2", r"d:\spideyy\s\alpha", r"c:\users\god"]
    first = assign_colors(keys)
    assert len(set(first.values())) == 4 and set(first.values()) <= set(PROJECT_COLORS)
    assert assign_colors(list(reversed(keys))) == first  # the scan order does not change colours
    assert "#22d3ee" not in PROJECT_COLORS  # JARVIS's own cyan is never a project's colour


def _hue_sat(hex_or_rgb):
    import colorsys

    rgb = tuple(int(hex_or_rgb[i:i + 2], 16) for i in (1, 3, 5)) if isinstance(hex_or_rgb, str) else hex_or_rgb
    h, _l, s = colorsys.rgb_to_hls(*(v / 255 for v in rgb))
    return h * 360, s


def test_project_colours_never_look_like_a_jarvis_state():
    """The owner: 'our colour choice is wrong somewhere'. Six of the ten project colours were exactly JARVIS's state
    colours (amber = approval, violet = thinking, green = listening...), so a project's arc read as a state. Now JARVIS
    is one cyan (motion shows the state), the alarms keep red and amber, and projects get the other hues."""
    from jarvis.orb import AMBER, COLORS
    from jarvis.overlay import COLORS as CARD_COLORS
    from jarvis.workspace import CORE_COLORS, PROJECT_COLORS, assign_colors

    live = {k: v for k, v in COLORS.items() if k not in ("error", "offline", "loading")}
    assert set(live.values()) == {COLORS["waiting"]}  # every working state is the same red
    assert CARD_COLORS["thinking"] == CARD_COLORS["idle"] == "#e21a26"  # the card follows the icon
    reserved = [COLORS["error"], AMBER]  # he acts out the state; only the alarms own a hue
    for c in PROJECT_COLORS:
        h, s = _hue_sat(c)
        assert s > 0.5, c  # a real colour, not a grey
        for r in reserved:
            rh, _ = _hue_sat(r)
            assert min(abs(h - rh), 360 - abs(h - rh)) >= 12, (c, r)  # never the hue of red or amber
    six = assign_colors([f"p{i}" for i in range(6)])
    assert set(six.values()) == set(PROJECT_COLORS[:CORE_COLORS])  # six projects get the six bold colours
    eight = assign_colors([f"p{i}" for i in range(8)])
    assert len(set(eight.values())) == 8


def test_long_project_names_no_longer_push_the_ai_dots_off_the_card():
    import tkinter as tk

    from jarvis.overlay import PANEL_W, Overlay

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    try:
        o = Overlay.__new__(Overlay)
        o.root, o._texts, o.data, o.outside_since = root, {}, {}, None
        o.pinned = o.history_open = False
        o._build_panel()
        o._render_projects({"projects": [{"key": "a", "name": "Automation and Agents", "color": "#a78bfa", "working": 1,
                                          "agents": [{"kind": "Claude Code", "busy": True}, {"kind": "Gemini CLI", "busy": False}]}]})
        o.panel.geometry(f"{PANEL_W}x300+-4000+0")
        o.panel.deiconify()
        o.panel.update()
        row, _dot, _name, _kinds, pips = o.proj_rows[0]
        assert pips.winfo_ismapped() and pips.winfo_width() >= 50  # full width, not squeezed
        assert row.winfo_x() + pips.winfo_x() + pips.winfo_width() <= PANEL_W  # inside the card
        kinds = o.proj_rows[0][3]
        assert kinds.cget("text").endswith("…")  # the AI names are shortened with '…', not cut off by the dots
        assert kinds.winfo_x() + kinds.winfo_reqwidth() <= pips.winfo_x()
    finally:
        root.destroy()


def test_the_dots_under_him_wear_the_project_colours():
    from jarvis.orb import SIZE, OrbState, render

    projects = (((245, 158, 11), 2, 1), ((167, 139, 250), 1, 0), ((52, 211, 153), 1, 1))
    img = render(OrbState(state="waiting", t=1.0, projects=projects))
    for k, (rgb, _total, _working) in enumerate(projects):
        px = img.getpixel((SIZE // 2 + (k - 1) * 8, SIZE - 4))
        assert all(abs(a - b) < 40 for a, b in zip(px[:3], rgb)), (k, px)
    # while he is busy the dots are gone
    assert render(OrbState(state="thinking", t=1.0, projects=projects)).tobytes() == render(OrbState(state="thinking", t=1.0)).tobytes()


def test_pause_stops_talking_and_keeps_the_rest_of_the_reply_silent(jarvis):
    said, events = [], []

    class FakeSpeaker:
        speaking = True

        def idle(self):
            return False

        def stop(self):
            said.append("STOP")

        def say(self, text, lang=None):
            said.append(text)
            return True

    jarvis.voice.speaker = FakeSpeaker()
    jarvis.voice.conversation = "c_1"
    q = jarvis.bus.subscribe()
    assert jarvis.voice.stop_speaking() is True
    assert said == ["STOP"] and "c_1" in jarvis.voice._hushed
    while not q.empty():
        events.append(q.get_nowait()["type"])
    assert "voice.stop" in events  # the window stops its own speech too


def test_the_icon_api_has_pause_sound_and_project_windows(jarvis):
    from fastapi.testclient import TestClient

    from jarvis.api import create_app

    h = {"Authorization": f"Bearer {jarvis.settings.api_token()}"}
    with TestClient(create_app(jarvis)) as c:
        assert c.post("/api/voice/stop", headers=h).json()["ok"] is True
        assert c.get("/api/overlay", headers=h).json()["sound"] is True
        c.put("/api/settings", json={"voice": {"speak_replies": False}}, headers=h)
        assert c.get("/api/overlay", headers=h).json()["sound"] is False  # the icon's sound button follows the setting
        jarvis.workspace._latest = {"agents": [Agent("Claude Code", 4242424, r"D:\spideyy\Automation and Agents\Jarvis", True)], "at": 1.0}
        key = c.get("/api/projects", headers=h).json()["projects"][0]["key"]
        r = c.get("/api/projects/window", params={"key": key}, headers=h).json()
        assert r["hwnd"] is None and r["folder"].endswith("Jarvis")  # no such process: the folder is the fallback
        assert c.get("/api/projects/window", params={"key": "nope"}, headers=h).json() == {"hwnd": None, "folder": ""}


def test_an_ai_without_a_readable_folder_is_named_after_itself():
    snap = _watcher([Agent("Codex", 5, "", False)]).snapshot()
    assert snap["projects"][0]["name"] == "Codex" and snap["projects"][0]["group"] == "no project folder"


def test_open_ai_app_windows_are_context_only(monkeypatch):
    import jarvis.workspace as workspace

    monkeypatch.setattr(workspace, "process_table", lambda: {
        1: ("ChatGPT.exe", 0), 2: ("Antigravity.exe", 0), 3: ("Claude.exe", 0), 4: ("notepad.exe", 0)})
    monkeypatch.setattr(workspace, "top_windows", lambda: {1: 1, 2: 2, 3: 3, 4: 4})
    watcher = WorkspaceWatcher(roots=[], home="")
    assert watcher.scan() == []  # opening an app never creates a false agent
    assert watcher.observation()["open_apps"] == ["Antigravity", "ChatGPT", "Claude"]
    assert watcher.observation()["agents"] == []


def test_the_observation_for_the_control_plane_is_metadata_only(tmp_path):
    """JARVIS publishes what it sees for the agent control plane (spideyy/agent-control-plane): kind, project, CPU use
    and which app's window - no window titles, folder paths, command lines or pids - and never HYATT company folders."""
    import json

    w = _watcher([Agent("Claude Code", 11, r"D:\spideyy\Automation and Agents\Jarvis", True, window_app="Claude"),
                  Agent("Codex", 12, r"D:\HYATT\distributor", True, window_app="ChatGPT"),
                  Agent("Gemini CLI", 13, r"D:\spideyy\.account\x", False),
                  Agent("Antigravity", 14, "", False)],
                 private=lambda p: ".account" in p)
    w._latest["at"] = 1764324000.0
    w._latest["open_apps"] = ["Antigravity", "ChatGPT"]
    obs = w.observation()
    assert obs["schema"] == 1 and obs["observer"] == "jarvis" and obs["generated_at"].startswith("2025-11-28")
    assert obs["capabilities"]["screen_text"] is False
    assert obs["open_apps"] == ["Antigravity", "ChatGPT"]
    kinds = {a["kind"]: a for a in obs["agents"]}
    assert set(kinds) == {"Claude Code", "Gemini CLI", "Antigravity"}  # the HYATT folder is left out
    assert kinds["Claude Code"] == {"kind": "Claude Code", "project": "Jarvis", "cpu_active": True, "window_app": "Claude", "window_visible": True}
    assert kinds["Gemini CLI"]["project"] == "private folder"
    assert kinds["Antigravity"]["project"] == "no project folder"
    text = json.dumps(obs)
    assert "spideyy" not in text.lower() and "hyatt" not in text.lower() and "pid" not in text  # no paths, no pids

    target = tmp_path / "observer" / "agents.json"
    w.publish(str(target))
    assert json.loads(target.read_text(encoding="utf-8")) == obs
    assert not list(target.parent.glob("*.tmp"))  # written atomically
