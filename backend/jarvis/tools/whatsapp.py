"""WhatsApp messages to the owner's saved contacts, through the agent control plane's send-only gateway
(D:\\spideyy\\agent-control-plane, `/api/gateway/whatsapp/*`).

JARVIS never holds the OpenWA key: it has a gateway token that can only look up a contact by name and send one text to
one person the owner already has a one-to-one chat with (no groups, no new numbers, no reading chat contents; length and rate limits; the gateway logs
every attempt without the text). Every message is shown to the owner first - exact contact and exact text - and
`whatsapp_send` is never approvable "for the task" or trusted: each message needs its own "yes".
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ..security import Level, SecurityError
from .registry import Tool, ToolContext, ToolRegistry

GATEWAY = os.environ.get("JARVIS_WHATSAPP_GATEWAY", "http://127.0.0.1:8790")
TOKEN_FILE = os.environ.get("JARVIS_WHATSAPP_TOKEN_FILE", r"D:\spideyy\agent-control-plane\.private\jarvis-gateway.token")
NOT_SET_UP = ("WhatsApp isn't connected to me: the agent control plane (http://127.0.0.1:8790) must be running "
              "with the WhatsApp bridge paired.")


def _token() -> str:
    try:
        return Path(TOKEN_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _call(method: str, path: str, body: dict | None = None, timeout: float = 60) -> dict:
    token = _token()
    if not token:
        raise RuntimeError(NOT_SET_UP)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(GATEWAY + path, data=data, method=method,
                                 headers={"X-Gateway-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - loopback gateway
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error", "")
        except (ValueError, OSError):
            msg = ""
        raise RuntimeError(msg or f"The WhatsApp gateway refused the request ({e.code}).") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        if isinstance(e, TimeoutError) or isinstance(reason, TimeoutError) or "timed out" in str(reason):
            raise RuntimeError("WhatsApp is still loading your chat list (it can take a few minutes after a restart). "
                               "Try again shortly.") from e
        raise RuntimeError(NOT_SET_UP) from e


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", (s or "").lower()).strip()


def find_contacts(query: str) -> list[dict]:
    return _call("GET", "/api/gateway/whatsapp/contacts?" + urllib.parse.urlencode({"q": query[:80]})).get("matches", [])


def pick(query: str, matches: list[dict]) -> tuple[dict | None, str]:
    """The one contact meant, or None and why: an exact name wins; otherwise there must be exactly one match."""
    exact = [m for m in matches if _norm(m["name"]) == _norm(query)]
    if len(exact) == 1:
        return exact[0], ""
    if len(matches) == 1:
        return matches[0], ""
    if not matches:
        return None, f"No saved WhatsApp contact matches \"{query}\"."
    return None, f"Several contacts match \"{query}\": {', '.join(m['name'] for m in matches[:6])}. Say the full name."


def whatsapp_contacts(ctx: ToolContext, name: str) -> dict:
    return {"query": name, "matches": [m["name"] for m in find_contacts(name)]}


def whatsapp_send(ctx: ToolContext, contact: str, message: str) -> dict:
    target, why = pick(contact, find_contacts(contact))
    if not target:
        raise SecurityError(why)
    out = _call("POST", "/api/gateway/whatsapp/send", {"to": target["id"], "text": message, "source": "jarvis"})
    return {"sent_to": out.get("to", target["name"]), "chars": len(message)}


def _send_preview(a: dict) -> str:
    try:
        target, why = pick(a["contact"], find_contacts(a["contact"]))
    except RuntimeError as e:
        return f"NOT READY - {e}"
    if not target:
        return f"WILL NOT SEND - {why}"
    return f"SEND WHATSAPP MESSAGE\nTo: {target['name']}\n\n{a['message'][:1500]}"


def register(reg: ToolRegistry) -> None:
    reg.register(Tool("whatsapp_contacts", "Find people the user already has a WhatsApp chat with, by name.", {"name": {"type": "string"}},
                      whatsapp_contacts, required=["name"], timeout=60, untrusted_output=True))
    send = Tool("whatsapp_send", "Send a WhatsApp text message to someone the user already chats with, by name. "
                "Always shown to the user for approval first.", {"contact": {"type": "string"}, "message": {"type": "string"}},
                whatsapp_send, required=["contact", "message"], level=Level.CONFIRM, timeout=90, preview=_send_preview)
    send.grantable = False  # every message needs its own "yes"
    reg.register(send)
