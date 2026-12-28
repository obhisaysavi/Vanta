"""
Quota-safe CLI runner for Vanta's Deep Research Eval Suite.

Usage:
    python -m evals.runner --limit 5 --max-total-cost-usd 3.0
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

from core.llm.client import LLMClient
from core.llm.pricing import default_worker_model
from core.llm.types import LLMConfig
from core.research.engine import run_research
from core.research.schemas import BudgetPolicy
from evals.judge import evaluate_with_judge, load_eval_dataset


async def run_eval_suite(
    limit: int = 5,
    category: str | None = None,
    max_total_cost_usd: float = 5.0,
) -> dict:
    cases = load_eval_dataset()
    if category:
        cases = [c for c in cases if c.category == category]
    cases = cases[: max(1, limit)]

    provider = os.getenv("VANTA_EVAL_PROVIDER", "openai")
    api_key = os.getenv("VANTA_EVAL_API_KEY") or os.getenv("OPENAI_API_KEY", "")
    model = os.getenv("VANTA_EVAL_MODEL", "gpt-4o")
    base_url = os.getenv("VANTA_EVAL_BASE_URL", "https://api.openai.com/v1")
    searxng_url = os.getenv("SEARXNG_URL", "http://localhost:8080")

    worker_model = default_worker_model(provider, model)
    is_free_model = ":free" in model or model.endswith("/free")
    lead_cfg = LLMConfig(
        provider=provider,
        api_key=api_key,
        model=model,
        base_url=base_url,
        max_tokens=2048 if is_free_model else 4096,
    )
    worker_cfg = LLMConfig(
        provider=provider,
        api_key=api_key,
        model=worker_model,
        base_url=base_url,
        max_tokens=1200 if is_free_model else 2048,
    )

    from integrations.search.router import SearchRouter
    search_router = SearchRouter.from_config(
        searxng_url=searxng_url,
        tavily_api_key=os.getenv("TAVILY_API_KEY") or None,
        exa_api_key=os.getenv("EXA_API_KEY") or None,
        include_academic=True,
        include_public_fallback=True,
    )

    results = []
    spent_usd = 0.0

    for case in cases:
        remaining = max_total_cost_usd - spent_usd
        if remaining < 0.10:
            break

        llm = LLMClient(lead_cfg, low_complexity_config=worker_cfg, enable_cache=True)
        policy_updates = {"max_cost_usd": min(case.max_cost_usd, remaining)}
        if is_free_model:
            policy_updates.update({"max_rounds": 1, "max_parallel_subagents": 2, "max_tool_calls_per_agent": 4})
        policy = BudgetPolicy.for_mode(case.mode).model_copy(update=policy_updates)
        report = await run_research(
            question=case.query,
            llm=llm,
            searxng_url=searxng_url,
            mode=case.mode,
            budget_policy=policy,
            use_multi_agent=True,
            search_fn=search_router.search_compat,
        )
        job_cost = llm.estimated_cost_usd
        spent_usd += job_cost

        eval_res = await evaluate_with_judge(
            case=case,
            report_md=report.body_md,
            citations=report.citations,
            judge_llm=llm,
            cost_usd=job_cost,
        )
        results.append(eval_res.model_dump())

    avg_score = round(sum(r["overall_score"] for r in results) / len(results), 2) if results else 0.0
    pass_rate = round(sum(1 for r in results if r["passed"]) / len(results), 3) if results else 0.0
    return {
        "evaluated": len(results),
        "pass_rate": pass_rate,
        "average_score": avg_score,
        "total_cost_usd": round(spent_usd, 4),
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser(description="Run Vanta Deep Research Eval Suite")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--category", type=str, default=None)
    parser.add_argument("--max-total-cost-usd", type=float, default=5.0)
    parser.add_argument("--out", type=str, default=None)
    args = parser.parse_args()

    summary = asyncio.run(
        run_eval_suite(
            limit=args.limit,
            category=args.category,
            max_total_cost_usd=args.max_total_cost_usd,
        )
    )
    rendered = json.dumps(summary, indent=2)
    if args.out:
        Path(args.out).write_text(rendered, encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
