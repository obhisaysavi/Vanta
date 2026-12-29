import pytest
from unittest.mock import AsyncMock, patch

from core.llm.pricing import estimate_cost_usd, default_worker_model
from core.llm.budget import ResearchBudget
from core.llm.rate_limiter import RateLimiter, CredentialLimits
from core.llm.gateway import LLMGateway, GatewayConfig
from core.llm.client import LLMClient
from core.llm.types import LLMConfig, LLMResponse, Message
from core.llm.errors import BudgetExhaustedError, QuotaExhaustedError, CircuitOpenError
from core.research.schemas import BudgetPolicy, EvidenceSnippet
from core.research.engine import run_research


def test_pricing_estimation_and_worker_defaults():
    # gpt-4o: $2.50/1M in, $10.00/1M out
    cost = estimate_cost_usd("gpt-4o", tokens_in=100_000, tokens_out=50_000, provider="openai")
    assert cost == pytest.approx(0.75, rel=1e-4)

    # Local ollama is always free
    assert estimate_cost_usd("llama3.2", tokens_in=500_000, tokens_out=200_000, provider="ollama") == 0.0

    # Tiered worker routing picks fast/cheap models
    assert default_worker_model("openai", "gpt-4o") == "gpt-4o-mini"
    assert default_worker_model("anthropic", "claude-opus-4-20250514") == "claude-3-5-haiku-latest"
    assert default_worker_model("ollama", "qwen2.5:14b") == "qwen2.5:14b"


def test_budget_policy_cost_and_tool_call_caps():
    policy = BudgetPolicy(
        max_total_tokens=100_000,
        max_requests=20,
        max_total_tool_calls=5,
        max_cost_usd=1.00,
        finalization_reserve_pct=0.20,
    )
    budget = ResearchBudget.from_policy(policy)
    assert not budget.should_stop_exploring()

    # Tool call cap triggers exploration stop
    budget.record_tool_call(5)
    assert budget.should_stop_exploring()

    # Cost reserve triggers exploration stop at $0.80 (leaving $0.20 reserve)
    budget2 = ResearchBudget.from_policy(policy)
    budget2.record(tokens_in=0, tokens_out=0, cost_usd=0.81)
    assert budget2.should_stop_exploring()
    assert not budget2.is_hard_exhausted()

    # Hard exhaustion at $1.00
    budget2.record(tokens_in=0, tokens_out=0, cost_usd=0.20)
    assert budget2.is_hard_exhausted()


@pytest.mark.asyncio
async def test_local_rate_limiter_enforces_rpm_and_aimd():
    limiter = RateLimiter(redis_client=None, enforce_local_limits=True)
    limits = CredentialLimits(max_rpm=2, max_tpm=10_000, max_concurrent=4)

    ok1, _, t1 = await limiter.reserve("cred_1", "openai", "job_1", 100, limits)
    assert ok1
    await limiter.release(t1, actual_tokens=100)

    ok2, _, t2 = await limiter.reserve("cred_1", "openai", "job_1", 100, limits)
    assert ok2
    await limiter.release(t2, actual_tokens=100)

    # 3rd request within window must be blocked by RPM
    ok3, reason3, _ = await limiter.reserve("cred_1", "openai", "job_1", 100, limits)
    assert not ok3
    assert reason3 == "cred_rpm"

    # AIMD halves concurrency on rate limit hit, recovers after 5 successes
    assert limiter.effective_concurrency("cred_1", 4) == 4
    limiter.record_rate_limit_hit("cred_1")
    assert limiter.effective_concurrency("cred_1", 4) == 2
    for _ in range(5):
        limiter.record_success("cred_1")
    assert limiter.effective_concurrency("cred_1", 4) == 3


