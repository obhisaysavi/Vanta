import pytest
from unittest.mock import AsyncMock, patch

from core.llm.budget import ResearchBudget
from core.llm.client import LLMClient
from core.llm.gateway import LLMGateway
from core.llm.types import LLMConfig, LLMResponse
from core.research.agents.gap_analyzer import GapAnalyzerAgent
from core.research.agents.supervisor import SupervisorAgent
from core.research.engine import run_research
from core.research.planning.brief import ResearchBrief
from core.research.planning.plan import ResearchPlan, SearchTrack, Hypothesis
from core.research.schemas import (
    BudgetPolicy,
    EvidenceSnippet,
    ResearchNote,
    SubAgentAssignment,
    SubAgentRole,
)
from core.research.state import ResearchState
from core.research.subagents.runner import SharedDedupeGuard, run_specialist_subagent
from integrations.fetcher import FetchedPage
from integrations.searxng import SearchResult


def _make_llm(responses: list[str] | None = None, gateway: LLMGateway | None = None) -> LLMClient:
    cfg = LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o", base_url="https://api.openai.com/v1")
    low_cfg = LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o-mini", base_url="https://api.openai.com/v1")
    llm = LLMClient(cfg, low_complexity_config=low_cfg, enable_cache=False, gateway=gateway, credential_id="cred_p2")
    if responses is not None:
        llm.complete = AsyncMock(
            side_effect=[LLMResponse(content=r, tokens_in=40, tokens_out=40, model="gpt-4o-mini") for r in responses]
        )
    return llm


@pytest.mark.asyncio
async def test_shared_dedupe_guard_prevents_duplicate_quota_burn():
    guard = SharedDedupeGuard()
    q1 = await guard.claim_queries(["Postgres vs ClickHouse", "  postgres   vs clickhouse  "])
    assert q1 == ["Postgres vs ClickHouse"]

    # Sibling sub-agent asking for same query gets empty list
    q2 = await guard.claim_queries(["POSTGRES VS CLICKHOUSE"])
    assert q2 == []

    u1 = await guard.claim_urls(["https://a.com", "https://b.com", "https://a.com"], limit=5)
    assert u1 == ["https://a.com", "https://b.com"]
    u2 = await guard.claim_urls(["https://a.com", "https://c.com"], limit=5)
    assert u2 == ["https://c.com"]


@pytest.mark.asyncio
async def test_subagent_runs_in_isolated_context_and_returns_hashed_note():
    llm = _make_llm([
        '{"summary": "ClickHouse excels at OLAP.", "key_facts": ["Columnar storage [src_1]"], "quantitative_data": ["10x faster scans [src_1]"], "counter_evidence": [], "open_gaps": ["Need TPC-H cost"]}'
    ])
    dedupe = SharedDedupeGuard()
    budget = ResearchBudget.from_policy(BudgetPolicy())

    assignment = SubAgentAssignment(
        agent_id="r1_sa1",
        role=SubAgentRole.EVIDENCE_HUNTER,
        track_id="T1",
        objective="Compare OLAP scan benchmarks",
        max_tool_calls=4,
        seed_queries=["ClickHouse vs Postgres benchmark"],
    )

    search_fn = AsyncMock(return_value=[SearchResult(url="https://bench.example.org", title="Bench", snippet="10x")])
    fetch_fn = AsyncMock(
        return_value=FetchedPage(
            url="https://bench.example.org",
            title="Bench",
            text="ClickHouse columnar scans are 10x faster on analytical workloads.",
            success=True,
            trust_score=80,
        )
    )

    note = await run_specialist_subagent(
        assignment=assignment,
        llm=llm,
        searxng_url="http://localhost:8080",
        dedupe=dedupe,
        budget=budget,
        search_fn=search_fn,
        fetch_fn=fetch_fn,
    )

    assert note.role == SubAgentRole.EVIDENCE_HUNTER
    assert len(note.sources) == 1
    assert len(note.sources[0].content_hash) == 16
    assert note.tool_calls_used == 2  # 1 search + 1 fetch
    assert budget.used_tool_calls == 2
    # Verified worker-tier complexity="low" was used for compression
    assert llm.complete.call_args.kwargs.get("complexity") == "low"


@pytest.mark.asyncio
async def test_supervisor_aimd_throttles_parallelism_on_rate_limit():
    gw = LLMGateway(redis_client=None)
    llm = _make_llm(gateway=gw)
    supervisor = SupervisorAgent(llm)
    policy = BudgetPolicy(max_parallel_subagents=4)

    assert supervisor.effective_parallelism(policy) == 4
    gw._rate_limiter.record_rate_limit_hit("cred_p2")
    assert supervisor.effective_parallelism(policy) == 2
    gw._rate_limiter.record_rate_limit_hit("cred_p2")
    assert supervisor.effective_parallelism(policy) == 1


@pytest.mark.asyncio
async def test_gap_analyzer_stops_without_llm_when_max_rounds_or_budget_hit():
    llm = _make_llm([])
    analyzer = GapAnalyzerAgent(llm)
    policy = BudgetPolicy(max_rounds=2)

    state = ResearchState(question="Q", max_rounds=2, current_round=2, budget=ResearchBudget.from_policy(policy))
    gap = await analyzer.analyze(state, notes=[], policy=policy)
    assert not gap.should_continue
    assert llm.complete.call_count == 0


