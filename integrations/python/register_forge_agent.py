"""Register Forge AI as a scoped JARVIS worker and store its token in Windows Credential Manager."""
from __future__ import annotations
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from jarvis.config import load_settings  # noqa: E402


def main():
    import keyring
    from keyring.backends.fail import Keyring as FailKeyring

    if isinstance(keyring.get_keyring(), FailKeyring):
        raise RuntimeError("No secure Windows Credential Manager backend is available; refusing to store the agent token unsafely.")

    settings = load_settings(ROOT / "backend" / ".env")
    owner_token = settings.api_token()
    payload = {
        "id": "forge-ai", "name": "Forge AI", "kind": "coding",
        "projects": ["Forge AI"],
        "capabilities": ["coding", "git", "testing", "documentation", "research"],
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

    keyring.set_password("jarvis-agent", "forge-ai", created["token"])
    print("Forge AI registered. Agent token stored in Windows Credential Manager.")
    print("Project scope: " + ", ".join(created["agent"]["projects"]))
    print("No credential was written to the Forge repository.")
    

if __name__ == "__main__":
    main()
