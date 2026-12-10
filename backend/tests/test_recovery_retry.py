from conftest import run
from jarvis.tools.registry import Tool


def test_unreviewed_operation_is_not_retried(jarvis):
    attempts = []
    def uncertain(ctx):
        attempts.append(1)
        raise RuntimeError("unknown outcome")
    jarvis.tools.register(Tool("uncertain_probe", "test", {}, uncertain))
    wf = jarvis.automation.create("guard", {"type": "manual"}, [
        {"tool": "uncertain_probe", "retries": 5, "retry_delay": 0}])
    result = run(jarvis.automation.run(wf["id"]))
    assert result["status"] == "failed"
    assert len(attempts) == 1
    assert "disabled" in result["log"][0]["retry_policy"]


def test_retry_budget_is_bounded(jarvis):
    attempts = []
    def safe_probe(ctx):
        attempts.append(1)
        raise RuntimeError("temporary error")
    jarvis.tools.register(Tool("safe_probe", "test", {}, safe_probe, retry_safe=True))
    wf = jarvis.automation.create("guard", {"type": "manual"}, [
        {"tool": "safe_probe", "retries": 5, "retry_delay": 0}])
    result = run(jarvis.automation.run(wf["id"]))
    assert result["status"] == "failed"
    assert len(attempts) == 6