@pytest.mark.asyncio
async def test_gap_analyzer_emits_targeted_round2_assignments():
    llm = _make_llm([
        '{"track_coverage": {"T1": 0.9, "T2": 0.3}, "missing_evidence": ["T2 cost data"], "unresolved_contradictions": [], "should_continue": true, "reason": "T2 under-covered", "next_assignments": [{"role": "evidence_hunter", "track_id": "T2", "objective": "Get T2 cloud pricing", "seed_queries": ["T2 pricing 2026"]}]}'
    ])
    analyzer = GapAnalyzerAgent(llm)
    policy = BudgetPolicy(max_rounds=3, max_parallel_subagents=3)
    brief = ResearchBrief(original_question="Q", normalized_question="Q", research_goal="G", sub_questions=["SQ1", "SQ2"])
    plan = ResearchPlan(
        primary_question="Q",
        brief=brief,
        search_tracks=[
            SearchTrack(track_id="T1", sub_question="SQ1"),
            SearchTrack(track_id="T2", sub_question="SQ2"),
        ],
    )
    state = ResearchState(question="Q", max_rounds=3, current_round=1, plan=plan, budget=ResearchBudget.from_policy(policy))
    note = ResearchNote(
        agent_id="r1_sa1",
        role=SubAgentRole.GENERAL,
        track_id="T1",
        summary="T1 covered well.",
        sources=[EvidenceSnippet.from_excerpt("https://a.com", "data", title="A")],
    )

    gap = await analyzer.analyze(state, notes=[note], policy=policy)
    assert gap.should_continue is True
    assert len(gap.next_assignments) == 1
    assert gap.next_assignments[0].role == SubAgentRole.EVIDENCE_HUNTER
    assert gap.next_assignments[0].track_id == "T2"


@pytest.mark.asyncio
async def test_multi_agent_engine_end_to_end():
    cfg = LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o", base_url="https://api.openai.com/v1")
    llm = LLMClient(cfg, enable_cache=False)

    async def _route(messages, **kwargs):
        agent = kwargs.get("agent_name", "")
        text = messages[0].content if messages else ""
        if agent == "QuestionUnderstandingAgent":
            return LLMResponse(content='{"normalized_question":"Q","research_goal":"G","question_type":"TECHNICAL","sub_questions":["Architecture","Cost benchmarks"]}', tokens_in=30, tokens_out=30, model="gpt-4o")
        if agent == "ResearchPlannerAgent":
            return LLMResponse(content='{"search_tracks":[{"track_id":"T1","sub_question":"Architecture","query_templates":["arch query"]},{"track_id":"T2","sub_question":"Cost benchmarks","query_templates":["cost query"]}],"hypotheses":[{"hypothesis_id":"H1","statement":"X is faster","competing_explanation":"Y is cheaper"}],"contradiction_targets":[],"stopping_conditions":["Covered"]}', tokens_in=30, tokens_out=30, model="gpt-4o")
        if agent.startswith("SubAgent:"):
            return LLMResponse(content='{"summary":"Verified evidence.","key_facts":["Key fact [src_1]"],"quantitative_data":["99.9% SLA [src_1]"],"counter_evidence":[],"open_gaps":[]}', tokens_in=30, tokens_out=30, model="gpt-4o-mini")
        if agent == "GapAnalyzerAgent":
            return LLMResponse(content='{"track_coverage":{"T1":0.9,"T2":0.9},"missing_evidence":[],"unresolved_contradictions":[],"should_continue":false,"reason":"All tracks covered","next_assignments":[]}', tokens_in=30, tokens_out=30, model="gpt-4o-mini")
        if agent == "ContradictionAgent":
            return LLMResponse(content="[]", tokens_in=20, tokens_out=10, model="gpt-4o-mini")
        return LLMResponse(content="## Summary\nVerified multi-agent report [1].\n\n## Sources\n[1] https://a.com", tokens_in=50, tokens_out=50, model="gpt-4o")

    llm.complete = AsyncMock(side_effect=_route)

    search_results = [
        SearchResult(url="https://a.com", title="Source A", snippet="Arch details"),
        SearchResult(url="https://b.com", title="Source B", snippet="Cost details"),
    ]
    fetched = FetchedPage(url="https://a.com", title="Source A", text="Detailed verified benchmark data with 99.9% SLA.", success=True, trust_score=85)

    with patch("core.research.engine.search_searxng", AsyncMock(return_value=search_results)), \
         patch("core.research.engine.fetch_url", AsyncMock(return_value=fetched)):
        report = await run_research(
            question="Compare X vs Y architecture and cost",
            llm=llm,
            searxng_url="http://localhost:8080",
            max_rounds=2,
            use_multi_agent=True,
        )

    assert report.body_md
    assert "Verified" in report.body_md or "Summary" in report.body_md
    assert llm.search_queries_issued >= 2
