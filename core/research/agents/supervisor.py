"""
SupervisorAgent — Lead Multi-Agent Orchestrator for Vanta Deep Research.

Responsibilities:
- Maps ResearchPlan search tracks & GapAnalysis follow-ups to specialist SubAgentAssignments.
- Dynamically throttles parallel fan-out using RateLimiter AIMD effective_concurrency
  so parallel sub-agents never exhaust API RPM/TPM quotas.
- Collects condensed ResearchNotes from isolated sub-agent runs with graceful degradation.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

from core.llm.budget import ResearchBudget
from core.llm.client import LLMClient
from core.llm.errors import BudgetExhaustedError, QuotaExhaustedError
from core.research.schemas import (
    BudgetPolicy,
    GapAnalysis,
    ResearchNote,
    SubAgentAssignment,
    SubAgentRole,
)
from core.research.state import ResearchState
from core.research.subagents.runner import SharedDedupeGuard, run_specialist_subagent
from integrations.fetcher import fetch_url
from integrations.searxng import search_searxng

logger = logging.getLogger(__name__)

# Deterministic role rotation for Round 1 track coverage (saves an LLM call)
_ROUND1_ROLE_ROTATION: list[SubAgentRole] = [
    SubAgentRole.GENERAL,
    SubAgentRole.EVIDENCE_HUNTER,
    SubAgentRole.MECHANISM,
    SubAgentRole.SKEPTIC,
    SubAgentRole.DOMAIN_SPECIALIST,
]


class SupervisorAgent:
    """Lead orchestrator dispatching parallel specialist sub-agents under hard budgets."""

    def __init__(self, llm: LLMClient):
        self.llm = llm

    def effective_parallelism(self, policy: BudgetPolicy) -> int:
        """Compute quota-safe concurrency using RateLimiter's AIMD throttle factor."""
        base = max(1, policy.max_parallel_subagents)
        gateway = getattr(self.llm, "_gateway", None)
        limiter = getattr(gateway, "_rate_limiter", None) if gateway else None
        cred_id = getattr(self.llm, "_credential_id", "")
        if limiter and isinstance(cred_id, str) and cred_id and hasattr(limiter, "effective_concurrency"):
            val = limiter.effective_concurrency(cred_id, base)
            if asyncio.iscoroutine(val):
                val.close()
            elif isinstance(val, int):
                return max(1, min(base, val))
        return base

    def plan_assignments(
        self,
        state: ResearchState,
        policy: BudgetPolicy,
        gap_analysis: Optional[GapAnalysis] = None,
    ) -> list[SubAgentAssignment]:
        """Build bounded SubAgentAssignments for the current round."""
        max_agents = self.effective_parallelism(policy)
        round_num = state.current_round

        # Round 2+: prioritize targeted gap-filling assignments from GapAnalyzer
        if gap_analysis and gap_analysis.next_assignments:
            assignments: list[SubAgentAssignment] = []
            for idx, item in enumerate(gap_analysis.next_assignments[:max_agents]):
                assignments.append(
                    item.model_copy(
                        update={
                            "agent_id": item.agent_id or f"r{round_num}_sa{idx+1}",
                            "max_tool_calls": min(item.max_tool_calls, policy.max_tool_calls_per_agent),
                        }
                    )
                )
            return assignments

        # Round 1 (or fallback): map ResearchPlan search tracks to orthogonal specialist roles
        tracks = list(getattr(state.plan, "search_tracks", []) or [])
        if not tracks:
            sub_qs = getattr(state.brief, "sub_questions", None) or [state.question]
            return [
                SubAgentAssignment(
                    agent_id=f"r{round_num}_sa{i+1}",
                    role=_ROUND1_ROLE_ROTATION[i % len(_ROUND1_ROLE_ROTATION)],
                    track_id=f"T{i+1}",
                    objective=sq,
                    max_tool_calls=policy.max_tool_calls_per_agent,
                )
                for i, sq in enumerate(sub_qs[:max_agents])
            ]

        assignments = []
        for i, track in enumerate(tracks[:max_agents]):
            role = _pick_role_for_track(track.sub_question, i)
            boundaries = [f"Primary research question: {state.question}"]
            if track.focus_areas:
                boundaries.append(f"Focus areas: {', '.join(track.focus_areas)}")
            assignments.append(
                SubAgentAssignment(
                    agent_id=f"r{round_num}_sa{i+1}",
                    role=role,
                    track_id=track.track_id,
                    objective=f"{track.sub_question} (Context: {state.question})",
                    boundaries=boundaries,
                    max_tool_calls=policy.max_tool_calls_per_agent,
                    seed_queries=list(track.query_templates[:2]) if track.query_templates else [],
                )
            )

        # Ensure adversarial/counter-evidence coverage on multi-agent runs when room permits
        roles_present = {a.role for a in assignments}
        if (
            len(assignments) < max_agents
            and SubAgentRole.SKEPTIC not in roles_present
            and getattr(state.plan, "hypotheses", None)
        ):
            hyp = state.plan.hypotheses[0]
            assignments.append(
                SubAgentAssignment(
                    agent_id=f"r{round_num}_skeptic",
                    role=SubAgentRole.SKEPTIC,
                    track_id="H_FALSIFY",
                    objective=f"Find counter-evidence, failures, or limitations contradicting: {hyp.statement}",
                    boundaries=[f"Alternative explanation: {hyp.competing_explanation}"],
                    max_tool_calls=min(4, policy.max_tool_calls_per_agent),
                )
            )

        return assignments

    async def dispatch_parallel(
        self,
        assignments: list[SubAgentAssignment],
        searxng_url: str,
        dedupe: SharedDedupeGuard,
        budget: Optional[ResearchBudget],
        policy: BudgetPolicy,
        job_id: Optional[str] = None,
        min_trust_score: int = 25,
        search_fn: Callable = search_searxng,
        fetch_fn: Callable = fetch_url,
    ) -> tuple[list[ResearchNote], list[str]]:
        """Run specialist sub-agents in parallel under an adaptive semaphore."""
        parallelism = self.effective_parallelism(policy)
        sem = asyncio.Semaphore(parallelism)
        warnings: list[str] = []

        async def _guarded(assignment: SubAgentAssignment) -> Optional[ResearchNote]:
            async with sem:
                if budget is not None and budget.should_stop_exploring():
                    return None
                return await run_specialist_subagent(
                    assignment=assignment,
                    llm=self.llm,
                    searxng_url=searxng_url,
                    dedupe=dedupe,
                    budget=budget,
                    job_id=job_id,
                    min_trust_score=min_trust_score,
                    search_fn=search_fn,
                    fetch_fn=fetch_fn,
                )

        raw_results = await asyncio.gather(
            *[_guarded(a) for a in assignments],
            return_exceptions=True,
        )

        notes: list[ResearchNote] = []
        for assignment, res in zip(assignments, raw_results):
            if isinstance(res, ResearchNote):
                notes.append(res)
            elif isinstance(res, (BudgetExhaustedError, QuotaExhaustedError)):
                msg = f"SubAgent {assignment.agent_id} stopped by quota/budget: {res}"
                logger.warning(msg)
                warnings.append(msg)
            elif isinstance(res, Exception):
                msg = f"SubAgent {assignment.agent_id} failed: {res}"
                logger.warning(msg)
                warnings.append(msg)

        return notes, warnings


def _pick_role_for_track(sub_question: str, index: int) -> SubAgentRole:
    q = (sub_question or "").lower()
    if any(k in q for k in ("cost", "price", "metric", "benchmark", "revenue", "number", "yield", "market size", "roi")):
        return SubAgentRole.EVIDENCE_HUNTER
    if any(k in q for k in ("risk", "fail", "limit", "criticism", "bottleneck", "challenge", "delay", "controversy")):
        return SubAgentRole.SKEPTIC
    if any(k in q for k in ("how ", "mechanism", "architecture", "algorithm", "protocol", "workflow", "cause")):
        return SubAgentRole.MECHANISM
    if any(k in q for k in ("regulation", "policy", "standard", "rfc", "clinical", "paper", "academic")):
        return SubAgentRole.DOMAIN_SPECIALIST
    return _ROUND1_ROLE_ROTATION[index % len(_ROUND1_ROLE_ROTATION)]
