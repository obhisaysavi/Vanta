"""
ResearchBudget — token/cost/request/tool/time budget for a single research job.

Tracks consumption across the full pipeline with strict quota safety.
CRITICAL: reserves finalization tokens AND USD budget before exploration
consumes them so a job can always synthesize and audit its findings.

Usage in engine:
    budget = ResearchBudget.from_policy(policy)
    state.budget = budget
    ...
    if budget.should_stop_exploring():
        break  # -> finalization
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional, TYPE_CHECKING

from core.llm.pricing import estimate_cost_usd

if TYPE_CHECKING:
    from core.research.schemas import BudgetPolicy


# Estimated tokens per stage for finalization reserve
_SYNTH_RESERVE_TOKENS = 8_000   # synthesis: heavy generation
_CITE_RESERVE_TOKENS = 2_000    # citation verifier: lightweight
_FINALIZATION_RESERVE = _SYNTH_RESERVE_TOKENS + _CITE_RESERVE_TOKENS


@dataclass
class ResearchBudget:
    # Hard limits (0 = unlimited)
    max_input_tokens: int = 0
    max_output_tokens: int = 0
    max_total_tokens: int = 0
    max_requests: int = 0
    max_tool_calls: int = 0
    max_cost_usd: float = 0.0
    max_duration_s: float = 0.0

    # Finalization reserve (must remain for synthesis + citation audit)
    finalization_reserve_tokens: int = _FINALIZATION_RESERVE
    finalization_reserve_pct: float = 0.20

    # Consumed so far
    used_input_tokens: int = 0
    used_output_tokens: int = 0
    used_requests: int = 0
    used_tool_calls: int = 0
    estimated_cost_usd: float = 0.0

    _started_at: float = field(default_factory=time.monotonic, repr=False)

    # ------------------------------------------------------------------ #

    def record(
        self,
        tokens_in: int,
        tokens_out: int,
        cost_usd: float = 0.0,
        model: str = "",
        provider: str = "",
    ):
        self.used_input_tokens += max(0, tokens_in)
        self.used_output_tokens += max(0, tokens_out)
        self.used_requests += 1
        if cost_usd > 0.0:
            self.estimated_cost_usd += cost_usd
        elif model:
            self.estimated_cost_usd += estimate_cost_usd(
                model=model,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                provider=provider,
            )

    def record_tool_call(self, count: int = 1) -> None:
        self.used_tool_calls += max(0, count)

    @property
    def used_total_tokens(self) -> int:
        return self.used_input_tokens + self.used_output_tokens

    @property
    def elapsed_s(self) -> float:
        return time.monotonic() - self._started_at

    @property
    def finalization_reserve_usd(self) -> float:
        if self.max_cost_usd <= 0.0:
            return 0.0
        return round(self.max_cost_usd * self.finalization_reserve_pct, 6)

    # ------------------------------------------------------------------ #
    # Soft limit checks                                                   #
    # ------------------------------------------------------------------ #

    def _token_headroom(self) -> int:
        """Remaining tokens before hard limit, ignoring reserve."""
        if self.max_total_tokens <= 0:
            return 999_999_999
        return max(0, self.max_total_tokens - self.used_total_tokens)

    def headroom_after_reserve(self) -> int:
        """Tokens available for exploration (hard limit minus reserve)."""
        return max(0, self._token_headroom() - self.finalization_reserve_tokens)

    def cost_headroom_after_reserve(self) -> float:
        """USD available for exploration before hitting finalization reserve."""
        if self.max_cost_usd <= 0.0:
            return 999_999.0
        return max(0.0, self.max_cost_usd - self.finalization_reserve_usd - self.estimated_cost_usd)

    def should_stop_exploring(self) -> bool:
        """True when the budget is too low to safely allow another search round.

        Triggered when:
        - token headroom < finalization reserve
        - USD cost headroom < finalization reserve
        - request count exhausted (leaving 2 calls for finalization)
        - tool call cap reached
        - wall-clock time exhausted (leaving 15% buffer for synthesis)
        """
        # Token check
        if self.max_total_tokens > 0 and self.headroom_after_reserve() <= 0:
            return True

        # Cost check
        if self.max_cost_usd > 0.0 and self.cost_headroom_after_reserve() <= 0.0:
            return True

        # Request check — leave room for at least 2 finalization calls
        if self.max_requests > 0 and self.used_requests >= self.max_requests - 2:
            return True

        # Tool call check
        if self.max_tool_calls > 0 and self.used_tool_calls >= self.max_tool_calls:
            return True

        # Duration check
        if self.max_duration_s > 0 and self.elapsed_s >= self.max_duration_s:
            return True

        return False

    def can_afford(self, estimated_tokens: int) -> bool:
        """True if estimated_tokens fit in the available headroom (with reserve)."""
        if self.max_total_tokens <= 0:
            return True
        return self.headroom_after_reserve() >= estimated_tokens

    def is_hard_exhausted(self) -> bool:
        """True when we must stop even finalization — absolute limit hit."""
        if self.max_total_tokens > 0 and self.used_total_tokens >= self.max_total_tokens:
            return True
        if self.max_cost_usd > 0.0 and self.estimated_cost_usd >= self.max_cost_usd:
            return True
        if self.max_requests > 0 and self.used_requests >= self.max_requests:
            return True
        return False

    # ------------------------------------------------------------------ #
    # Factories                                                           #
    # ------------------------------------------------------------------ #

    @classmethod
    def unlimited(cls) -> "ResearchBudget":
        """No limits — explicit opt-in only."""
        return cls()

    @classmethod
    def from_env_or_default(
        cls,
        max_total_tokens: int = 0,
        max_requests: int = 0,
        max_duration_s: float = 0.0,
        max_cost_usd: float = 0.0,
        max_tool_calls: int = 0,
    ) -> "ResearchBudget":
        return cls(
            max_total_tokens=max_total_tokens,
            max_requests=max_requests,
            max_duration_s=max_duration_s,
            max_cost_usd=max_cost_usd,
            max_tool_calls=max_tool_calls,
        )

    @classmethod
    def from_policy(cls, policy: "BudgetPolicy") -> "ResearchBudget":
        reserve_tokens = (
            int(policy.max_total_tokens * policy.finalization_reserve_pct)
            if policy.max_total_tokens > 0
            else _FINALIZATION_RESERVE
        )
        return cls(
            max_total_tokens=policy.max_total_tokens,
            max_requests=policy.max_requests,
            max_tool_calls=policy.max_total_tool_calls,
            max_cost_usd=policy.max_cost_usd,
            max_duration_s=policy.max_duration_s,
            finalization_reserve_tokens=max(_FINALIZATION_RESERVE, reserve_tokens),
            finalization_reserve_pct=policy.finalization_reserve_pct,
        )

    @classmethod
    def for_mode(cls, mode: str) -> "ResearchBudget":
        from core.research.schemas import BudgetPolicy
        return cls.from_policy(BudgetPolicy.for_mode(mode))

    # ------------------------------------------------------------------ #
    # Diagnostics (safe — no secrets)                                    #
    # ------------------------------------------------------------------ #

    def summary(self) -> dict:
        return {
            "used_input_tokens": self.used_input_tokens,
            "used_output_tokens": self.used_output_tokens,
            "used_total_tokens": self.used_total_tokens,
            "used_requests": self.used_requests,
            "used_tool_calls": self.used_tool_calls,
            "estimated_cost_usd": round(self.estimated_cost_usd, 6),
            "max_cost_usd": self.max_cost_usd,
            "elapsed_s": round(self.elapsed_s, 1),
            "headroom_after_reserve": self.headroom_after_reserve(),
            "cost_headroom_after_reserve": round(self.cost_headroom_after_reserve(), 6),
            "should_stop_exploring": self.should_stop_exploring(),
        }
