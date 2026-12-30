# Python worker memory integration

Use jarvis_agent_client.py from Forge AI or another agent runtime. It uses only the Python standard library.

```python
from jarvis_agent_client import JarvisAgentClient

jarvis = JarvisAgentClient()  # reads JARVIS_AGENT_TOKEN
jarvis.heartbeat()

context = jarvis.get_context("Forge AI", "repository architecture and current decisions")
print(context["memories"])
print(context["agent_activity"])  # read-only projection of the shared JSONL ledger

proposal = jarvis.propose_memory(
    "A durable, verified project fact",
    project="Forge AI",
    kind="fact",
    evidence={"artifact": "docs/architecture.md"},
)
print(proposal["status"])  # proposed; owner review is required
```

Set JARVIS_BASE_URL only if the gateway is not at http://127.0.0.1:8765. Store each worker's token in its own OS secret store; do not place tokens in source files, prompts or Git.

## Contract

- The owner delegates work directly in the agent's own environment.
- JARVIS provides scoped, approved memory and accepts proposals.
- Agent progress is reported through the existing device-wide JSONL ledger, not a JARVIS event API.
- JARVIS does not create or distribute tasks, and agents cannot claim work from it.
