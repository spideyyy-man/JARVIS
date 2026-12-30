"""Register Claude Code with the local JARVIS gateway and save its token in Windows Credential Manager."""
from __future__ import annotations
import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from jarvis.config import load_settings  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--projects", nargs="+", required=True, help="Exact JARVIS project scopes, e.g. 'Forge AI' EDIT2")
    args = parser.parse_args()

    try:
        import keyring
        from keyring.backends.fail import Keyring as FailKeyring
        if isinstance(keyring.get_keyring(), FailKeyring):
            raise RuntimeError("No secure Windows Credential Manager backend is available; refusing to create a token that cannot be stored safely.")
    except ImportError as exc:
        raise RuntimeError("The backend keyring dependency is missing. Install the JARVIS backend dependencies first.") from exc

    settings = load_settings(ROOT / "backend" / ".env")
    owner_token = settings.api_token()
    payload = {
        "id": "claude-code", "name": "Claude Code", "kind": "coding",
        "projects": args.projects, "capabilities": ["coding", "git", "testing", "documentation", "research"],
    }
    request = urllib.request.Request(
        f"http://{settings.host}:{settings.port}/api/external-agents/register",
        data=json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + owner_token, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            created = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read(4000).decode("utf-8", "replace")
        raise RuntimeError(f"JARVIS returned HTTP {exc.code}: {detail}") from exc

    keyring.set_password("jarvis-agent", "claude-code", created["token"])
    print("Claude Code registered. Agent token stored in Windows Credential Manager.")
    print("Authorized projects: " + ", ".join(created["agent"]["projects"]))
    print("Next: add the JARVIS MCP server to Claude Code using the command in integrations/claude-code/README.md.")


if __name__ == "__main__":
    main()