@pytest.mark.asyncio
async def test_rate_limiter_header_ingestion_sets_proactive_cooldown():
    limiter = RateLimiter(redis_client=None, enforce_local_limits=True)
    await limiter.ingest_rate_limit_headers(
        "cred_hdr",
        {"anthropic-ratelimit-requests-remaining": "1", "anthropic-ratelimit-requests-reset": "10s"},
    )
    assert await limiter.cooldown_remaining("cred_hdr") > 0.0


@pytest.mark.asyncio
async def test_gateway_quota_exhausted_opens_circuit_without_retrying():
    gw = LLMGateway(redis_client=None, config=GatewayConfig(max_retries=3))
    cfg = LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o", base_url="https://api.openai.com/v1")
    client = LLMClient(cfg, gateway=gw, credential_id="cred_quota")

    call_count = 0

    async def fake_call(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        raise RuntimeError("Error 429: You exceeded your current quota, please check your billing details.")

    with patch("core.llm.client.call_openai", side_effect=fake_call):
        with pytest.raises(QuotaExhaustedError):
            await client.complete([Message(role="user", content="hello")])

        # Zero retries on hard quota exhaustion
        assert call_count == 1

        # Subsequent call fails fast with CircuitOpenError without hitting provider
        with pytest.raises(CircuitOpenError):
            await client.complete([Message(role="user", content="hello again")])
        assert call_count == 1


@pytest.mark.asyncio
async def test_llm_client_enforces_hard_budget_exhaustion():
    cfg = LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o", base_url="https://api.openai.com/v1")
    client = LLMClient(cfg, enable_cache=False)
    budget = ResearchBudget(max_cost_usd=0.01)
    budget.record(0, 0, cost_usd=0.02)
    client.attach_budget(budget)

    with pytest.raises(BudgetExhaustedError):
        await client.complete([Message(role="user", content="test")])


@pytest.mark.asyncio
async def test_engine_hitl_pause_after_plan_skips_exploration():
    cfg = LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o", base_url="https://api.openai.com/v1")
    llm = LLMClient(cfg, enable_cache=False)

    brief_json = '{"normalized_question":"Q","research_goal":"G","question_type":"TECHNICAL","sub_questions":["SQ1","SQ2"]}'
    plan_json = '{"search_tracks":[{"track_id":"T1","sub_question":"SQ1","focus_areas":["A"],"preferred_source_types":["web"],"query_templates":["q1"],"is_critical":true}],"hypotheses":[],"contradiction_targets":[],"stopping_conditions":["Done"]}'

    llm.complete = AsyncMock(side_effect=[
        LLMResponse(content=brief_json, tokens_in=50, tokens_out=50, model="gpt-4o"),
        LLMResponse(content=plan_json, tokens_in=50, tokens_out=50, model="gpt-4o"),
    ])

    report = await run_research(
        question="Compare Postgres vs ClickHouse for analytics",
        llm=llm,
        searxng_url="http://localhost:8080",
        pause_after_plan=True,
    )
    assert report.status == "awaiting_approval"
    assert hasattr(report, "plan_data")
    assert report.plan_data["sub_questions"] == ["SQ1", "SQ2"]
    assert llm.search_queries_issued == 0


def test_evidence_snippet_deterministic_hash():
    s1 = EvidenceSnippet.from_excerpt("https://example.com", "  Hello   world  ", title="T")
    s2 = EvidenceSnippet.from_excerpt("https://example.com", "Hello world", title="T")
    assert s1.content_hash == s2.content_hash
    assert len(s1.content_hash) == 16


@pytest.mark.asyncio
async def test_openrouter_daily_free_limit_fails_fast_without_retries():
    gw = LLMGateway(redis_client=None, config=GatewayConfig(max_retries=4))
    cfg = LLMConfig(
        provider="openrouter",
        api_key="sk-or-test",
        model="google/gemma-3-27b-it:free",
        base_url="https://openrouter.ai/api/v1",
    )
    client = LLMClient(cfg, gateway=gw, credential_id="cred_or_daily")

    call_count = 0

    async def fake_call(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        raise RuntimeError(
            "OpenAI API error (429): Rate limit exceeded: free-models-per-day. "
            "Add 10 credits to unlock 1000 free model requests per day"
        )

    with patch("core.llm.client.call_openai", side_effect=fake_call):
        with pytest.raises(QuotaExhaustedError):
            await client.complete([Message(role="user", content="hello")])

        assert call_count == 1

        with pytest.raises(CircuitOpenError):
            await client.complete([Message(role="user", content="hello again")])
        assert call_count == 1


@pytest.mark.asyncio
async def test_engine_surfaces_upstream_quota_error_instead_of_no_findings():
    cfg = LLMConfig(
        provider="openrouter",
        api_key="sk-or-test",
        model="google/gemma-3-27b-it:free",
        base_url="https://openrouter.ai/api/v1",
    )
    llm = LLMClient(cfg, enable_cache=False)

    async def always_quota_fail(*args, **kwargs):
        raise QuotaExhaustedError(
            "Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 free model requests per day"
        )

    llm.complete = AsyncMock(side_effect=always_quota_fail)

    report = await run_research(
        question="last 50 years of Indian independence",
        llm=llm,
        searxng_url="http://localhost:8080",
        max_rounds=1,
        mode="brief",
    )
    assert report.status == "failed"
    assert "free-models-per-day" in report.body_md
    assert "No findings could be gathered" not in report.body_md


@pytest.mark.asyncio
async def test_engine_brief_1_round_skips_redundant_llm_stages_and_synthesizes():
    from core.research.schemas import ResearchNote, SubAgentRole

    cfg = LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o", base_url="https://api.openai.com/v1")
    llm = LLMClient(cfg, enable_cache=False)

    brief_json = '{"normalized_question":"Q","research_goal":"G","question_type":"TECHNICAL","sub_questions":["SQ1"]}'
    plan_json = '{"search_tracks":[{"track_id":"T1","sub_question":"SQ1","focus_areas":["A"],"preferred_source_types":["web"],"query_templates":["q1"],"is_critical":true}],"hypotheses":[],"contradiction_targets":[],"stopping_conditions":["Done"]}'

    llm.complete = AsyncMock(side_effect=[
        LLMResponse(content=brief_json, tokens_in=40, tokens_out=40, model="gpt-4o"),
        LLMResponse(content=plan_json, tokens_in=40, tokens_out=40, model="gpt-4o"),
        LLMResponse(content="# Executive Brief\n\nSynthesized report [1].", tokens_in=80, tokens_out=80, model="gpt-4o"),
    ])

    async def fake_dispatch_parallel(*args, **kwargs):
        note = ResearchNote(
            agent_id="r1_sa1",
            role=SubAgentRole.GENERAL,
            track_id="T1",
            sub_question="SQ1",
            summary="India underwent major economic reforms in 1991.",
            key_claims=["Economic reforms began in 1991."],
            sources=[
                EvidenceSnippet.from_excerpt(
                    "https://en.wikipedia.org/wiki/History_of_India",
                    "India underwent major economic reforms in 1991.",
                    title="History of India",
                )
            ],
        )
        return [note], []

    with patch("core.research.engine.SupervisorAgent.dispatch_parallel", side_effect=fake_dispatch_parallel), \
         patch("core.research.engine.SynthesizerAgent.synthesize_round") as mock_synth_round, \
         patch("core.research.engine.ContradictionAgent.run") as mock_contra, \
         patch("core.research.synthesis.planner.create_report_plan") as mock_plan:
        report = await run_research(
            question="last 50 years of Indian independence",
            llm=llm,
            searxng_url="http://localhost:8080",
            max_rounds=1,
            mode="brief",
        )
        assert report.status in ("completed", "completed_with_warnings")
        assert "Synthesized report" in report.body_md
        mock_synth_round.assert_not_called()
        mock_contra.assert_not_called()
        mock_plan.assert_not_called()
