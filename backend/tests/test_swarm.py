"""The swarm tool: parallel specialists, dependency order, no recursion, token-stable prompts."""
import asyncio

from conftest import make, run
from jarvis.llm.base import LLMResponse, ToolCall


class SwarmLLM:
    """Answers by what it is asked, so the order parallel workers run in does not matter."""
    name, model = "scripted", "scripted-1"

    def __init__(self, tasks):
        self.tasks, self.seen, self.live, self.peak = tasks, [], 0, 0

    async def complete(self, system, messages, tools, on_text=None, meta=None):
        self.seen.append({"agent": meta["agent"], "system": system, "tools": [t["name"] for t in tools],
                          "messages": [dict(m) for m in messages]})
        if meta["agent"] == "orchestrator":
            if messages[-1]["role"] == "user":
                return LLMResponse(tool_calls=[ToolCall("s1", "swarm", {"tasks": self.tasks})])
            return LLMResponse(text="merged")
        self.live += 1
        self.peak = max(self.peak, self.live)
        await asyncio.sleep(0.05)
        self.live -= 1
        return LLMResponse(text=f"{meta['agent']} done", usage={"input": 10, "output": 2})


def test_parallel_then_dependent_with_token_count(home, tmp_path):
    llm = SwarmLLM([{"agent": "monitoring", "task": "cpu"}, {"agent": "knowledge", "task": "notes"},
                    {"agent": "research", "task": "write it up", "depends_on": [1, 2]}])
    j = make(home, tmp_path, providers=[llm])
    assert run(j.chat("check everything", "c1"))["text"] == "merged"
    assert llm.peak == 2
    brief = [s for s in llm.seen if s["agent"] == "research"][0]["messages"][0]["content"]
    assert "[1] monitoring done" in brief and "[2] knowledge done" in brief
    assert all("swarm" not in s["tools"] and "delegate" not in s["tools"] for s in llm.seen if s["agent"] != "orchestrator")
    assert j.db.one("SELECT evaluation FROM tasks WHERE agent='monitoring'")["evaluation"]["tokens"] == {"input": 10, "output": 2}
    assert len({s["system"] for s in llm.seen if s["agent"] == "orchestrator"}) == 1


def test_hosted_model_gets_a_stable_full_tool_list(home, tmp_path):
    llm = SwarmLLM([{"agent": "monitoring", "task": "a"}, {"agent": "knowledge", "task": "b"}])
    llm.name = "anthropic"
    j = make(home, tmp_path, providers=[llm])
    run(j.chat("check everything", "c1"))
    first, second = [s["tools"] for s in llm.seen if s["agent"] == "orchestrator"]
    assert first == second and len(first) > j.settings.max_tools


def test_dependents_of_a_task_awaiting_approval_do_not_run(home, tmp_path):
    class Writes(SwarmLLM):
        async def complete(self, system, messages, tools, on_text=None, meta=None):
            if meta["agent"] == "computer" and messages[-1]["role"] == "user":
                return LLMResponse(tool_calls=[ToolCall("w1", "write_file", {"path": str(home / "a.txt"), "content": "x"})])
            return await super().complete(system, messages, tools, on_text, meta)

    llm = Writes([{"agent": "computer", "task": "write a.txt"}, {"agent": "knowledge", "task": "index it", "depends_on": [1]}])
    j = make(home, tmp_path, providers=[llm])
    reply = run(j.chat("write and index", "c1"))
    assert reply["pending_approvals"] and not (home / "a.txt").exists()
    assert not [s for s in llm.seen if s["agent"] == "knowledge"]
