"""
Structured Pydantic v2 contracts for Vanta v2 (RaaS + Deep Research Agent).

Enforces strict typed boundaries for:
- Quota & cost budgets (BudgetPolicy)
- Supervisor <-> Specialist Sub-Agent handoffs (SubAgentAssignment, ResearchNote)
- Provenance-hashed evidence snippets (EvidenceSnippet)
- Gap detection & citation auditing (GapAnalysis, CitationAuditReport)
- Human-in-the-Loop plan approval (PlanApprovalRequest)
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class SubAgentRole(str, Enum):
    GENERAL = "general"
    EVIDENCE_HUNTER = "evidence_hunter"
    SKEPTIC = "skeptic"
    MECHANISM = "mechanism"
    DOMAIN_SPECIALIST = "domain_specialist"


class BudgetPolicy(BaseModel):
    """Hard resource, rate-limit, and cost governance for a single research job."""
    max_rounds: int = Field(default=3, ge=1, le=8)
    max_parallel_subagents: int = Field(default=3, ge=1, le=6)
    max_tool_calls_per_agent: int = Field(default=6, ge=1, le=20)
    max_total_tool_calls: int = Field(default=30, ge=1, le=200)
    max_total_tokens: int = Field(default=180_000, ge=0)
    max_requests: int = Field(default=45, ge=0)
    max_cost_usd: float = Field(default=1.50, ge=0.0)
    max_duration_s: float = Field(default=360.0, ge=0.0)
    finalization_reserve_pct: float = Field(default=0.20, ge=0.05, le=0.50)
    # Rate-limit / quota pacing knobs (0 = use provider default)
    max_rpm: int = Field(default=0, ge=0)
    max_tpm: int = Field(default=0, ge=0)
    min_request_interval_s: float = Field(default=0.0, ge=0.0)

    @classmethod
    def for_mode(cls, mode: str) -> "BudgetPolicy":
        """Return safe, quota-protective defaults tailored to each research mode."""
        m = (mode or "research").strip().lower()
        if m == "brief":
            return cls(
                max_rounds=2,
                max_parallel_subagents=2,
                max_tool_calls_per_agent=4,
                max_total_tool_calls=12,
                max_total_tokens=60_000,
                max_requests=20,
                max_cost_usd=0.40,
                max_duration_s=150.0,
            )
        if m == "study":
            return cls(
                max_rounds=3,
                max_parallel_subagents=2,
                max_tool_calls_per_agent=5,
                max_total_tool_calls=18,
                max_total_tokens=120_000,
                max_requests=30,
                max_cost_usd=0.80,
                max_duration_s=240.0,
            )
        if m == "deep":
            return cls(
                max_rounds=5,
                max_parallel_subagents=4,
                max_tool_calls_per_agent=8,
                max_total_tool_calls=50,
                max_total_tokens=350_000,
                max_requests=80,
                max_cost_usd=3.50,
                max_duration_s=600.0,
            )
        # Default: standard research
        return cls()


class EvidenceSnippet(BaseModel):
    """Single verifiable evidence excerpt with deterministic content hash."""
    source_url: str
    title: str = ""
    excerpt: str
    content_hash: str
    trust_score: int = Field(default=50, ge=0, le=100)
    published_at: Optional[str] = None
    retrieved_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @classmethod
    def from_excerpt(
        cls,
        source_url: str,
        excerpt: str,
        title: str = "",
        trust_score: int = 50,
        published_at: Optional[str] = None,
    ) -> "EvidenceSnippet":
        normalized = " ".join((excerpt or "").split())
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
        return cls(
            source_url=source_url,
            title=title,
            excerpt=normalized[:1200],
            content_hash=digest,
            trust_score=trust_score,
            published_at=published_at,
        )


class SubAgentAssignment(BaseModel):
    """Scoped objective dispatched by the Supervisor to an isolated sub-agent."""
    agent_id: str
    role: SubAgentRole
    track_id: str
    objective: str
    boundaries: list[str] = Field(default_factory=list)
    preferred_tools: list[str] = Field(default_factory=lambda: ["search", "fetch"])
    max_tool_calls: int = Field(default=6, ge=1, le=20)
    seed_queries: list[str] = Field(default_factory=list)


class ResearchNote(BaseModel):
    """Condensed structured output returned by a sub-agent (never raw pages)."""
    agent_id: str
    role: SubAgentRole
    track_id: str
    summary: str
    key_facts: list[str] = Field(default_factory=list)
    quantitative_data: list[str] = Field(default_factory=list)
    counter_evidence: list[str] = Field(default_factory=list)
    open_gaps: list[str] = Field(default_factory=list)
    sources: list[EvidenceSnippet] = Field(default_factory=list)
    tool_calls_used: int = 0


class GapAnalysis(BaseModel):
    """Structured reflection comparing gathered ResearchNotes against ResearchPlan."""
    track_coverage: dict[str, float] = Field(default_factory=dict)
    missing_evidence: list[str] = Field(default_factory=list)
    unresolved_contradictions: list[str] = Field(default_factory=list)
    should_continue: bool = False
    reason: str = ""
    next_assignments: list[SubAgentAssignment] = Field(default_factory=list)


class UnsupportedClaim(BaseModel):
    claim_text: str
    reason: str
    suggested_action: str = "remove_or_qualify"


class CitationAuditReport(BaseModel):
    """Result of strict claim-to-source audit before releasing a report."""
    groundedness_score: float = Field(ge=0.0, le=1.0)
    verified_claims: int = 0
    total_claims: int = 0
    unsupported_claims: list[UnsupportedClaim] = Field(default_factory=list)
    broken_citations: list[str] = Field(default_factory=list)
    passed: bool = True
    revision_instructions: Optional[str] = None


class PlanApprovalRequest(BaseModel):
    """Payload for POST /v1/research/{job_id}/approve (HITL gate)."""
    approved: bool = True
    sub_questions: Optional[list[str]] = None
    budget: Optional[BudgetPolicy] = None
    notes: Optional[str] = None
