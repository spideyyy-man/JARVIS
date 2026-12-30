"""StdIO MCP bridge from Claude Code to JARVIS's scoped shared-memory service.

JARVIS does not assign or track external-agent work. The device-wide agent
activity ledger remains the source of truth for progress and lifecycle status.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE_URL = os.environ.get("JARVIS_BASE_URL", "http://127.0.0.1:8765").rstrip("/")


def load_token():
    env_token = os.environ.get("JARVIS_AGENT_TOKEN", "")
    if env_token:
        return env_token
    try:
        import keyring
        return keyring.get_password("jarvis-agent", "claude-code") or ""
    except Exception:
        return ""


TOKEN = load_token()

TOOLS = [
    {
        "name": "jarvis_heartbeat",
        "description": "Check the JARVIS memory gateway connection and this agent identity.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "jarvis_get_context",
        "description": "Retrieve approved shared memory and read-only activity-ledger context for an authorized project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["project"],
            "additionalProperties": False,
        },
    },
    {
        "name": "jarvis_search_second_brain",
        "description": "Search curated Obsidian Second Brain notes indexed by JARVIS. Returns source paths and section locators. Access is limited to global curated notes plus the requested authorized project hub.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "query": {"type": "string", "minLength": 1, "maxLength": 1000},
                "limit": {"type": "integer", "minimum": 1, "maximum": 10},
            },
            "required": ["project", "query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "jarvis_propose_memory",
        "description": "Propose a durable project fact or decision. It remains pending until reviewed by the owner.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string"},
                "kind": {"type": "string", "enum": ["fact", "decision", "constraint", "lesson", "pattern", "project_state", "artifact"]},
                "project": {"type": "string"},
                "source_task_id": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "tags": {"type": "array", "items": {"type": "string"}},
                "evidence": {"type": "object"},
            },
            "required": ["content", "project"],
            "additionalProperties": False,
        },
    },
]


def call_api(path, payload=None):
    if not TOKEN:
        raise RuntimeError("JARVIS_AGENT_TOKEN is not set. Register this agent and store its one-time token securely.")
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        BASE_URL + path,
        data=data,
        method="POST",
        headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            raw = response.read(40000)
            return json.loads(raw.decode()) if raw else {}
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"JARVIS HTTP {exc.code}: {exc.read(4000).decode('utf-8', 'replace')}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Cannot reach JARVIS at {BASE_URL}: {exc.reason}") from exc


def invoke(name, args):
    if name == "jarvis_heartbeat":
        return call_api("/api/agent/v1/heartbeat")
    if name == "jarvis_get_context":
        return call_api("/api/agent/v1/context", {
            "project": args["project"],
            "query": args.get("query", ""),
            "limit": args.get("limit", 8),
        })
    if name == "jarvis_search_second_brain":
        return call_api("/api/agent/v1/knowledge/search", {
            "project": args["project"],
            "query": args["query"],
            "limit": args.get("limit", 6),
        })
    if name == "jarvis_propose_memory":
        return call_api("/api/agent/v1/memory/proposals", {
            "content": args["content"],
            "kind": args.get("kind", "fact"),
            "scope": "project",
            "project": args["project"],
            "task_id": args.get("source_task_id", ""),
            "confidence": args.get("confidence", 0.7),
            "tags": args.get("tags", []),
            "evidence": args.get("evidence", {}),
        })
    raise ValueError("Unknown tool: " + name)


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg):
    method = msg.get("method")
    request_id = msg.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": msg.get("params", {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "jarvis-shared-memory", "version": "0.2.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params", {})
        try:
            result = invoke(params.get("name", ""), params.get("arguments", {}))
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, default=str)}], "isError": False},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            }
    if request_id is not None:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}}
    return None


def main():
    for line in sys.stdin:
        msg = {}
        try:
            msg = json.loads(line)
            if isinstance(msg, dict):
                response = handle(msg)
                if response is not None:
                    send(response)
        except Exception as exc:
            if isinstance(msg, dict) and msg.get("id") is not None:
                send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": str(exc)}})


if __name__ == "__main__":
    main()
