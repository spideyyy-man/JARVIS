"""Conservative two-brain request router.

The deterministic brain is allowed to handle only short, unambiguous, single-intent
commands. Everything involving planning, synthesis, multiple intents or uncertainty
stays with the configured main model/agent runtime.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

_COMPLEX = re.compile(
    r"\b(?:plan|planning|research|analy[sz]e|compare|comparison|evaluate|debug|"
    r"troubleshoot|implement|build|design|refactor|optimi[sz]e|recommend|explain|"
    r"why|how does|pros and cons|trade.?offs|step by step|workflow|project)\b",
    re.I,
)
_SEQUENTIAL = re.compile(
    r"\b(?:and then|then|after that|before|after|once|while|if|unless|until|"
    r"when|whenever|first|next|finally)\b",
    re.I,
)
_MULTI_ACTION = re.compile(
    r"\b(?:open|launch|close|create|make|write|edit|update|delete|remove|move|"
    r"copy|send|search|find|read|check|run|start|stop|install|configure|set|"
    r"turn|mute|lock|unlock|switch|organize|summari[sz]e)\b",
    re.I,
)


@dataclass(frozen=True)
class RouteDecision:
    mode: str  # fast | planner | offline
    complexity: int
    reason: str
    matched_tool: str | None = None

    @property
    def use_fast_path(self) -> bool:
        return self.mode == "fast"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def assess_route(
    text: str,
    *,
    primary_provider: str,
    enabled: bool,
    rule_hit: tuple | None,
    fast_talk_hit: str | None,
    not_fast: set[str] | frozenset[str],
) -> RouteDecision:
    """Choose a route without asking a model to classify the request."""
    clean = " ".join((text or "").split())
    words = clean.split()
    tool = rule_hit[1][0] if rule_hit else None

    if primary_provider == "offline":
        return RouteDecision("offline", 0, "No external planner is configured.", tool)
    if not enabled:
        return RouteDecision("planner", 0, "Fast path disabled by user setting.", tool)

    complexity = 0
    if len(words) > 14:
        complexity += 2
    if _COMPLEX.search(clean):
        complexity += 2
    if _SEQUENTIAL.search(clean):
        complexity += 2
    if len(_MULTI_ACTION.findall(clean)) > 1:
        complexity += 2

    candidate = bool(rule_hit and tool not in not_fast) or bool(fast_talk_hit and not rule_hit)
    if candidate and complexity == 0:
        why = f"Deterministic rule: {tool}." if tool else "Exact small-talk/time intent."
        return RouteDecision("fast", complexity, why, tool)

    if rule_hit and tool in not_fast:
        reason = f"{tool} requires retrieval or broader reasoning."
    elif complexity:
        reason = "Multi-step or synthesis signals; use the main planning brain."
    else:
        reason = "No sufficiently confident deterministic match; use the main planning brain."
    return RouteDecision("planner", complexity, reason, tool)
