"""HTTP + WebSocket API. Bound to localhost; every /api and /ws request needs the per-install token
(sent as an HttpOnly SameSite=Strict cookie after /api/auth, or as a Bearer header)."""
from __future__ import annotations

import asyncio
import hmac
import httpx
import json
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, byok
from .agents import AGENTS, FANOUT
from .app import Jarvis
from .automation import daily_summary
from .knowledge import QueryEmbeddingCache, search_conversations
from .security import Level, SecurityError
from .tools import coding, everyday, files, research, system
from .tools.registry import ToolContext

COOKIE = "jarvis_token"
# User-switchable behaviours (all default on): what each does is described in the Settings screen.
BEHAVIOR = ("fast_path", "auto_continue", "auto_memory")
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class ChatIn(BaseModel):
    text: str
    conversation_id: str | None = None
    wait: bool = False
    source: str = "text"


class CapabilityInstallIn(BaseModel):
    name: str
    package: str
    version: str
    source: str
    reason: str
    permissions: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    risk: str = "medium"
    integrity_sha256: str


class CapabilityDecisionIn(BaseModel):
    approve: bool
    note: str = ""


class DecideIn(BaseModel):
    approve: bool
    scope: str = "once"  # "task": also approve this tool for the rest of this conversation's task (30 min)


class ProviderIn(BaseModel):
    key: str = ""
    base_url: str = ""


class ModelIn(BaseModel):
    model: str = ""


class ChoiceIn(BaseModel):
    mode: str | None = None
    first: str | None = None


class SettingsIn(BaseModel):
    trusted_tools: list[str] | None = None
    default_project: str | None = None
    voice: dict | None = None
    capabilities: dict | None = None
    behavior: dict | None = None
    proactive: dict | None = None


class IngestIn(BaseModel):
    path: str
    space: str = "general"


class SearchIn(BaseModel):
    query: str
    space: str | None = None
    limit: int = 6


class WorkflowIn(BaseModel):
    name: str
    description: str = ""
    schedule: dict
    steps: list[dict]


class DevTaskIn(BaseModel):
    title: str | None = None
    project: str = ""
    notes: str = ""
    status: str | None = None
    due_in_days: float = 0


class MemoryIn(BaseModel):
    content: str
    kind: str = "fact"


class MemoryProposalReviewIn(BaseModel):
    decision: str
    note: str = ""


class SharedMemoryProposalIn(BaseModel):
    content: str
    kind: str = "fact"
    scope: str = "global"
    project: str = ""
    confidence: float = 0.7
    tags: list[str] = Field(default_factory=list)
    evidence: dict = Field(default_factory=dict)


class SharedMemoryReviewIn(BaseModel):
    decision: str
    note: str = ""
    supersede_id: str = ""


class SharedMemorySearchIn(BaseModel):
    query: str
    project: str = ""
    agent: str = ""
    limit: int = 8


class AgentRegisterIn(BaseModel):
    id: str
    name: str
    kind: str = "general"
    projects: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)


class AgentContextIn(BaseModel):
    project: str
    query: str = ""
    limit: int = 8


class AgentKnowledgeSearchIn(BaseModel):
    project: str
    query: str
    limit: int = 6


class AgentMemoryProposalIn(BaseModel):
    content: str
    kind: str = "fact"
    scope: str = "project"
    project: str = ""
    confidence: float = 0.7
    tags: list[str] = Field(default_factory=list)
    evidence: dict = Field(default_factory=dict)
    task_id: str = ""


