import json
import pytest
from unittest.mock import AsyncMock

from core.llm.client import LLMClient
from core.llm.types import LLMConfig, LLMResponse
from evals.judge import EvalCase, evaluate_with_judge, load_eval_dataset, score_deterministic


def test_eval_dataset_has_20_well_formed_cases_across_5_categories():
    cases = load_eval_dataset()
    assert len(cases) == 20
    ids = {c.id for c in cases}
    assert len(ids) == 20
    categories = {c.category for c in cases}
    assert categories == {
        "market_competitive",
        "technical_architecture",
        "scientific_literature",
        "due_diligence",
        "policy_factcheck",
    }
    assert all(c.max_cost_usd > 0 and len(c.required_dimensions) >= 3 for c in cases)


def test_deterministic_eval_catches_broken_citations_and_cost_overrun():
    case = EvalCase(
        id="t1",
        category="technical_architecture",
        query="Compare A vs B",
        required_dimensions=["latency", "pricing"],
        min_citations=2,
        max_cost_usd=0.50,
    )
    report_md = ("Latency and pricing comparison [1] [9]. " * 25)
    cits = [{"url": "https://a.com", "title": "A"}, {"url": "https://b.com", "title": "B"}]

    metrics = score_deterministic(case, report_md, cits, cost_usd=0.75)
    assert metrics.broken_citations == ["[9]"]
    assert metrics.within_cost_cap is False
    assert metrics.dimension_recall == 1.0
    assert metrics.deterministic_score < 85.0


@pytest.mark.asyncio
async def test_evaluate_with_judge_passes_grounded_under_budget_report():
    case = load_eval_dataset()[0]
    cfg = LLMConfig(provider="openai", api_key="sk-test", model="gpt-4o-mini", base_url="https://api.openai.com/v1")
    judge_llm = LLMClient(cfg, enable_cache=False)
    judge_llm.complete = AsyncMock(
        return_value=LLMResponse(
            content=json.dumps({
                "coverage": 92,
                "factual_accuracy": 90,
                "citation_entailment": 94,
                "usefulness": 91,
                "judge_notes": "Strong TCO table and balanced benchmark caveats.",
            }),
            tokens_in=100,
            tokens_out=60,
            model="gpt-4o-mini",
        )
    )

    report_md = (
        "## Executive Summary\n"
        "Snowflake, Databricks, and ClickHouse Cloud differ sharply on pricing model, "
        "query latency, concurrency, and operational overhead at 50TB scale [1][2][3][4]. "
        + ("Detailed quantitative evidence with verified benchmark citations [1][2]. " * 25)
    )
    citations = [
        {"url": f"https://src{i}.example.org", "title": f"Source {i}"}
        for i in range(1, 5)
    ]

    result = await evaluate_with_judge(
        case=case,
        report_md=report_md,
        citations=citations,
        judge_llm=judge_llm,
        cost_usd=0.42,
    )
    assert result.passed is True
    assert result.overall_score >= 90.0
    assert result.deterministic.within_cost_cap is True
    assert result.deterministic.broken_citations == []
