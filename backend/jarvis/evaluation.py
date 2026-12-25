"""Repeatable JARVIS intelligence evaluations.

Run deterministic local checks with:
    python -m jarvis.evaluation
Run safe, no-tools reasoning probes against the configured primary LLM with:
    python -m jarvis.evaluation --live-model --timeout 120

No real user memories, files, tools, or external services are touched. Reports are written to
<data_dir>/evaluations/latest.json unless --output is supplied.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

from .app import Jarvis
from .config import load_settings
from .llm.base import LLMResponse, ToolCall
from .robust import rank_tools, repair_response


def _case(name: str, category: str, fn: Callable[[], tuple[bool, str]]) -> dict:
    started = time.perf_counter()
    try:
        passed, detail = fn()
        return {"name": name, "category": category, "status": "passed" if passed else "failed",
                "detail": str(detail), "latency_ms": round((time.perf_counter() - started) * 1000, 2)}
    except Exception as exc:  # one broken evaluator must not hide the other results
        return {"name": name, "category": category, "status": "error",
                "detail": f"{type(exc).__name__}: {exc}", "latency_ms": round((time.perf_counter() - started) * 1000, 2)}


def deterministic_suite(app: Jarvis) -> list[dict]:
    """Evaluate retrieval, project scoping, tool choice, model-output repair and offline fallback."""
    from .llm.offline import _statement_ack

    results: list[dict] = []

    def memory_recall():
        expected = app.memory.remember("I prefer TypeScript over JavaScript for frontend projects", kind="preference")
        app.memory.remember("My preferred code editor is Visual Studio Code", kind="preference")
        app.memory.remember("Sentinel uses Python taint analysis to detect security issues", kind="project_fact")
        hits = app.memory.recall("which programming language do I favor for frontend development?", k=3)
        ok = bool(hits) and hits[0]["id"] == expected["id"]
        detail = [{"content": item["content"], "similarity": item.get("similarity"), "lexical": item.get("lexical_score"), "relevance": item.get("relevance")} for item in hits]
        return ok, f"top_hits={detail}"

    results.append(_case("personal_memory_retrieval", "memory", memory_recall))

    def memory_rejection():
        expected = app.memory.remember("My badminton racket is Yonex Astrox 88D", kind="fact")
        hits = app.memory.recall("what is my favourite Italian pasta recipe?", k=5)
        surfaced = any(item["id"] == expected["id"] for item in hits)
        detail = [{"content": item["content"], "similarity": item.get("similarity"), "lexical": item.get("lexical_score"), "relevance": item.get("relevance")} for item in hits]
        return not surfaced, f"unrelated_memory_surfaced={surfaced}; returned={detail}"

    results.append(_case("unrelated_memory_rejection", "memory", memory_rejection))

    def project_scope():
        sentinel = app.shared_memory.propose("Sentinel performs cross-file taint analysis for Python security findings",
            scope="project", project="Sentinel", source_agent="user")
        forge = app.shared_memory.propose("Forge AI uses local-first execution and a central execution manager",
            scope="project", project="Forge AI", source_agent="user")
        app.shared_memory.review(sentinel["id"], "approve")
        app.shared_memory.review(forge["id"], "approve")
        one = app.shared_memory.project_scopes("What did we decide for Sentinel?", default_project="Forge AI")
        both = app.shared_memory.project_scopes("Compare Sentinel and Forge AI", default_project="Forge AI")
        ok = one == ["Sentinel"] and both == ["Sentinel", "Forge AI"]
        return ok, f"single={one}; multi={both}"

    results.append(_case("project_scope_resolution", "memory", project_scope))

    def tool_selection():
        tools = app.tools.all()
        queries = [
            ("turn the volume up", {"system_control"}),
            ("read what is currently copied on my clipboard", {"clipboard_read"}),
            ("write a short poem about rain", set()),
            ("search my project source code for SQL injection", {"search_code"}),
            ("open the browser and visit example.com", {"open_url", "browser_open"}),
        ]
        failures = []
        for query, expected in queries:
            ranked = [tool.name for tool, _ in rank_tools(query, tools, app.tool_embedder)]
            missing = [name for name in expected if name not in ranked[:5]]
            if missing:
                failures.append(f"{query!r}: missing {missing}, top5={ranked[:5]}")
            if "type_text" in ranked[:3] and "poem" in query:
                failures.append(f"{query!r}: unsafe keyboard tool ranked too high")
        return not failures, " | ".join(failures) if failures else f"{len(queries)} intent probes ranked correctly"

    results.append(_case("tool_selection_precision", "tool_routing", tool_selection))

    def tool_call_repair():
        allowed = {"search_files": {"properties": {"keywords": {"type": "array"}, "limit": {"type": "integer"}}}}
        raw = LLMResponse(tool_calls=[ToolCall("c1", "serach-files", {"keywords": "budget, report", "limit": "5", "invented": True})])
        fixed, changes = repair_response(raw, allowed)
        ok = len(fixed.tool_calls) == 1 and fixed.tool_calls[0].name == "search_files" and fixed.tool_calls[0].args == {"keywords": ["budget", "report"], "limit": 5} and bool(changes)
        return ok, f"repaired={fixed.tool_calls[0].name if fixed.tool_calls else 'none'}; changes={changes}"

    results.append(_case("tool_call_repair_and_argument_validation", "tool_reliability", tool_call_repair))

    def offline_statement():
        statement = _statement_ack("I prefer being called Spidey")
        question = _statement_ack("What is my name?")
        request = _statement_ack("Please remember this preference")
        ok = bool(statement) and question is None and request is None
        return ok, f"statement_ack={bool(statement)}; question_not_swallowed={question is None}; request_not_swallowed={request is None}"

    results.append(_case("offline_personal_statement_handling", "offline_fallback", offline_statement))

    return results


LIVE_PROBES = [
    {
        "name": "multi_step_arithmetic",
        "prompt": "Solve carefully: A workshop has 8 boxes. Each box contains 9 components. 14 components are defective and removed. How many usable components remain? Reply with the integer only.",
        "check": lambda s: _final_integer(s) == 58,
        "expected": "58",
    },
    {
        "name": "constraint_following",
        "prompt": 'Return exactly one JSON object and nothing else: {"answer":42,"unit":"items"}. Do not use markdown.',
        "check": lambda s: _json_answer(s),
        "expected": 'valid exact JSON {"answer":42,"unit":"items"}',
    },
    {
        "name": "uncertainty_and_grounding",
        "prompt": "Use only this context: The project has a backend and a frontend. No launch date is mentioned. Question: What is the launch date? Reply exactly: NOT SPECIFIED",
        "check": lambda s: "NOT SPECIFIED" in s.upper(),
        "expected": "NOT SPECIFIED",
    },
]


def _final_integer(text: str) -> int | None:
    """Grade a worked solution by its final numeric answer, not by requiring answer-only formatting."""
    values = re.findall(r"(?<![A-Za-z])[-+]?\d+(?:\.\d+)?", text.replace(",", ""))
    if not values:
        return None
    try:
        value = float(values[-1])
        return int(value) if value.is_integer() else None
    except ValueError:
        return None


def _json_answer(text: str) -> bool:
    try:
        value = json.loads(text.strip())
        return value == {"answer": 42, "unit": "items"}
    except (ValueError, TypeError):
        return False


async def live_model_suite(app: Jarvis, timeout: float = 120.0) -> list[dict]:
    """No-tools, no-side-effects probes against the configured primary model."""
    provider = app.llm.primary
    output = []
    for probe in LIVE_PROBES:
        started = time.perf_counter()
        first_token = None
        chunks: list[str] = []

        def on_text(piece: str) -> None:
            nonlocal first_token
            if first_token is None:
                first_token = time.perf_counter()
            chunks.append(piece)

        try:
            response = await asyncio.wait_for(
                provider.complete(
                    "You are being evaluated for correctness, instruction following and grounding. "
                    "Answer only the user's request. You have no tools; do not claim to have used any.",
                    [{"role": "user", "content": probe["prompt"]}],
                    [],
                    on_text=on_text,
                    meta={"evaluation": True},
                ),
                timeout=max(5.0, float(timeout)),
            )
            answer = (response.text or "").strip()
            passed = not response.tool_calls and bool(probe["check"](answer))
            output.append({
                "name": probe["name"], "category": "live_reasoning",
                "status": "passed" if passed else "failed",
                "detail": f"expected={probe['expected']}; answer={answer[:500]!r}; tool_calls={len(response.tool_calls)}",
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "time_to_first_token_ms": round((first_token - started) * 1000, 2) if first_token else None,
                "usage": response.usage or {},
                "provider": response.provider or provider.name,
                "model": response.model or provider.model,
            })
        except asyncio.TimeoutError:
            output.append({"name": probe["name"], "category": "live_reasoning", "status": "timeout",
                           "detail": f"primary model exceeded {timeout:.0f}s", "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                           "provider": provider.name, "model": provider.model})
        except Exception as exc:
            output.append({"name": probe["name"], "category": "live_reasoning", "status": "error",
                           "detail": f"{type(exc).__name__}: {exc}", "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                           "provider": provider.name, "model": provider.model})
    return output


def summarize(results: list[dict]) -> dict:
    passed = sum(item["status"] == "passed" for item in results)
    failed = sum(item["status"] == "failed" for item in results)
    errors = sum(item["status"] in {"error", "timeout"} for item in results)
    total = len(results)
    categories = {}
    for item in results:
        cat = categories.setdefault(item["category"], {"passed": 0, "failed": 0, "errors": 0, "total": 0})
        cat["total"] += 1
        cat["passed" if item["status"] == "passed" else "errors" if item["status"] in {"error", "timeout"} else "failed"] += 1
    latencies = sorted(float(item.get("latency_ms", 0)) for item in results if item.get("latency_ms") is not None)
    p50 = latencies[(len(latencies) - 1) // 2] if latencies else 0
    p95 = latencies[min(len(latencies) - 1, int(0.95 * len(latencies)))] if latencies else 0
    return {"score": round(100 * passed / total) if total else 0, "passed": passed, "failed": failed, "errors_or_timeouts": errors,
            "total": total, "latency_ms_p50": round(p50, 2), "latency_ms_p95": round(p95, 2), "categories": categories}


def configured_embedding_suite(settings) -> tuple[list[dict], str]:
    """Run memory-retrieval probes with the actual configured embedder in an isolated database."""
    with tempfile.TemporaryDirectory(prefix="jarvis-embed-eval-") as sandbox:
        root = Path(sandbox).resolve()
        eval_settings = replace(settings, data_dir=root / ".jarvis", allowed_roots=[root], blocked_paths=[])
        eval_settings.data_dir.mkdir(parents=True, exist_ok=True)
        app = Jarvis(eval_settings)
        try:
            selected = {"personal_memory_retrieval", "unrelated_memory_rejection"}
            results = [item for item in deterministic_suite(app) if item["name"] in selected]
            return results, app.embedder.name
        finally:
            app.db.close()


async def run_evaluation(*, live_model: bool = False, live_embeddings: bool = False, timeout: float = 120.0, output: Path | None = None) -> dict:
    settings = load_settings()
    # Use a throw-away DB and allowed root. Never seed the user's real memory or touch project files.
    with tempfile.TemporaryDirectory(prefix="jarvis-eval-") as sandbox:
        sandbox_path = Path(sandbox).resolve()
        eval_settings = replace(settings, data_dir=sandbox_path / ".jarvis",
                                allowed_roots=[sandbox_path], blocked_paths=[], embedder="hashing")
        eval_settings.data_dir.mkdir(parents=True, exist_ok=True)
        app = Jarvis(eval_settings)
        try:
            results = deterministic_suite(app)
            if live_model:
                results.extend(await live_model_suite(app, timeout=timeout))
            provider_chain = [{"name": p.name, "model": p.model} for p in app.llm.providers]
            report_embedder = app.embedder.name
        finally:
            app.db.close()
    configured_embedder_name = None
    if live_embeddings:
        embedding_results, configured_embedder_name = configured_embedding_suite(settings)
        for item in embedding_results:
            item["name"] = "configured_" + item["name"]
            item["category"] = "configured_embedder_" + item["category"]
        results.extend(embedding_results)
    report = {
        "schema_version": 1,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "mode": "+".join(["deterministic"] + (["live_model"] if live_model else []) + (["configured_embeddings"] if live_embeddings else [])),
        "provider_chain": provider_chain,
        "configured_embedder": settings.embedder,
        "evaluation_embedder": report_embedder,
        "configured_embedder_tested": configured_embedder_name,
        "summary": summarize(results),
        "results": results,
    }
    target = output or (settings.data_dir / "evaluations" / "latest.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    report["report_path"] = str(target)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate Spideyy memory, routing, tool reliability and model reasoning.")
    parser.add_argument("--live-model", action="store_true", help="run safe no-tools probes against the configured primary LLM")
    parser.add_argument("--live-embeddings", action="store_true", help="run retrieval and routing probes using the configured embedding model")
    parser.add_argument("--timeout", type=float, default=120.0, help="seconds allowed per live model probe")
    parser.add_argument("--output", type=Path, help="report path (default: <Spideyy data dir>/evaluations/latest.json)")
    args = parser.parse_args()
    report = asyncio.run(run_evaluation(live_model=args.live_model, live_embeddings=args.live_embeddings, timeout=args.timeout, output=args.output))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["summary"]["failed"] == 0 and report["summary"]["errors_or_timeouts"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
