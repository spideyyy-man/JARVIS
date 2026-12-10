from jarvis.evaluation import LIVE_PROBES, _final_integer, _json_answer, deterministic_suite, summarize


def test_deterministic_intelligence_suite_covers_core_brain(jarvis):
    results = deterministic_suite(jarvis)
    assert len(results) >= 6
    assert {row["category"] for row in results} >= {
        "memory", "tool_routing", "tool_reliability", "offline_fallback"
    }
    failures = [row for row in results if row["status"] != "passed"]
    assert not failures, failures


def test_evaluation_summary_reports_quality_and_latency():
    report = summarize([
        {"category": "memory", "status": "passed", "latency_ms": 10},
        {"category": "memory", "status": "failed", "latency_ms": 30},
        {"category": "tool_routing", "status": "timeout", "latency_ms": 100},
    ])
    assert report["score"] == 33
    assert report["passed"] == 1 and report["failed"] == 1 and report["errors_or_timeouts"] == 1
    assert report["latency_ms_p50"] == 30 and report["latency_ms_p95"] == 100
    assert report["categories"]["memory"]["total"] == 2


def test_live_probe_grade_checks_are_strict_and_grounded():
    assert _json_answer('{"answer":42,"unit":"items"}')
    assert not _json_answer('Here you go: {"answer":42,"unit":"items"}')
    assert len(LIVE_PROBES) == 3
    assert LIVE_PROBES[0]["check"]("58")
    assert not LIVE_PROBES[0]["check"]("72")
    assert LIVE_PROBES[2]["check"]("NOT SPECIFIED")
    assert not LIVE_PROBES[2]["check"]("Probably next week")


def test_runner_writes_report_without_touching_real_jarvis_database(monkeypatch, tmp_path):
    from conftest import run
    from jarvis import evaluation
    from jarvis.config import Settings

    settings = Settings(data_dir=tmp_path / ".jarvis", allowed_roots=[tmp_path], embedder="openai:test")
    monkeypatch.setattr(evaluation, "load_settings", lambda: settings)
    report_path = tmp_path / "reports" / "brain-eval.json"
    report = run(evaluation.run_evaluation(output=report_path))

    assert report["summary"]["score"] == 100
    assert report["configured_embedder"] == "openai:test"
    assert report["evaluation_embedder"] == "hashing-v1"
    assert report_path.is_file()
    assert not settings.db_path.exists()


def test_arithmetic_grader_accepts_worked_solution_but_checks_final_answer():
    assert _final_integer("8 x 9 = 72; 72 - 14 = 58") == 58
    assert _final_integer("8 x 9 = 72; final answer: 72") == 72
    assert _final_integer("No numeric answer") is None
