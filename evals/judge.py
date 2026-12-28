"""
Deep Research Eval Harness: Deterministic Metrics + LLM-as-Judge.

Evaluates Vanta reports on 4 rubric dimensions (0-100):
- Coverage (all required dimensions addressed)
- Factual Accuracy & Counter-Evidence Balance
- Citation Entailment (inline [N] validity + grounding)
- Structure & Actionability
Plus hard deterministic gates (zero broken citations, cost <= max_cost_usd).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from core.llm.client import LLMClient
from core.llm.types import Message as LLMMessage
from core.research.optimizer import strip_thinking


class EvalCase(BaseModel):
    id: str
    category: str
    mode: str = "research"
    query: str
    required_dimensions: list[str] = Field(default_factory=list)
    expected_counter_evidence: str = ""
    min_citations: int = 3
    max_cost_usd: float = 1.50


class DeterministicMetrics(BaseModel):
    word_count: int
    citation_count: int
    broken_citations: list[str] = Field(default_factory=list)
    dimension_recall: float = Field(ge=0.0, le=1.0)
    within_cost_cap: bool = True
    cost_usd: float = 0.0
    deterministic_score: float = Field(ge=0.0, le=100.0)


class EvalResult(BaseModel):
    case_id: str
    category: str
    coverage: float = Field(ge=0.0, le=100.0)
    factual_accuracy: float = Field(ge=0.0, le=100.0)
    citation_entailment: float = Field(ge=0.0, le=100.0)
    usefulness: float = Field(ge=0.0, le=100.0)
    overall_score: float = Field(ge=0.0, le=100.0)
    passed: bool
    deterministic: DeterministicMetrics
    judge_notes: str = ""


def load_eval_dataset(path: Optional[Path] = None) -> list[EvalCase]:
    dataset_path = path or (Path(__file__).parent / "dataset.jsonl")
    cases: list[EvalCase] = []
    with open(dataset_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            cases.append(EvalCase(**json.loads(line)))
    return cases


def score_deterministic(
    case: EvalCase,
    report_md: str,
    citations: list[dict],
    cost_usd: float = 0.0,
) -> DeterministicMetrics:
    """Zero-token deterministic scoring for citation integrity, coverage, and cost."""
    body = report_md or ""
    words = len(body.split())
    refs = [int(r) for r in re.findall(r"\[(\d+)\]", body)]
    num_cits = len(citations or [])
    broken = sorted({f"[{r}]" for r in refs if r < 1 or r > num_cits})

    body_lower = body.lower()
    matched_dims = 0
    for dim in case.required_dimensions:
        tokens = [t for t in re.findall(r"[a-z0-9]{3,}", dim.lower())]
        if tokens and any(t in body_lower for t in tokens):
            matched_dims += 1
    recall = (matched_dims / len(case.required_dimensions)) if case.required_dimensions else 1.0

    within_cost = (cost_usd <= case.max_cost_usd) if case.max_cost_usd > 0 else True

    score = 100.0
    if words < 150:
        score -= 25.0
    if num_cits < case.min_citations:
        score -= 15.0
    if broken:
        score -= min(30.0, 10.0 * len(broken))
    if recall < 0.75:
        score -= (1.0 - recall) * 30.0
    if not within_cost:
        score -= 15.0

    return DeterministicMetrics(
        word_count=words,
        citation_count=num_cits,
        broken_citations=broken,
        dimension_recall=round(recall, 3),
        within_cost_cap=within_cost,
        cost_usd=round(cost_usd, 6),
        deterministic_score=round(max(0.0, min(100.0, score)), 2),
    )


_JUDGE_PROMPT = """\
You are a strict Research Quality Judge evaluating an AI Deep Research report.

Query: {query}
Required Dimensions: {dimensions}
Expected Counter-Evidence / Nuance: {counter_evidence}

Report (truncated to 7000 chars):
{report_md}

Score each dimension from 0 to 100 and return strictly JSON:
{{
  "coverage": 90,
  "factual_accuracy": 88,
  "citation_entailment": 92,
  "usefulness": 89,
  "judge_notes": "One concise sentence on strongest aspect and biggest gap."
}}"""


async def evaluate_with_judge(
    case: EvalCase,
    report_md: str,
    citations: list[dict],
    judge_llm: LLMClient,
    cost_usd: float = 0.0,
    pass_threshold: float = 85.0,
) -> EvalResult:
    det = score_deterministic(case, report_md, citations, cost_usd=cost_usd)

    prompt = _JUDGE_PROMPT.format(
        query=case.query,
        dimensions=", ".join(case.required_dimensions),
        counter_evidence=case.expected_counter_evidence,
        report_md=(report_md or "")[:7000],
    )
    resp = await judge_llm.complete(
        [LLMMessage(role="user", content=prompt)],
        complexity="low",
        agent_name="EvalJudge",
    )
    raw = strip_thinking(resp.content or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\n?", "", raw)
        if raw.endswith("```"):
            raw = raw[:-3]
    parsed = json.loads(raw.strip())

    cov = max(0.0, min(100.0, float(parsed.get("coverage", 0))))
    acc = max(0.0, min(100.0, float(parsed.get("factual_accuracy", 0))))
    ent = max(0.0, min(100.0, float(parsed.get("citation_entailment", 0))))
    use = max(0.0, min(100.0, float(parsed.get("usefulness", 0))))

    # Penalize broken citations even if judge missed them
    if det.broken_citations:
        ent = max(0.0, ent - 10.0 * len(det.broken_citations))

    overall = round(0.25 * cov + 0.25 * acc + 0.25 * ent + 0.25 * use, 2)
    passed = (overall >= pass_threshold) and (len(det.broken_citations) == 0) and det.within_cost_cap

    return EvalResult(
        case_id=case.id,
        category=case.category,
        coverage=cov,
        factual_accuracy=acc,
        citation_entailment=ent,
        usefulness=use,
        overall_score=overall,
        passed=passed,
        deterministic=det,
        judge_notes=str(parsed.get("judge_notes", "")),
    )