def create_app(jarvis: Jarvis | None = None) -> FastAPI:
    j = jarvis or Jarvis()
    token = j.settings.api_token()
    allowed_hosts = {"localhost", "127.0.0.1", "[::1]", "testserver", j.settings.host}
    background: set[asyncio.Task] = set()
    resuming_tasks: set[str] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await j.start()
        yield
        await j.stop()

    app = FastAPI(title="Spideyy", version=__version__, lifespan=lifespan)
    app.state.jarvis = j
    ctx = lambda: ToolContext(j, agent="user", actor="ui")  # noqa: E731

    def authorized(headers, cookies) -> bool:
        supplied = cookies.get(COOKIE) or headers.get("authorization", "").removeprefix("Bearer ").strip() or headers.get("x-jarvis-token", "")
        return bool(supplied) and hmac.compare_digest(supplied, token)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.headers.get("host", "").rsplit(":", 1)[0] if not request.headers.get("host", "").startswith("[") else request.headers.get("host", "").split("]")[0] + "]"
        if host not in allowed_hosts:  # DNS-rebinding defence
            return JSONResponse({"detail": "Unrecognised Host header"}, status_code=421)
        path = request.url.path
        control_plane_memory_path = "/api/integrations/control-plane/memory-search"
        if path.startswith("/api/") and path not in ("/api/auth", "/api/health", control_plane_memory_path) and not path.startswith("/api/agent/v1/") and not authorized(request.headers, request.cookies):
            return JSONResponse({"detail": "Missing or invalid Spideyy token. Open the link printed when Spideyy started."}, status_code=401)
        try:
            return await call_next(request)
        except SecurityError as e:
            return JSONResponse({"detail": f"Blocked by security policy: {e}"}, status_code=403)
        except (KeyError, FileNotFoundError) as e:
            return JSONResponse({"detail": f"Not found: {e}"}, status_code=404)
        except (ValueError, FileExistsError, NotADirectoryError) as e:
            return JSONResponse({"detail": str(e)}, status_code=400)

    # -- auth / status -----------------------------------------------------------
    @app.get("/api/health")
    async def health():
        return {"ok": True}

    @app.get("/api/auth")
    async def auth(token: str = "", next: str = "/"):
        if not hmac.compare_digest(token, j.settings.api_token()):
            raise HTTPException(401, "Invalid token")
        resp = RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/", status_code=303)
        resp.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=86400 * 365)
        return resp

    def status_payload() -> dict:
        return {"state": j.bus.assistant_state, "active_task": j.bus.active_task, "llm": j.provider_info(),
                "running_agents": list(j.agents.active.values()),
                "pending_approvals": j.db.one("SELECT COUNT(*) AS n FROM approvals WHERE status='pending'")["n"],
                "voice": {"stt": j.settings.stt_provider, "tts": j.settings.tts_provider, "wake_word": j.settings.wake_word, **j.db.get_setting("voice", {})},
                "perception": j.perception_sampler.status(),
                "model_warm": j.model_warm, "version": __version__, "time": time.time()}

    @app.get("/api/status")
    async def status():
        return status_payload()

    @app.post("/api/ui/listen")
    async def ui_listen():
        """The hotkey or tray: listen for one request now (no wake word). The offline listener takes it when it runs,
        otherwise the open JARVIS window's browser recogniser does."""
        if j.voice.listen_now():
            return {"ok": True, "local": True}
        j.bus.emit("ui.listen")
        return {"ok": True, "windows": len(j.bus._subscribers)}

    @app.post("/api/voice/listen")
    async def voice_listen():
        ok = j.voice.listen_now()
        return {"ok": ok, **({} if ok else {"reason": j.voice.available() or "the offline listener is not running"})}

    @app.post("/api/voice/stop")
    async def voice_stop():
        """The icon's pause button: stop talking now; the rest of the current reply stays silent (the text still arrives)."""
        return {"ok": True, "was_talking": j.voice.stop_speaking()}

    @app.get("/api/projects/window")
    async def project_window(key: str):
        """The window to bring forward for a project in the icon's list (the app its AI runs in), or its folder."""
        return await asyncio.to_thread(j.workspace.window_for, key)

    @app.get("/api/connector")
    async def connector_status():
        """The browser extension's state, and the key to paste into it (shown in Settings to the signed-in UI only)."""
        return {**j.connector.status(), "key": j.settings.connector_key(), "port": j.settings.port}

    @app.get("/api/connector/inspect")
    async def connector_inspect(probe: str = ""):
        """Read-only: how the page in the user's browser tab is built (field kinds, frames, web components, the markup
        around `probe`), to find out why JARVIS misses a page's questions. Same token as the rest of the API."""
        from .connector import ConnectorError

        try:
            return {"frames": await j.connector.call("inspect", {"probe": probe[:100]}, timeout=30)}
        except ConnectorError as e:
            raise HTTPException(409, str(e)) from None
    async def get_details():
        from .tools import tab

        return {"details": tab.details(j), "fields": list(tab.DETAILS)}

    @app.put("/api/details")
    async def put_details(body: dict):
        """The user's own edits in Settings (passwords, OTPs, card, bank and ID numbers are refused)."""
        from .tools import tab

        profile = dict(j.db.get_setting("profile", {}))
        for key in [k for k in (body.get("details") or {}) if k in tab.DETAILS and not str(body["details"][k]).strip()]:
            profile.pop(key, None)  # a cleared box forgets that detail
        j.db.set_setting("profile", profile)
        keep = {k: v for k, v in (body.get("details") or {}).items() if str(v).strip()}
        result = tab.set_my_details(ctx(), keep) if keep else {"saved": {}, "refused": []}
        return {**result, "details": tab.details(j)}

    @app.post("/api/voice/enroll")
    async def voice_enroll(lang: str = "en"):
        """"Teach JARVIS my voice" (Settings button): the owner says "Jarvis" 10 times after beeps; then it trains."""
        running = bool(j.voice.listener and j.voice.listener.running())
        said = j.voice.enroll("ta" if lang == "ta" else "en")
        return {"ok": running, "message": said}

    @app.get("/api/overlay")
    async def overlay():
        """Everything the floating icon shows on hover, in one cheap call (it polls about twice a second)."""
        pending = j.db.query("SELECT id, tool, preview, conversation_id, created FROM approvals WHERE status='pending' ORDER BY created LIMIT 5")
        last = None
        if j.selftest is None:
            path = j.settings.data_dir / "selftest" / "last.json"
            if path.is_file():
                try:
                    last = json.loads(path.read_text(encoding="utf-8"))
                except ValueError:
                    last = None
        reply = j.db.one("SELECT content, conversation_id, created FROM messages WHERE role='assistant' ORDER BY created DESC LIMIT 1")
        request = j.db.one("SELECT content, created FROM messages WHERE role='user' ORDER BY created DESC LIMIT 1")
        # The last 5 exchanges (each request with the first reply after it), newest first, for the icon's history list.
        asks = j.db.query("SELECT content, conversation_id, created FROM messages WHERE role='user' ORDER BY created DESC LIMIT 5")
        history = []
        for a in asks:
            r = j.db.one("SELECT content FROM messages WHERE role='assistant' AND conversation_id=? AND created>=? ORDER BY created LIMIT 1",
                         (a["conversation_id"], a["created"]))
            history.append({"request": a["content"][:200], "reply": (r or {}).get("content", "")[:300], "at": a["created"]})
        return {"state": j.bus.assistant_state, "detail": j.bus.state_detail, "task": j.bus.active_task, "voice": j.voice.status(),
                "last": {"request": (request or {}).get("content", "")[:300], "reply": (reply or {}).get("content", "")[:700],
                         "reply_at": (reply or {}).get("created"), "conversation_id": (reply or {}).get("conversation_id")},
                "history": history,
                "timers": [{k: t[k] for k in ("id", "kind", "label", "due")} | {"seconds": t.get("seconds")} for t in everyday.timers(j)],
                "approvals": [{**a, "preview": (a["preview"] or "").strip()[:300]} for a in pending],
                "activity": list(j.bus.activity)[-14:], "selftest": j.selftest.summary() if j.selftest else last,
                "capabilities": j.capabilities(), "model": j.llm.current().name, "windows": len(j.bus._subscribers),
                "projects": j.workspace.snapshot(),
                "offer": {k: v for k, v in (j.care.current() or {}).items() if k in ("question", "choices")} or None,
                "problem": j.care.problem(),
                "sound": j.db.get_setting("voice", {}).get("speak_replies", True)}  # the icon's sound on/off button

    @app.get("/api/projects")
    async def projects():
        """Projects with AI agents (Claude Code, Codex, Gemini CLI...) working on them, from the background scan."""
        return j.workspace.snapshot()

    @app.get("/api/timers")
    async def timers_list():
        return {"timers": everyday.timers(j), "now": time.time()}

    @app.delete("/api/timers/{tid}")
    async def timers_cancel(tid: str):
        keep = [t for t in everyday.timers(j) if t["id"] != tid]
        j.db.set_setting("timers", keep)
        j.bus.emit("timers.changed", timers=keep)
        return {"ok": True, "timers": keep}

    @app.post("/api/selftest")
    async def selftest_start():
        from .selftest import SelfTest

        if j.selftest and j.selftest.state["running"]:
            raise HTTPException(409, "A self-test is already running")
        j.selftest = SelfTest(j)
        task = asyncio.create_task(j.selftest.run())
        background.add(task)
        task.add_done_callback(lambda t: (background.discard(t), t.cancelled() or t.exception()))
        return j.selftest.summary()

    @app.get("/api/selftest")
    async def selftest_status():
        return j.selftest.summary() if j.selftest else {"running": False, "steps": []}

    # -- chat ------------------------------------------------------------------------
    @app.post("/api/chat")
    async def chat(body: ChatIn):
        if body.wait:
            return await j.chat(body.text, body.conversation_id, source=body.source)
        from .db import new_id

        conversation_id = body.conversation_id or new_id("c_")
        task = asyncio.create_task(j.chat(body.text, conversation_id, source=body.source))
        background.add(task)
        task.add_done_callback(lambda t: (background.discard(t), t.cancelled() or t.exception()))
        return {"conversation_id": conversation_id, "streaming": True}

    @app.post("/api/chat/{conversation_id}/cancel")
    async def cancel(conversation_id: str):
        return {"cancelled": j.cancel(conversation_id)}

    @app.get("/api/conversations")
    async def conversations(limit: int = 50):
        return j.db.query("SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS messages FROM conversations c ORDER BY updated DESC LIMIT ?", (limit,))

    @app.get("/api/conversations/search")
    async def conv_search(q: str):
        return search_conversations(j.db, q, 20)

    @app.get("/api/conversations/{cid}")
    async def conversation(cid: str):
        conv = j.db.one("SELECT * FROM conversations WHERE id=?", (cid,))
        if not conv:
            raise HTTPException(404, "No such conversation")
        return {**conv, "messages": j.db.query("SELECT * FROM messages WHERE conversation_id=? ORDER BY created", (cid,)),
                "tasks": j.db.query("SELECT id, agent, title, status, plan, evaluation, parent_id, created FROM tasks WHERE conversation_id=? ORDER BY created", (cid,))}

    @app.delete("/api/conversations/{cid}")
    async def delete_conversation(cid: str):
        j.db.execute("DELETE FROM messages_fts WHERE conversation_id=?", (cid,))
        j.db.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
        j.db.execute("DELETE FROM conversations WHERE id=?", (cid,))
        return {"deleted": cid}

    # -- agents / tasks ----------------------------------------------------------------
    @app.get("/api/agents")
    async def agents():
        out = []
        flat = j.root_agent() == "assistant"
        for a in AGENTS.values():
            if a.name == "assistant" and not flat:
                continue  # the single flat agent only exists when a local model is driving
            stats = j.db.one("SELECT COUNT(*) AS total, SUM(status='done') AS done, SUM(status='failed') AS failed, MAX(updated) AS last FROM tasks WHERE agent=?", (a.name,))
            active = [t for t in j.agents.active.values() if t["agent"] == a.name]
            tools = [{"name": t.name, "level": t.level.value, "trusted": t.name in j.executor.trusted_tools()} for t in (j.tools.subset(a.tools) if a.name != "assistant" else [x for x in j.tools.all() if x.name not in FANOUT])]
            out.append({"name": a.name, "title": a.title, "responsibility": a.responsibility, "status": "running" if active else "idle", "active": active,
                        "tools": tools, "stats": stats, "recent_tasks": j.db.query("SELECT id, title, status, created, updated FROM tasks WHERE agent=? ORDER BY created DESC LIMIT 5", (a.name,))})
        return out

    @app.get("/api/tasks")
    async def tasks(limit: int = 40):
        return j.db.query("SELECT * FROM tasks ORDER BY created DESC LIMIT ?", (limit,))

    @app.get("/api/tasks/{tid}")
    async def task(tid: str):
        t = j.db.one("SELECT * FROM tasks WHERE id=?", (tid,))
        if not t:
            raise HTTPException(404, "No such task")
        return {**t, "recovery": j.agents.recovery_status(t),
                "messages": j.db.query("SELECT * FROM agent_messages WHERE task_id=? OR task_id IN (SELECT id FROM tasks WHERE parent_id=?) ORDER BY created", (tid, tid)),
                "subtasks": j.db.query("SELECT * FROM tasks WHERE parent_id=? ORDER BY created", (tid,))}

    @app.post("/api/tasks/{tid}/resume")
    async def resume_task(tid: str):
        """Resume only a reviewed, safely recoverable task; never replay uncertain side effects."""
        task = j.db.one("SELECT * FROM tasks WHERE id=?", (tid,))
        if not task:
            raise HTTPException(404, "No such task")
        if task.get("status") not in ("cancelled", "incomplete", "failed"):
            raise HTTPException(409, f"Task status '{task.get('status')}' is not resumable")
        if tid in j.agents.active or tid in resuming_tasks:
            raise HTTPException(409, "This task is already running or being resumed")
        recovery = j.agents.recovery_status(task)
        if recovery["state"] != "review_required":
            raise HTTPException(409, f"Task needs review before resuming: {recovery['state']}")
        if recovery["unfinished_batches"] or recovery["uncertain_approvals"] or recovery["pending_approvals"]:
            raise HTTPException(409, "The task has unresolved actions. Inspect them before resuming.")
        related_tasks = [task]
        for parent in related_tasks:
            related_tasks.extend(j.db.query("SELECT * FROM tasks WHERE parent_id=?", (parent["id"],)))
        for child in related_tasks[1:]:
            child_recovery = j.agents.recovery_status(child)
            if child_recovery["state"] in ("active", "outcome_unknown", "running_unconfirmed", "waiting_approval"):
                raise HTTPException(409, f"A delegated subtask needs review before resuming: {child_recovery['state']}")
        tool_levels = {tool.name: tool.level for tool in j.tools.all()}
        completed_tools = {
            entry.get("tool")
            for related in related_tasks
            for entry in (related.get("trace") or [])
            if entry.get("tool")
        }
        mutating_tools = sorted(name for name in completed_tools if tool_levels.get(name) is not Level.READ)
        if mutating_tools:
            raise HTTPException(409, "This task already attempted action tools. Review their effects and continue manually: " + ", ".join(mutating_tools))
        conversation_id = task.get("conversation_id")
        if not conversation_id:
            raise HTTPException(409, "This task has no conversation to resume in")
        if task.get("agent") not in (j.root_agent(), "assistant", "orchestrator"):
            raise HTTPException(409, "The active agent mode differs from the original task; resume it in its original mode")
        original = j.db.one(
            "SELECT content FROM messages WHERE conversation_id=? AND role='user' AND created<=? ORDER BY created DESC LIMIT 1",
            (conversation_id, task["created"]),
        )
        if not original:
            raise HTTPException(409, "The original user request could not be recovered")
        resuming_tasks.add(tid)

        async def continue_task():
            try:
                await j.chat(
                    "Continue the interrupted task from its recorded state. Original request: "
                    + str(original["content"])[:4000]
                    + "\nDo not repeat completed actions. If any action outcome is uncertain, stop and ask the user to inspect it.",
                    conversation_id,
                    actor="continuation",
                    source="event",
                    resume_task_id=tid,
                )
            finally:
                resuming_tasks.discard(tid)

        job = asyncio.create_task(continue_task())
        background.add(job)
        job.add_done_callback(lambda t: (background.discard(t), t.cancelled() or t.exception()))
        return {"resumed": True, "streaming": True, "task_id": tid, "conversation_id": conversation_id}

    @app.get("/api/agent-messages")
    async def agent_messages(limit: int = 60):
        return j.db.query("SELECT * FROM agent_messages ORDER BY created DESC LIMIT ?", (limit,))

    # -- computer ------------------------------------------------------------------------
    @app.get("/api/system/stats")
    async def sys_stats():
        return await asyncio.to_thread(system.system_stats, ctx())

    @app.get("/api/system/history")
    async def sys_history():
        return {"points": list(j.monitor.history)[-300:], "summary": j.monitor.summary()}

    @app.get("/api/system/processes")
    async def sys_processes(sort_by: str = "cpu", limit: int = 25, q: str = ""):
        return await asyncio.to_thread(system.list_processes, ctx(), sort_by, limit, q)

    @app.get("/api/system/disks")
    async def sys_disks(path: str = ""):
        return await asyncio.to_thread(system.disk_usage, ctx(), path)

    @app.get("/api/system/apps")
    async def sys_apps(q: str = ""):
        return await asyncio.to_thread(system.list_installed_apps, ctx(), q)

    @app.get("/api/system/dev-environment")
    async def sys_dev(root: str = ""):
        return await asyncio.to_thread(system.dev_environment, ctx(), root)

    @app.get("/api/files/list")
    async def files_list(path: str = "", hidden: bool = False):
        return await asyncio.to_thread(files.list_dir, ctx(), path, hidden)

    @app.get("/api/files/read")
    async def files_read(path: str):
        return await asyncio.to_thread(files.read_file, ctx(), path)

    @app.get("/api/files/search")
    async def files_search(q: str = "", root: str = "", ext: str = "", days: int = 0, text: str = ""):
        return await asyncio.to_thread(files.search_files, ctx(), root, q.split(), [e for e in ext.split(",") if e], text, days)

    @app.get("/api/files/activity")
    async def files_activity(limit: int = 20):
        names = ("write_file", "replace_in_file", "move_path", "copy_path", "delete_path", "create_directory", "organize_folder", "kb_ingest", "read_file")
        return j.db.query(f"SELECT ts, actor, tool, decision, args, outcome FROM audit_log WHERE tool IN ({','.join('?' * len(names))}) ORDER BY id DESC LIMIT ?", (*names, limit))

    # -- capability inventory and install-plan approvals -------------------------------
    @app.get("/api/capabilities")
    async def capabilities():
        return j.capabilities_manager.discover()

    @app.get("/api/capabilities/requests")
    async def capability_requests():
        return j.capabilities_manager.requests()

    @app.post("/api/capabilities/requests")
    async def capability_request(body: CapabilityInstallIn):
        try:
            return j.capabilities_manager.request_install(**body.model_dump())
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/capabilities/requests/{request_id}/decide")
    async def capability_decide(request_id: str, body: CapabilityDecisionIn):
        try:
            return j.capabilities_manager.decide(request_id, body.approve, body.note)
        except KeyError:
            raise HTTPException(404, "Capability request not found")
        except ValueError as e:
            raise HTTPException(409, str(e))

    @app.post("/api/capabilities/requests/{request_id}/install")
    async def capability_install(request_id: str):
        try:
            return await asyncio.to_thread(j.capabilities_manager.install, request_id)
        except KeyError:
            raise HTTPException(404, "Capability request not found")
        except ValueError as e:
            raise HTTPException(409, str(e))
        except RuntimeError as e:
            raise HTTPException(502, str(e))
        except Exception:
            raise HTTPException(502, "Installation failed; inspect the capability request status and audit log")

    # -- approvals / audit / settings ----------------------------------------------------
    @app.get("/api/approvals")
    async def approvals(status: str = "pending", limit: int = 50):
        if status == "all":
            return j.db.query("SELECT * FROM approvals ORDER BY created DESC LIMIT ?", (limit,))
        return j.db.query("SELECT * FROM approvals WHERE status=? ORDER BY created DESC LIMIT ?", (status, limit))

    @app.post("/api/approvals/{aid}/decide")
    async def decide(aid: str, body: DecideIn):
        if body.scope not in ("once", "task"):
            raise HTTPException(400, "scope must be 'once' or 'task'")
        return await j.executor.decide(aid, body.approve, body.scope)

    @app.get("/api/grants")
    async def grants():
        return [{**g, "title": (j.db.one("SELECT title FROM conversations WHERE id=?", (g["conversation_id"],)) or {}).get("title", "")} for g in j.executor.grants()]

    @app.delete("/api/grants")
    async def grants_revoke(conversation_id: str | None = None):
        j.executor.revoke_grants(conversation_id)
        j.audit.record(actor="user", tool="settings.grants", level="confirm", decision="user-action", args={"revoked": conversation_id or "all"}, outcome="ok")
        return {"ok": True}

    @app.get("/api/audit")
    async def audit(limit: int = 100, tool: str | None = None):
        return j.audit.recent(min(limit, 500), tool)

    @app.get("/api/calendar")
    async def calendar(days: int = 1, start_in_days: int = 0):
        from .tools import personal

        return await asyncio.to_thread(personal.calendar_events, ctx(), days, start_in_days)

    @app.get("/api/doctor")
    async def doctor(online: bool = False):
        from .doctor import diagnose

        return await diagnose(j, online=online)

    @app.get("/api/tools")
    async def tools():
        trusted = j.executor.trusted_tools()
        return [{"name": t.name, "description": t.description, "level": t.level.value, "trust_eligible": t.trust_eligible, "trusted": t.name in trusted,
                 "agents": [a.name for a in AGENTS.values() if t.name in a.tools]} for t in j.tools.all()]

    def settings_payload() -> dict:
        return {"trusted_tools": j.executor.trusted_tools(), "default_project": j.db.get_setting("default_project", ""),
                "voice": {"wake_word": j.settings.wake_word, "continuous": False, "voice_name": "", "rate": 1.0, "speak_replies": True, "wake_on_start": True, "language": "auto", "engine": "local", **j.db.get_setting("voice", {})},
                "voice_local": j.voice.status(),
                "capabilities": {name: {"enabled": on, "description": j.CAPABILITIES[name]} for name, on in j.capabilities().items()},
                "proactive": {"briefing_time": "", **j.db.get_setting("proactive", {})},
                "behavior": {k: bool(j.db.get_setting(k, True)) for k in BEHAVIOR},
                "agent_mode": {"configured": j.settings.agent_mode, "active": "flat" if j.root_agent() == "assistant" else "team"},
                "allowed_roots": [str(r) for r in j.settings.allowed_roots], "data_dir": str(j.settings.data_dir),
                "llm": j.provider_info(), "embedder": j.embedder.name, "search_provider": j.settings.search_provider,
                "speech": {"stt": j.settings.stt_provider, "tts": j.settings.tts_provider}, "image_provider": j.settings.image_provider,
                "levels": {"read": sum(t.level is Level.READ for t in j.tools.all()), "confirm": sum(t.level is Level.CONFIRM for t in j.tools.all()),
                           "trust_eligible": [t.name for t in j.tools.all() if t.trust_eligible]}}

    # -- the user's own API keys (only this UI reaches these; a key is never sent back) --------
    @app.get("/api/providers")
    async def get_providers():
        return await byok.listing(j)

    @app.put("/api/providers")
    async def choose_provider(body: ChoiceIn):
        byok.choose(j, body.mode, body.first)
        await j.switch_model()
        return await byok.listing(j)

    @app.post("/api/providers/{pid}")
    async def connect_provider(pid: str, body: ProviderIn):
        try:
            done = await byok.connect(j, pid, body.key, body.base_url)
        finally:
            await j.switch_model()  # a replaced key takes effect at once
        return {**done, **await byok.listing(j)}

    @app.get("/api/providers/{pid}/models")
    async def provider_models(pid: str):
        return {"models": await byok.save(j, pid)}

    @app.post("/api/providers/{pid}/key-page")
    async def open_key_page(pid: str):
        """In the user's own browser, where they are signed in; this window has a profile of its own."""
        import webbrowser

        url = byok.PRESETS.get(pid, {}).get("key_url")
        if not url:
            raise HTTPException(404, "No key page for this service")
        return {"opened": await asyncio.to_thread(webbrowser.open, url)}

    @app.post("/api/providers/{pid}/use")
    async def use_provider(pid: str, body: ModelIn):
        await byok.use(j, pid, body.model)
        await j.switch_model()
        return await byok.listing(j)

    @app.delete("/api/providers/{pid}")
    async def forget_provider(pid: str):
        byok.forget(j, pid)
        await j.switch_model()
        return await byok.listing(j)

    @app.get("/api/settings")
    async def get_settings():
        return settings_payload()

    @app.put("/api/settings")
    async def put_settings(body: SettingsIn):
        if body.trusted_tools is not None:
            j.executor.set_trusted_tools(body.trusted_tools)
        if body.default_project is not None:
            if body.default_project:
                j.guard.resolve(body.default_project)
            j.db.set_setting("default_project", body.default_project)
        if body.capabilities is not None:
            unknown = set(body.capabilities) - set(j.CAPABILITIES)
            if unknown:
                raise ValueError(f"Unknown capability: {', '.join(sorted(unknown))}")
            new = {**j.capabilities(), **{k: bool(v) for k, v in body.capabilities.items()}}
            j.db.set_setting("capabilities", new)
            j.audit.record(actor="user", tool="settings.capabilities", level="confirm", decision="user-action", args=new, outcome="ok")
        if body.behavior is not None:
            unknown = set(body.behavior) - set(BEHAVIOR)
            if unknown:
                raise ValueError(f"Unknown behaviour setting: {', '.join(sorted(unknown))}")
            for k, v in body.behavior.items():
                j.db.set_setting(k, bool(v))
        if body.proactive is not None:
            at = str(body.proactive.get("briefing_time", "")).strip()
            if at and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
                raise ValueError("briefing_time must be HH:MM (24-hour) or empty")
            j.db.set_setting("proactive", {"briefing_time": at})
        if body.voice is not None:
            allowed = {"wake_word", "continuous", "voice_name", "rate", "speak_replies", "pitch", "wake_on_start", "language", "engine", "keep_samples", "local_tts", "tamil_voice", "owner_voice"}
            if body.voice.get("local_tts") not in (None, "piper", "kokoro", "windows"):
                raise ValueError("local_tts must be 'piper', 'kokoro' or 'windows'")
            if body.voice.get("tamil_voice") not in (None, "male", "female", "mms"):
                raise ValueError("tamil_voice must be 'male', 'female' or 'mms'")
            if body.voice.get("engine") not in (None, "local", "browser"):
                raise ValueError("engine must be 'local' (offline listener on this computer) or 'browser' (the browser's speech service)")
            lang = body.voice.get("language")
            if lang is not None and not (lang in ("", "auto") or (isinstance(lang, str) and re.fullmatch(r"[a-z]{2,3}(-[A-Z]{2})?", lang))):
                raise ValueError("language must be 'auto' (English + Tamil, follows the user), a speech language code like 'ta-IN', or empty for the browser default")
            if body.voice.get("owner_voice", "watch") not in ("watch", "approvals", "always"):
                raise HTTPException(400, "owner_voice must be watch, approvals or always")
            j.db.set_setting("voice", {**j.db.get_setting("voice", {}), **{k: v for k, v in body.voice.items() if k in allowed}})
            if "local_tts" in body.voice or "tamil_voice" in body.voice:
                j.voice.set_engine()
            if "keep_samples" in body.voice and j.voice.listener:
                j.voice.listener.keep_samples = bool(body.voice["keep_samples"])
            if "wake_on_start" in body.voice and j.voice.listener:
                j.voice.listener.wake_on = bool(body.voice["wake_on_start"])
            if "engine" in body.voice and j.settings.listen_on_start:  # switch listening over now, not at the next start
                if j.voice.enabled():
                    j.voice.start(asyncio.get_running_loop())
                else:
                    await asyncio.to_thread(j.voice.stop)
                j.bus.emit("voice.engine", engine=body.voice["engine"], status=j.voice.status())
        return settings_payload()

    # -- knowledge / memory ----------------------------------------------------------------
    @app.get("/api/knowledge/spaces")
    async def kb_spaces():
        return j.kb.spaces()

    @app.get("/api/knowledge/documents")
    async def kb_documents(space: str | None = None):
        return j.kb.documents(space)

    @app.post("/api/knowledge/ingest")
    async def kb_ingest(body: IngestIn):
        p = j.guard.resolve(body.path)
        res = await asyncio.to_thread(lambda: j.kb.ingest_directory(p, body.space, j.guard) if p.is_dir() else j.kb.ingest_file(p, body.space))
        j.audit.record(actor="ui/user", tool="kb_ingest", level="read", decision="user-action", args=body.model_dump(), outcome="ok")
        return res

    @app.post("/api/knowledge/upload")
    async def kb_upload(file: UploadFile = File(...), space: str = Form("general")):
        name = re.sub(r"[^\w.\- ]", "_", Path(file.filename or "upload").name)
        dest = j.settings.data_dir / "uploads" / name
        dest.parent.mkdir(exist_ok=True)
        data = await file.read()
        if len(data) > 50_000_000:
            raise HTTPException(413, "File larger than 50 MB")
        dest.write_bytes(data)
        return await asyncio.to_thread(j.kb.ingest_file, dest, space)

    @app.post("/api/knowledge/search")
    async def kb_search(body: SearchIn):
        return {"query": body.query, "results": await asyncio.to_thread(j.kb.search, body.query, body.space, body.limit)}

    @app.delete("/api/knowledge/documents/{doc_id}")
    async def kb_delete(doc_id: str):
        j.kb.delete_document(doc_id)
        return {"deleted": doc_id}

    @app.get("/api/memory")
    async def memory_list():
        return j.memory.all()

    @app.post("/api/memory")
    async def memory_add(body: MemoryIn):
        return research.remember(ctx(), body.content, body.kind)

    @app.get("/api/memory/proposals")
    async def memory_proposals(limit: int = 50):
        return j.memory.pending(limit)

    @app.post("/api/memory/proposals/{mid}/review")
    async def memory_proposal_review(mid: str, body: MemoryProposalReviewIn):
        try:
            row = j.memory.review(mid, body.decision, body.note)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        j.audit.record(actor="ui/user", tool="memory_proposal_review", level="read", decision=body.decision,
                       args={"id": mid}, outcome="ok")
        return row

    @app.delete("/api/memory/{mid}")
    async def memory_delete(mid: str):
        j.memory.forget(mid)
        return {"deleted": mid}

    # -- shared agent memory ---------------------------------------------------------------
    @app.post("/api/shared-memory/search")
    async def shared_memory_search(body: SharedMemorySearchIn):
        return {"query": body.query, "memories": j.shared_memory.search(body.query, project=body.project, agent=body.agent, limit=body.limit)}

    @app.get("/api/integrations/control-plane/memory-search")
    async def control_plane_memory_search(request: Request, query: str = "", project: str = "", limit: int = 5):
        # Narrow read-only integration for the WhatsApp control plane.
        if request.headers.get("origin") or not request.client or request.client.host not in {"127.0.0.1", "::1", "testclient"}:
            raise HTTPException(403, "Local control-plane access only")
        token_path = Path.home() / ".jarvis" / "integrations" / "control-plane.token"
        try:
            expected = token_path.read_text(encoding="utf-8").strip()
        except OSError:
            raise HTTPException(503, "The control-plane memory credential is not configured") from None
        supplied = request.headers.get("x-control-plane-token", "")
        if not expected or not hmac.compare_digest(expected, supplied):
            raise HTTPException(401, "Invalid control-plane credential")
        if not query.strip() or len(query) > 1000 or len(project) > 160:
            raise HTTPException(400, "A query (up to 1000 characters) is required")
        memories = await asyncio.to_thread(j.shared_memory.search, query, project=project, limit=max(1, min(limit, 5)))
        return {"query": query, "project": project, "memories": memories}

    @app.get("/api/shared-memory/pending")
    async def shared_memory_pending(limit: int = 50):
        return j.shared_memory.pending(limit)

    @app.post("/api/shared-memory/proposals")
    async def shared_memory_propose(body: SharedMemoryProposalIn):
        from .security import looks_secret
        from .tools.tab import SENSITIVE

        if looks_secret(body.content) or SENSITIVE.search(body.content):
            raise HTTPException(400, "Shared memory cannot contain passwords, PINs, card, bank or ID numbers")
        row = j.shared_memory.propose(
            body.content, kind=body.kind, scope=body.scope, project=body.project, source_agent="user",
            confidence=body.confidence, tags=body.tags, evidence=body.evidence,
        )
        j.audit.record(actor="ui/user", tool="shared_memory_propose", level="read", decision="user-action",
                       args={"scope": body.scope, "project": body.project, "kind": body.kind}, outcome="ok")
        return row

    @app.post("/api/shared-memory/{mid}/review")
    async def shared_memory_review(mid: str, body: SharedMemoryReviewIn):
        try:
            row = j.shared_memory.review(mid, body.decision, reviewer="user", note=body.note, supersede_id=body.supersede_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        j.audit.record(actor="ui/user", tool="shared_memory_review", level="read", decision=body.decision,
                       args={"id": mid, "supersede_id": body.supersede_id}, outcome="ok")
        return row

    # -- external agent gateway -------------------------------------------------------------
    def agent_identity(request: Request) -> dict:
        try:
            return j.agent_gateway.authenticate(request.headers.get("authorization"))
        except PermissionError as e:
            raise HTTPException(401, str(e)) from e

    def validate_agent_payload(payload: dict, limit: int) -> None:
        serialized = json.dumps(payload, ensure_ascii=False, default=str)
        if len(serialized.encode("utf-8")) > limit:
            raise HTTPException(413, f"Payload must be {limit} bytes or smaller")
        from .security import looks_secret
        from .tools.tab import SENSITIVE
        if looks_secret(serialized) or SENSITIVE.search(serialized):
            raise HTTPException(400, "Agent payload appears to contain a credential or sensitive identifier")

    @app.get("/api/external-agents")
    async def external_agents():
        return j.agent_gateway.list_agents()

    @app.post("/api/external-agents/register")
    async def external_agent_register(body: AgentRegisterIn):
        try:
            created = j.agent_gateway.register(body.id, body.name, body.kind, body.projects, body.capabilities)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        j.audit.record(actor="ui/user", tool="agent.register", level="confirm", decision="user-action",
                       args={"agent": body.id, "kind": body.kind, "projects": body.projects, "capabilities": body.capabilities},
                       outcome="ok")
        return created

    @app.post("/api/external-agents/{agent_id}/revoke")
    async def external_agent_revoke(agent_id: str):
        try:
            result = j.agent_gateway.revoke(agent_id)
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
        j.audit.record(actor="ui/user", tool="agent.revoke", level="confirm", decision="user-action",
                       args={"agent": agent_id}, outcome="ok")
        return result

    @app.get("/api/agent-activity")
    async def agent_activity(project: str = "", limit: int = 20):
        # The device-wide JSONL ledger is the only source of external-agent progress.
        return j.agent_activity.snapshot(project, limit)

    @app.post("/api/agent/v1/heartbeat")
    async def agent_heartbeat(request: Request):
        agent = agent_identity(request)
        return {"ok": True, "agent": j.agent_gateway.public_agent(agent), "server_time": time.time()}

    @app.post("/api/agent/v1/context")
    async def agent_context(body: AgentContextIn, request: Request):
        agent = agent_identity(request)
        try:
            result = j.agent_gateway.context(agent, body.project, body.query, body.limit)
            result["agent_activity"] = j.agent_activity.snapshot(body.project, limit=10)
            return result
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e

    @app.post("/api/agent/v1/knowledge/search")
    async def agent_knowledge_search(body: AgentKnowledgeSearchIn, request: Request):
        agent = agent_identity(request)
        if not body.query.strip() or len(body.query) > 1000:
            raise HTTPException(400, "A query (up to 1000 characters) is required")
        try:
            project = j.agent_gateway.require_project(agent, body.project)
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e
        slug = re.sub(r"[^a-z0-9]+", "-", project.lower()).strip("-")
        spaces = ("second-brain-curated-global", f"second-brain-curated-project-{slug}")
        limit = max(1, min(int(body.limit), 10))
        results = []
        # Share one query vector across global + project spaces; cache lifetime is this request only.
        query_cache = QueryEmbeddingCache()
        for space in spaces:
            results.extend(await asyncio.to_thread(
                j.kb.search, body.query, space, limit, query_cache=query_cache
            ))
        results.sort(key=lambda item: item.get("score", 0), reverse=True)
        return {"agent": j.agent_gateway.public_agent(agent), "project": project,
                "query": body.query, "results": results[:limit],
                "sources": sorted({item.get("source", "") for item in results[:limit]})}

    @app.post("/api/agent/v1/memory/proposals")
    async def agent_memory_proposal(body: AgentMemoryProposalIn, request: Request):
        agent = agent_identity(request)
        validate_agent_payload({"content": body.content, "evidence": body.evidence, "tags": body.tags}, 12000)
        if body.scope not in {"project", "agent"}:
            raise HTTPException(400, "External agents may propose only project- or agent-scoped memory")
        try:
            project = body.project
            if body.scope == "project":
                project = j.agent_gateway.require_project(agent, body.project)
            # A task ID is optional provenance supplied by the agent's own workflow.
            # JARVIS does not assign or claim external-agent work.
            task_id = body.task_id
            row = j.shared_memory.propose(
                body.content, kind=body.kind, scope=body.scope, project=project,
                owner_agent=agent["id"] if body.scope == "agent" else "", source_agent=agent["id"],
                source_task_id=task_id, confidence=body.confidence, tags=body.tags, evidence=body.evidence,
            )
            return row
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    # -- research -------------------------------------------------------------------------
    @app.get("/api/research/reports")
    async def reports():
        return [{"name": p.name, "size": p.stat().st_size, "modified": p.stat().st_mtime} for p in sorted(j.settings.reports_dir.glob("*.md"), reverse=True)]

    @app.get("/api/research/reports/{name}")
    async def report(name: str):
        p = (j.settings.reports_dir / Path(name).name)
        if not p.is_file():
            raise HTTPException(404, "No such report")
        return {"name": p.name, "markdown": p.read_text()}

    @app.get("/api/research/sources")
    async def sources(task_id: str | None = None, limit: int = 60):
        if task_id:
            return j.db.query("SELECT * FROM sources WHERE task_id=? ORDER BY fetched", (task_id,))
        return j.db.query("SELECT * FROM sources ORDER BY fetched DESC LIMIT ?", (limit,))

    @app.get("/api/research/tasks")
    async def research_tasks(limit: int = 20):
        return j.db.query("SELECT id, title, status, result, evaluation, created FROM tasks WHERE agent='research' ORDER BY created DESC LIMIT ?", (limit,))

    # -- images (generated by the local image model) -----------------------------------------
    @app.get("/api/images")
    async def images_list():
        return [{"name": p.name, "url": f"/api/images/{p.name}", "modified": p.stat().st_mtime} for p in sorted(j.settings.images_dir.iterdir(), reverse=True) if p.is_file()][:200]

    @app.get("/api/images/{name}")
    async def image_get(name: str):
        p = j.settings.images_dir / Path(name).name
        if not p.is_file():
            raise HTTPException(404, "No such image")
        return FileResponse(p)

    # -- coding ------------------------------------------------------------------------------
    @app.get("/api/coding/overview")
    async def coding_overview(path: str = ""):
        return await asyncio.to_thread(coding.repo_overview, ctx(), path or j.db.get_setting("default_project", ""))

    @app.get("/api/coding/diff")
    async def coding_diff(path: str = ""):
        return await asyncio.to_thread(coding.git_diff, ctx(), path or j.db.get_setting("default_project", ""))

    @app.get("/api/dev-tasks")
    async def dev_tasks():
        return coding.list_dev_tasks(ctx())

    @app.post("/api/dev-tasks")
    async def dev_task_add(body: DevTaskIn):
        if not body.title:
            raise HTTPException(400, "title is required")
        return coding.add_dev_task(ctx(), body.title, body.project, body.notes, body.due_in_days)

    @app.patch("/api/dev-tasks/{tid}")
    async def dev_task_update(tid: str, body: DevTaskIn):
        return coding.update_dev_task(ctx(), tid, body.status or "", body.notes)

    @app.delete("/api/dev-tasks/{tid}")
    async def dev_task_delete(tid: str):
        j.db.execute("DELETE FROM dev_tasks WHERE id=?", (tid,))
        return {"deleted": tid}

    # -- automation ----------------------------------------------------------------------------
    @app.get("/api/workflows")
    async def workflows():
        return j.automation.list()

    @app.post("/api/workflows")
    async def workflow_create(body: WorkflowIn):
        wf = j.automation.create(body.name, body.schedule, body.steps, body.description)
        j.audit.record(actor="ui/user", tool="create_workflow", level="confirm", decision="user-action", args=body.model_dump(), outcome="ok")
        return wf

    @app.post("/api/workflows/{wid}/run")
    async def workflow_run(wid: str):
        return await j.automation.run(wid, trigger="manual")

    @app.patch("/api/workflows/{wid}")
    async def workflow_toggle(wid: str, enabled: bool):
        j.automation.set_enabled(wid, enabled)
        return j.automation._get(wid)

    @app.delete("/api/workflows/{wid}")
    async def workflow_delete(wid: str):
        j.automation.delete(wid)
        return {"deleted": wid}

    @app.get("/api/workflow-runs")
    async def workflow_runs(workflow_id: str | None = None, limit: int = 30):
        return j.automation.runs(workflow_id, limit)

    # -- notifications / dashboard -------------------------------------------------------------
    @app.get("/api/updates/check")
    async def updates_check():
        build_ref = Path(__file__).resolve().parents[2] / "BUILD_REF"
        installed = build_ref.read_text(encoding="utf-8").strip() if build_ref.is_file() else str(status_payload().get("version", "unknown"))
        try:
            response = await asyncio.to_thread(
                httpx.get,
                "https://api.github.com/repos/spideyyy-man/JARVIS/releases?per_page=20",
                headers={"Accept": "application/vnd.github+json", "User-Agent": "JARVIS-Update-Notifier"},
                timeout=8.0,
            )
            response.raise_for_status()
            releases = response.json()
            if not isinstance(releases, list):
                raise ValueError("GitHub releases response is not a list")
            include_prerelease = os.environ.get("JARVIS_UPDATE_INCLUDE_PRERELEASE", "").strip().lower() in {"1", "true", "yes"}
            latest_release = next(
                (
                    item for item in releases
                    if isinstance(item, dict)
                    and str(item.get("tag_name", "")).strip()
                    and not bool(item.get("draft"))
                    and (include_prerelease or not bool(item.get("prerelease")))
                ),
                None,
            )
            latest = str(latest_release.get("tag_name", "")).strip() if latest_release else ""
            if not latest:
                return {"available": False, "installed": installed, "latest": None}
        except (httpx.HTTPError, ValueError, TypeError):
            return {"available": False, "installed": installed, "latest": None}
        available = bool(installed and installed != "unknown" and latest != installed)
        if available:
            title = f"Spideyy update available: {latest}"
            if not j.db.one("SELECT id FROM notifications WHERE title=? LIMIT 1", (title,)):
                note = j.db.notify("info", title, f"Installed: {installed}. Available: {latest}. Run Update-JARVIS.bat when Spideyy is idle.")
                j.bus.emit("notification", notification=note)
        return {"available": available, "installed": installed, "latest": latest}

    @app.get("/api/notifications")
    async def notifications(limit: int = 30):
        return j.db.query("SELECT * FROM notifications ORDER BY created DESC LIMIT ?", (limit,))

    @app.post("/api/notifications/read")
    async def notifications_read():
        j.db.execute("UPDATE notifications SET read=1")
        return {"ok": True}

    @app.get("/api/summary/daily")
    async def summary_daily():
        return await asyncio.to_thread(daily_summary, ctx())

    @app.get("/api/dashboard")
    async def dashboard():
        project = j.db.get_setting("default_project", "")
        return {
            "status": status_payload(),
            "metrics": system.snapshot(),
            "metrics_history": list(j.monitor.history)[-120:],
            "recent_conversations": j.db.query("SELECT id, title, updated FROM conversations ORDER BY updated DESC LIMIT 6"),
            "running_agents": list(j.agents.active.values()),
            "recent_tasks": j.db.query("SELECT id, agent, title, status, updated FROM tasks WHERE parent_id IS NULL ORDER BY created DESC LIMIT 6"),
            "workflows": [{k: w[k] for k in ("id", "name", "schedule", "enabled", "next_run", "last_run")} for w in j.automation.list()[:8]],
            "pending_approvals": j.db.query("SELECT * FROM approvals WHERE status='pending' ORDER BY created DESC LIMIT 10"),
            "file_activity": await files_activity(8),
            "projects": {"default": project, "dev_tasks_open": j.db.one("SELECT COUNT(*) AS n FROM dev_tasks WHERE status!='done'")["n"]},
            "daily_summary": await asyncio.to_thread(daily_summary, ctx()),
            "notifications": j.db.query("SELECT * FROM notifications ORDER BY created DESC LIMIT 8"),
        }

    # -- voice (server-side providers; the browser handles voice by default) -------------------
    @app.get("/api/voice/config")
    async def voice_config():
        return {"stt": {"provider": j.settings.stt_provider, "server_side": j.stt is not None}, "tts": {"provider": j.settings.tts_provider, "server_side": j.tts is not None},
                "local": j.voice.status(),
                "wake_word": j.db.get_setting("voice", {}).get("wake_word", j.settings.wake_word), "settings": j.db.get_setting("voice", {})}

    @app.post("/api/voice/transcribe")
    async def transcribe(file: UploadFile = File(...), language: str | None = Form(None)):
        if j.stt is None:
            raise HTTPException(501, "No server-side speech-to-text provider is configured (set JARVIS_STT_PROVIDER=openai_compat and JARVIS_VOICE_BASE_URL). The browser's speech recognition is used instead.")
        return {"text": await j.stt.transcribe(await file.read(), file.filename or "audio.webm", language)}

    @app.post("/api/voice/speak")
    async def speak(body: dict[str, Any]):
        if j.tts is None:
            raise HTTPException(501, "No server-side text-to-speech provider is configured. The browser's speech synthesis is used instead.")
        audio, ctype = await j.tts.synthesize(str(body.get("text", ""))[:4000], body.get("voice"))
        return Response(audio, media_type=ctype)

    # -- realtime ------------------------------------------------------------------------------------
    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        if sock.headers.get("host", "").rsplit(":", 1)[0] not in allowed_hosts or not (authorized(sock.headers, sock.cookies) or hmac.compare_digest(sock.query_params.get("token", ""), token)):
            await sock.close(code=4401)
            return
        await sock.accept()
        queue = j.bus.subscribe()
        await sock.send_json({"type": "hello", "status": status_payload()})

        async def pump():
            while True:
                await sock.send_json(await queue.get())

        sender = asyncio.create_task(pump())
        try:
            while True:
                msg = await sock.receive_json()
                if msg.get("type") == "state" and msg.get("state") in ("listening", "speaking", "idle"):
                    j.bus.set_state(msg["state"])  # the voice UI reports mic/speaker activity
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            sender.cancel()
            j.bus.unsubscribe(queue)

    @app.websocket("/ws/connector")
    async def ws_connector(sock: WebSocket):
        """The JARVIS Connector extension. Only a browser extension (its origin), only with the connector key."""
        origin = sock.headers.get("origin", "")
        ok_origin = origin.startswith(("chrome-extension://", "extension://", "moz-extension://"))
        key_ok = hmac.compare_digest(sock.query_params.get("key", ""), j.settings.connector_key())
        pair = sock.query_params.get("pair") == "1" and not sock.query_params.get("key")
        if sock.headers.get("host", "").rsplit(":", 1)[0] not in allowed_hosts or not ok_origin or not (key_ok or pair):
            j.connector.attempt("refused: " + ("not from a browser extension" if not ok_origin else "wrong key - pair again"), origin)
            if ok_origin and sock.headers.get("host", "").rsplit(":", 1)[0] in allowed_hosts:
                # accepted only to deliver the close code: a socket closed before accept reaches the browser as 1006, so the
                # extension never learned its key was wrong and never paired again (2026-11-22)
                await sock.accept()
            await sock.close(code=4401)
            return
        await sock.accept()
        if not key_ok:  # pairing: the user approves this extension once, then it receives the key
            if j.connector.status()["pairing"]:
                await sock.send_json({"type": "busy"})
                await sock.close()
                return
            hello = {}
            try:
                hello = await asyncio.wait_for(sock.receive_json(), 10)
            except (WebSocketDisconnect, RuntimeError, asyncio.TimeoutError, ValueError):
                pass
            browser = str(hello.get("browser", ""))
            name = "Edge" if "Edg/" in browser else "Chrome" if "Chrome/" in browser else "your browser"
            fut = j.connector.pairing_future(origin)
            j.connector.attempt("pairing - waiting for your approval", origin)
            res = await j.executor.call("connector_pair", {"extension": origin, "browser": name}, ToolContext(j, agent="user", actor="connector"))
            if j.voice.speaker and j.voice.listener:
                j.voice.say_aloud(f"A browser extension in {name} wants to connect. Approve it on the Spideyy icon.")
            async def decided() -> bool:
                """Approved (the tool ran) or denied (the approval says so) - whichever comes first."""
                while True:
                    if fut.done():
                        return bool(fut.result())
                    ap = j.db.one("SELECT status FROM approvals WHERE id=?", (res.approval_id,)) if res.approval_id else None
                    if ap and ap["status"] in ("denied", "expired"):
                        return False
                    await asyncio.sleep(0.5)

            try:
                allowed = bool(res.ok and await asyncio.wait_for(decided(), 300))
                await sock.send_json({"type": "paired", "key": j.settings.connector_key()} if allowed else {"type": "denied"})
                j.connector.attempt("paired" if allowed else "pairing denied", origin)
            except (asyncio.TimeoutError, WebSocketDisconnect, RuntimeError):
                j.connector.attempt("pairing not approved in time", origin)
            finally:
                j.connector.end_pairing(origin)
                if res.approval_id:  # a pairing nobody answered is withdrawn
                    j.db.execute("UPDATE approvals SET status='expired' WHERE id=? AND status='pending'", (res.approval_id,))
                try:
                    await sock.close()
                except RuntimeError:
                    pass
            return
        j.connector.attempt("connected", origin)
        try:
            hello = await asyncio.wait_for(sock.receive_json(), 10)
            j.connector.attach(sock, hello if isinstance(hello, dict) else {})
            j.bus.emit("connector.changed", **j.connector.status())
            async def popup(msg: dict) -> None:
                """The popup's "Fill this form" / "Fill" / "Cancel" buttons (run apart: a fill needs this socket's replies)."""
                reply = {"type": "popup_result", "rid": msg.get("rid")}
                try:
                    if msg.get("action") in j.POPUP_ASKS:
                        reply.update(ok=True, **await j.popup_fill(str(msg["action"])))
                    elif msg.get("action") == "decide":
                        reply.update(ok=True, **await j.popup_decide(str(msg.get("approval", "")), bool(msg.get("approve"))))
                    else:
                        raise ValueError("unknown request")
                except Exception as e:  # noqa: BLE001 - the popup shows it
                    reply.update(ok=False, text=str(e)[:300])
                try:
                    await sock.send_json(reply)
                except RuntimeError:
                    pass

            while True:
                msg = await sock.receive_json()
                if isinstance(msg, dict) and msg.get("type") == "popup":
                    j.connector.used(sock)  # the button was pressed in this browser: it is the one to read and fill
                    asyncio.create_task(popup(msg))
                elif isinstance(msg, dict) and msg.get("type") == "focus":
                    j.connector.used(sock)
                elif isinstance(msg, dict) and msg.get("type") != "ping":
                    j.connector.deliver(msg)
        except (WebSocketDisconnect, RuntimeError, asyncio.TimeoutError, ValueError):
            pass
        finally:
            j.connector.detach(sock)
            j.bus.emit("connector.changed", **j.connector.status())

    # -- frontend -------------------------------------------------------------------------------------
    app.mount("/spideyy", StaticFiles(directory=Path(__file__).parent / "assets" / "spideyy"), name="spideyy")
    if FRONTEND_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

        @app.get("/{path:path}")
        async def spa(path: str):
            target = (FRONTEND_DIST / path).resolve()
            if path and FRONTEND_DIST in target.parents and target.is_file():
                return FileResponse(target)
            return FileResponse(FRONTEND_DIST / "index.html")

    return app
