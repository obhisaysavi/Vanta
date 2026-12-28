import asyncio
import json
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from api.routes.reports import render_report_html
from core.events.bus import EventBus
from core.llm.budget import ResearchBudget
from core.llm.client import LLMClient
from core.llm.types import LLMConfig, LLMResponse
from core.research.agents.citation_auditor import CitationAuditorAgent
from core.research.agents.synthesizer import ReportOutput
from core.research.state import Finding, ResearchState, ValidatedSource


def _make_llm(responses: list[str]) -> LLMClient:
    cfg = LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o", base_url="https://api.openai.com/v1")
    llm = LLMClient(cfg, enable_cache=False)
    llm.complete = AsyncMock(
        side_effect=[LLMResponse(content=r, tokens_in=30, tokens_out=30, model="gpt-4o") for r in responses]
    )
    return llm


def test_auditor_deterministic_broken_citations_and_hash_enrichment():
    llm = _make_llm([])
    auditor = CitationAuditorAgent(llm)
    state = ResearchState(
        question="Q",
        max_rounds=1,
        sources=[
            ValidatedSource(
                url="https://a.com",
                title="A",
                text="Fact",
                trust_score=80,
                flags="None",
                provenance={"content_hash": "deadbeef12345678"},
            )
        ],
    )
    report = ReportOutput(
        query="Q",
        summary="S",
        body_md="Claim one [1] and invalid claim [99].",
        citations=[{"id": "src_1", "url": "https://a.com", "title": "A"}],
    )

    auditor.enrich_citations_with_hashes(state, report)
    assert report.citations[0]["content_hash"] == "deadbeef12345678"
    assert auditor.find_broken_citations(report.body_md, len(report.citations)) == ["[99]"]


@pytest.mark.asyncio
async def test_auditor_triggers_single_revision_when_groundedness_low():
    audit_json = json.dumps({
        "total_claims": 4,
        "verified_claims": 2,
        "groundedness_score": 0.50,
        "unsupported_claims": [{"claim_text": "Revenue tripled in 2025.", "reason": "Not in evidence"}],
        "revision_instructions": "Remove unsupported revenue claim and fix [9].",
    })
    revised_md = "## Summary\nVerified claim only [1]. All metrics are grounded in primary benchmark sources with verified provenance.\n\n## Sources\n[1] https://a.com"
    llm = _make_llm([audit_json, revised_md])
    auditor = CitationAuditorAgent(llm, min_groundedness=0.85)

    state = ResearchState(
        question="Q",
        max_rounds=1,
        findings=[Finding(url="https://a.com", title="A", facts="Verified claim only.", round_number=1)],
        budget=ResearchBudget(max_cost_usd=2.0),
    )
    report = ReportOutput(
        query="Q",
        summary="S",
        body_md="Verified claim [1]. Revenue tripled in 2025 [9].",
        citations=[{"id": "src_1", "url": "https://a.com", "title": "A"}],
    )

    updated, audit = await auditor.audit_and_revise(state, report)
    assert llm.complete.call_count == 2  # 1 audit + 1 bounded revision
    assert "[9]" not in updated.body_md
    assert audit.broken_citations == []
    assert audit.passed is True


@pytest.mark.asyncio
async def test_auditor_skips_llm_when_budget_hard_exhausted():
    llm = _make_llm([])
    auditor = CitationAuditorAgent(llm)
    budget = ResearchBudget(max_cost_usd=0.01)
    budget.record(0, 0, cost_usd=0.05)

    state = ResearchState(question="Q", max_rounds=1, budget=budget)
    report = ReportOutput(
        query="Q",
        summary="S",
        body_md="Claim [1].",
        citations=[{"id": "src_1", "url": "https://a.com", "title": "A"}],
    )

    _, audit = await auditor.audit_and_revise(state, report)
    assert llm.complete.call_count == 0
    assert audit.passed is True


@pytest.mark.asyncio
async def test_event_bus_local_pubsub_delivers_live_events():
    bus = EventBus(redis_url=None)
    received = []

    async def consumer():
        async for ev in bus.subscribe_local("job_live", timeout_s=1.0):
            received.append(ev)
            if ev["event"] == "audit.completed":
                break

    task = asyncio.create_task(consumer())
    await asyncio.sleep(0.05)
    await bus.publish("job_live", "subagent.dispatched", {"round": 1})
    await bus.publish("job_live", "audit.completed", {"groundedness_score": 0.95})
    await asyncio.wait_for(task, timeout=2.0)

    assert [e["event"] for e in received] == ["subagent.dispatched", "audit.completed"]
    assert received[1]["data"]["groundedness_score"] == 0.95


def test_render_report_html_includes_print_css_and_provenance_appendix():
    fake_report = SimpleNamespace(
        content_md="# Executive Brief\nKey finding [1].",
        content_json=json.dumps({
            "citations": [{"url": "https://example.org/paper", "title": "Paper", "content_hash": "abc12345def67890"}]
        }),
    )
    rendered = render_report_html(fake_report)
    assert "@page" in rendered
    assert "Verified Sources &amp; Provenance Appendix" in rendered
    assert "abc12345def67890" in rendered
    assert "https://example.org/paper" in rendered
