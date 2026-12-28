"""
Specialist Sub-Agent role definitions for Vanta Deep Research.

Each role has a focused mandate, compact system prompt (minimizing token burn),
and targeted extraction directives so parallel sub-agents cover orthogonal
evidence dimensions without duplicating work.
"""
from __future__ import annotations

from dataclasses import dataclass
from core.research.schemas import SubAgentRole


@dataclass(frozen=True)
class RoleSpec:
    role: SubAgentRole
    display_name: str
    mandate: str
    query_guidance: str
    extraction_focus: str


ROLE_SPECS: dict[SubAgentRole, RoleSpec] = {
    SubAgentRole.GENERAL: RoleSpec(
        role=SubAgentRole.GENERAL,
        display_name="General Researcher",
        mandate="Establish authoritative landscape, current status, definitions, and primary sources.",
        query_guidance="Target official docs, authoritative overviews, primary announcements, and recent syntheses.",
        extraction_focus="Core facts, timeline milestones, key actors, and verified high-level takeaways.",
    ),
    SubAgentRole.EVIDENCE_HUNTER: RoleSpec(
        role=SubAgentRole.EVIDENCE_HUNTER,
        display_name="Evidence & Numbers Hunter",
        mandate="Hunt hard quantitative evidence: benchmarks, financials, dates, sample sizes, and empirical metrics.",
        query_guidance="Target benchmarks, SEC filings, empirical tables, pricing sheets, and measured performance data.",
        extraction_focus="Exact numbers with units, dates, denominators, methodologies, and source attribution.",
    ),
    SubAgentRole.SKEPTIC: RoleSpec(
        role=SubAgentRole.SKEPTIC,
        display_name="Skeptic & Counter-Evidence Finder",
        mandate="Actively falsify prevailing claims; uncover failure modes, limitations, criticisms, and contradictions.",
        query_guidance="Target postmortems, critical reviews, failed deployments, limitations, and opposing analyst views.",
        extraction_focus="Counter-evidence, edge cases, hidden costs, unverified hype, and conflicting data points.",
    ),
    SubAgentRole.MECHANISM: RoleSpec(
        role=SubAgentRole.MECHANISM,
        display_name="Mechanism Explainer",
        mandate="Explain underlying technical, scientific, or economic mechanisms and causal pathways.",
        query_guidance="Target architecture deep dives, RFCs, technical specifications, and causal analyses.",
        extraction_focus="Step-by-step mechanisms, system constraints, trade-offs, and root causes.",
    ),
    SubAgentRole.DOMAIN_SPECIALIST: RoleSpec(
        role=SubAgentRole.DOMAIN_SPECIALIST,
        display_name="Domain Specialist",
        mandate="Investigate specialized literature, domain standards, regulatory nuances, and expert consensus.",
        query_guidance="Target peer-reviewed papers, standards bodies, regulatory filings, and domain journals.",
        extraction_focus="Formal definitions, peer-reviewed findings, compliance/standards constraints, and open questions.",
    ),
}


def get_role_spec(role: SubAgentRole) -> RoleSpec:
    return ROLE_SPECS.get(role, ROLE_SPECS[SubAgentRole.GENERAL])
