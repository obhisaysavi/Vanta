"""
GapAnalyzerAgent — Bounded Reflector & Coverage Auditor.

Compares condensed ResearchNotes against ResearchPlan tracks & stopping conditions.
Decides deterministically (when budget/rounds exhausted) or via structured LLM
reflection whether another targeted research round is warranted.
"""
from __future__ import annotations

import json
import logging
import re

from core.llm.client import LLMClient
from core.llm.errors import BudgetExhaustedError, QuotaExhaustedError
from core.llm.types import Message as LLMMessage
from core.research.optimizer import strip_thinking
from core.research.schemas import (
    BudgetPolicy,
    GapAnalysis,
    ResearchNote,
    SubAgentAssignment,
    SubAgentRole,
)
from core.research.state import ResearchState

logger = logging.getLogger(__name__)

_GAP_ANALYZER_PROMPT = """\
You are the Research Gap Analyzer for Vanta.
Compare the condensed ResearchNotes collected so far against the ResearchPlan.

Question: {question}
Round completed: {round_num} / {max_rounds}

Research Plan Tracks:
{tracks_block}

Collected ResearchNotes:
{notes_block}

Return strictly JSON:
{{
  "track_coverage": {{"T1": 0.85, "T2": 0.40}},
  "missing_evidence": ["specific missing fact, metric, or counter-evidence"],
  "unresolved_contradictions": ["conflict needing resolution"],
  "should_continue": true,
  "reason": "One-sentence justification",
  "next_assignments": [
    {{
      "role": "evidence_hunter",
      "track_id": "T2",
      "objective": "Concrete follow-up objective",
      "seed_queries": ["targeted query 1"]
    }}
  ]
}}

Rules:
- Set should_continue=false if all critical tracks have coverage >= 0.75.
- Emit at most {max_agents} next_assignments, ONLY for genuinely under-covered tracks.
- Valid roles: general, evidence_hunter, skeptic, mechanism, domain_specialist."""


class GapAnalyzerAgent:
    def __init__(self, llm: LLMClient):
        self.llm = llm

    async def analyze(
        self,
        state: ResearchState,
        notes: list[ResearchNote],
        policy: BudgetPolicy,
    ) -> GapAnalysis:
        # 1. Hard stops — zero LLM quota spent
        if state.current_round >= state.max_rounds:
            return GapAnalysis(
                should_continue=False,
                reason=f"Hard max rounds ({state.max_rounds}) reached.",
            )

        if state.budget is not None and state.budget.should_stop_exploring():
            return GapAnalysis(
                should_continue=False,
                reason="Budget finalization reserve reached; stopping exploration.",
            )

        if not notes:
            return GapAnalysis(
                should_continue=False,
                reason="No research notes collected to expand upon.",
            )

        # 2. Build compact summary for reflection (never raw HTML)
        tracks = list(getattr(state.plan, "search_tracks", []) or [])
        tracks_block = "\n".join(
            f"- [{t.track_id}] (critical={t.is_critical}) {t.sub_question}"
            for t in tracks
        ) or f"- [T1] {state.question}"

        notes_block = "\n".join(
            f"- [{n.track_id} | {n.role.value}] {n.summary[:350]} "
            f"(sources={len(n.sources)}, gaps={'; '.join(n.open_gaps[:2]) or 'none'})"
            for n in notes[-12:]
        )

        prompt = _GAP_ANALYZER_PROMPT.format(
            question=state.question,
            round_num=state.current_round,
            max_rounds=state.max_rounds,
            tracks_block=tracks_block,
            notes_block=notes_block,
            max_agents=max(1, policy.max_parallel_subagents),
        )

        try:
            resp = await self.llm.complete(
                [LLMMessage(role="user", content=prompt)],
                complexity="low",
                agent_name="GapAnalyzerAgent",
            )
            parsed = _parse_json(resp.content)
        except (BudgetExhaustedError, QuotaExhaustedError):
            return GapAnalysis(
                should_continue=False,
                reason="Budget/quota reached during gap analysis; proceeding to synthesis.",
            )
        except Exception as exc:
            logger.warning("GapAnalyzerAgent failed (stopping gracefully): %s", exc)
            return GapAnalysis(
                should_continue=False,
                reason=f"Gap analysis error ({exc}); proceeding with gathered evidence.",
            )

        raw_cov = parsed.get("track_coverage", {})
        track_coverage = {}
        if isinstance(raw_cov, dict):
            for k, v in raw_cov.items():
                try:
                    track_coverage[str(k)] = max(0.0, min(1.0, float(v)))
                except (TypeError, ValueError):
                    pass

        next_assignments: list[SubAgentAssignment] = []
        raw_next = parsed.get("next_assignments", [])
        if isinstance(raw_next, list):
            for i, item in enumerate(raw_next[: policy.max_parallel_subagents]):
                if not isinstance(item, dict) or not item.get("objective"):
                    continue
                role_str = str(item.get("role", "general")).lower().strip()
                try:
                    role = SubAgentRole(role_str)
                except ValueError:
                    role = SubAgentRole.GENERAL
                next_assignments.append(
                    SubAgentAssignment(
                        agent_id=f"r{state.current_round + 1}_gap{i + 1}",
                        role=role,
                        track_id=str(item.get("track_id", f"GAP{i + 1}")),
                        objective=str(item["objective"]),
                        max_tool_calls=policy.max_tool_calls_per_agent,
                        seed_queries=[str(q) for q in item.get("seed_queries", []) if q][:3],
                    )
                )

        should_continue = bool(parsed.get("should_continue", False)) and bool(next_assignments)
        return GapAnalysis(
            track_coverage=track_coverage,
            missing_evidence=[str(x) for x in parsed.get("missing_evidence", []) if x][:6],
            unresolved_contradictions=[str(x) for x in parsed.get("unresolved_contradictions", []) if x][:5],
            should_continue=should_continue,
            reason=str(parsed.get("reason", "")),
            next_assignments=next_assignments,
        )


def _parse_json(raw: str) -> dict:
    text = strip_thinking(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        if text.endswith("```"):
            text = text[:-3]
    try:
        val = json.loads(text.strip())
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}
