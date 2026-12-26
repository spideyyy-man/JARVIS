"""Provider-neutral LLM interface plus the failover router.

Neutral message format (what agents build and what every provider adapter consumes):
  {"role": "user", "content": str}
  {"role": "assistant", "content": str, "tool_calls": [ToolCall], "raw": <provider blocks>, "provider": str}
  {"role": "tool", "results": [{"id", "name", "content", "is_error"}]}
"""
from __future__ import annotations

import asyncio
import contextvars
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

OnText = Callable[[str], None]
# Set for the duration of one turn to pin it to a provider (the instant rule-engine "fast path").
# A ContextVar is inherited by the sub-agent tasks a turn spawns, and is invisible to other turns.
FORCE_PROVIDER: contextvars.ContextVar[str | None] = contextvars.ContextVar("jarvis_force_provider", default=None)
# (providers in the order chosen for this turn, is it a big job) - see byok.plan. None = the router's own order.
PLAN: contextvars.ContextVar[tuple[list, bool] | None] = contextvars.ContextVar("jarvis_plan", default=None)


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"
    raw: Any = None
    provider: str = ""
    model: str = ""
    usage: dict = field(default_factory=dict)

    def as_message(self) -> dict:
        return {"role": "assistant", "content": self.text, "tool_calls": self.tool_calls, "raw": self.raw, "provider": self.provider}


class LLMError(Exception):
    def __init__(self, message: str, retryable: bool = False, status: int = 0, retry_after: float = 0.0):
        super().__init__(message)
        self.retryable, self.status, self.retry_after = retryable, status, retry_after


class LLMProvider(Protocol):
    name: str
    model: str

    async def complete(self, system: str, messages: list[dict], tools: list[dict], on_text: OnText | None = None, meta: dict | None = None) -> LLMResponse: ...


def _label(provider) -> str | None:
    return getattr(provider, "label", provider.name) if provider else None


class LLMRouter:
    """Tries providers in order. Retryable errors are retried with backoff; anything else (auth,
    bad request, exhausted retries) fails over to the next provider. The offline provider is always
    last, so the assistant degrades instead of dying when an API is down."""

    def __init__(self, providers: list[LLMProvider], on_event: Callable[..., None] | None = None, retries: int = 2, backoff: float = 0.5, cooldown: float = 60.0, timeout: float = 300.0):
        self.providers, self.on_event, self.retries, self.backoff = providers, on_event, retries, backoff
        self.last_used: str = providers[0].name if providers else ""
        self.failures: list[dict] = []
        self.cooldown, self.timeout = cooldown, timeout
        self._down_until: dict[int, float] = {}  # per provider object (several are named "cloud"). circuit breaker: skip a failed provider for a while
        self._limited: dict[int, int] = {}  # "limit reached" answers in a row, per provider object
        self.on_result: Callable[..., None] | None = None  # (provider, seconds, error or None) after every call

    @property
    def primary(self) -> LLMProvider:
        return self.providers[0]

    @property
    def local(self) -> LLMProvider:
        """The model on this computer, wherever it stands in the order (the first provider when there is none)."""
        return next((p for p in self.providers if p.name == "openai_compat"), self.providers[0])

    def order(self) -> list[LLMProvider]:
        plan = PLAN.get()
        return plan[0] if plan else self.providers

    def rest_left(self, provider: LLMProvider) -> float:
        """Seconds until a provider that failed is tried again."""
        return max(0.0, self._down_until.get(id(provider), 0) - time.monotonic())

    def wake_all(self) -> None:
        self._down_until.clear()
        self._limited.clear()

    def _rest(self, provider: LLMProvider, error: Exception) -> None:
        status, wait = getattr(error, "status", 0), self.cooldown
        if status in (401, 402, 403):  # a refused key or an empty account does not mend itself in a minute
            wait = 3600.0
        elif status == 429:  # as long as the service says, else twice as long each time
            n = self._limited[id(provider)] = self._limited.get(id(provider), 0) + 1
            wait = min(max(getattr(error, "retry_after", 0.0), self.cooldown * 2 ** min(n - 1, 6)), 6 * 3600)
        self._down_until[id(provider)] = time.monotonic() + wait

    def _done(self, provider: LLMProvider, seconds: float, error: Exception | None) -> None:
        if self.on_result:
            self.on_result(provider, seconds, error)

    def current(self) -> LLMProvider:
        """The provider the next call will try first."""
        forced = FORCE_PROVIDER.get()
        chain = self.order()
        for index, provider in enumerate(chain):
            if forced and provider.name != forced:
                continue
            if index == len(chain) - 1 or not self.rest_left(provider):
                return provider
        return chain[-1]

    async def complete(self, system: str, messages: list[dict], tools: list[dict], on_text: OnText | None = None, meta: dict | None = None) -> LLMResponse:
        last_error: Exception | None = None
        forced, chain = FORCE_PROVIDER.get(), self.order()
        for index, provider in enumerate(chain):
            if forced and provider.name != forced and any(p.name == forced for p in chain):
                continue
            is_last = index == len(chain) - 1
            if not is_last and self.rest_left(provider):
                continue  # recently failed: do not make every call of this turn wait on it again
            after = chain[index + 1] if not is_last else None
            spare = any(p.name != "offline" and not self.rest_left(p) for p in chain[index + 1:])  # another AI is ready
            for attempt in range(self.retries + 1):
                t0 = time.monotonic()
                try:
                    resp = await asyncio.wait_for(provider.complete(system, messages, tools, on_text, meta), self.timeout)
                    self.last_used = provider.name
                    self._limited.pop(id(provider), None)
                    self._done(provider, resp.usage.get("first_token") or time.monotonic() - t0, None)
                    return resp
                except asyncio.CancelledError:
                    raise
                except asyncio.TimeoutError:
                    last_error = LLMError(f"{provider.name} did not answer within {self.timeout:.0f}s")
                    self.failures.append({"provider": provider.name, "error": str(last_error), "retried": False})
                    if self.on_event:
                        self.on_event("llm.failover", provider=provider.name, label=_label(provider), error=str(last_error), retrying=False,
                                      next=after.name if after else None, next_label=_label(after))
                    self._rest(provider, last_error)
                    self._done(provider, 0, last_error)
                    break
                except Exception as e:
                    last_error = e
                    # with another AI ready, asking it is quicker than waiting for this one to recover
                    retryable = getattr(e, "retryable", False) and attempt < self.retries and not spare
                    self.failures.append({"provider": provider.name, "error": f"{type(e).__name__}: {e}"[:300], "retried": retryable})
                    if self.on_event:
                        nxt = provider if retryable else after
                        self.on_event("llm.failover", provider=provider.name, label=_label(provider), error=str(e)[:300], retrying=retryable,
                                      next=nxt.name if nxt else None, next_label=_label(nxt),
                                      quiet=spare and getattr(e, "status", 0) == 429)  # a used-up free limit is routine
                    if not retryable:
                        self._rest(provider, e)
                        self._done(provider, 0, e)
                        break
                    await asyncio.sleep(self.backoff * (2 ** attempt))
        raise LLMError(f"All language-model providers failed. Last error: {last_error}")
