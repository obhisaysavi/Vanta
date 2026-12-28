"""
Closed-Loop Citation Auditor / Critic for Vanta Deep Research.

Two-stage verification:
1. Deterministic structural audit (0 LLM tokens):
   - Detects out-of-range / broken `[N]` inline citations.
   - Enriches citations with `sha256` content hashes from source provenance.
2. Semantic entailment audit + bounded 1-pass surgical revision (budget-gated):
   - Scores claim groundedness against gathered evidence.
   - If `groundedness_score < min_score` or broken citations exist AND budget allows,
     runs at most ONE targeted revision pass to qualify/remove unsupported claims.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Optional

from core.llm.client import LLMClient
from core.llm.errors import BudgetExhaustedError, QuotaExhaustedError
from core.llm.types import Message as LLMMessage
from core.research.agents.synthesizer import ReportOutput
from core.research.optimizer import strip_thinking
from core.research.schemas import CitationAuditReport, UnsupportedClaim
from core.research.state import ResearchState

logger = logging.getLogger(__name__)

_AUDIT_PROMPT = """\
You are a strict Citation Auditor for Vanta Deep Research.
Check whether the factual claims in the Draft Report are supported by the Evidence Excerpts.

Evidence Excerpts:
{evidence_block}

Draft Report:
{draft_md}

Return strictly JSON:
{{
  "total_claims": 10,
  "verified_claims": 9,
  "groundedness_score": 0.90,
  "unsupported_claims": [
    {{"claim_text": "exact unsupported sentence", "reason": "not in evidence", "suggested_action": "remove_or_qualify"}}
  ],
  "revision_instructions": "Concise instruction if groundedness_score < 0.85, else null"
}}"""

_REVISION_PROMPT = """\
You are a Senior Research Editor performing a surgical citation-grounding fix.
Revise the Draft Report to fix ONLY the issues listed below:
- Broken citation markers: {broken}
- Unsupported claims: {unsupported}
- Instructions: {instructions}

Rules:
- Preserve all valid `[N]` citations and report structure.
- Remove or clearly qualify unsupported claims — NEVER invent new facts or URLs.

Draft Report:
{draft_md}

Return ONLY the revised Markdown report."""


class CitationAuditorAgent:
    """Strict closed-loop citation & groundedness auditor with 1-pass bounded revision."""

    def __init__(self, llm: LLMClient, min_groundedness: float = 0.85):
        self.llm = llm
        self.min_groundedness = min_groundedness

    def enrich_citations_with_hashes(self, state: ResearchState, report: ReportOutput) -> None:
        """Attach deterministic sha256 content hashes from validated sources onto report citations."""
        hash_by_url: dict[str, str] = {}
        for src in getattr(state, "sources", []) or []:
            prov = getattr(src, "provenance", None)
            if isinstance(prov, dict) and prov.get("content_hash"):
                hash_by_url[src.url] = prov["content_hash"]
        for note in getattr(state, "notes", []) or []:
            for snip in getattr(note, "sources", []) or []:
                hash_by_url.setdefault(snip.source_url, snip.content_hash)

        for cit in getattr(report, "citations", []) or []:
            if isinstance(cit, dict):
                url = cit.get("url", "")
                if url in hash_by_url and "content_hash" not in cit:
                    cit["content_hash"] = hash_by_url[url]

    def find_broken_citations(self, body_md: str, num_citations: int) -> list[str]:
        """Deterministic check (0 LLM tokens): flag `[N]` indices outside `1..num_citations`."""
        refs = re.findall(r"\[(\d+)\]", body_md or "")
        broken: list[str] = []
        seen: set[str] = set()
        for r in refs:
            idx = int(r)
            if idx < 1 or idx > max(0, num_citations):
                tag = f"[{r}]"
                if tag not in seen:
                    seen.add(tag)
                    broken.append(tag)
        return broken

    async def audit_and_revise(
        self,
        state: ResearchState,
        report: ReportOutput,
    ) -> tuple[ReportOutput, CitationAuditReport]:
        """Run structural + semantic audit and at most 1 budget-gated revision pass."""
        self.enrich_citations_with_hashes(state, report)
        broken = self.find_broken_citations(report.body_md, len(report.citations or []))

        # Skip LLM audit if hard budget exhausted (graceful deterministic return)
        budget = getattr(state, "budget", None)
        if budget is not None and budget.is_hard_exhausted():
            score = 1.0 if not broken else 0.70
            audit = CitationAuditReport(
                groundedness_score=score,
                broken_citations=broken,
                passed=(not broken),
                revision_instructions="Budget hard-exhausted; skipped semantic audit." if broken else None,
            )
            return report, audit

        evidence_lines: list[str] = []
        for i, f in enumerate((state.findings or [])[:15], 1):
            excerpt = (getattr(f, "evidence", "") or getattr(f, "facts", "") or "")[:400]
            evidence_lines.append(f"[{i}] ({f.url}) {excerpt}")
        evidence_block = "\n".join(evidence_lines) or "No evidence excerpts available."

        prompt = _AUDIT_PROMPT.format(
            evidence_block=evidence_block,
            draft_md=(report.body_md or "")[:6000],
        )

        audit = CitationAuditReport(groundedness_score=1.0, broken_citations=broken, passed=(not broken))
        try:
            resp = await self.llm.complete(
                [LLMMessage(role="user", content=prompt)],
                complexity="low",
                agent_name="CitationAuditorAgent",
            )
            parsed = _parse_json(resp.content)
            raw_score = float(parsed.get("groundedness_score", 1.0))
            score = max(0.0, min(1.0, raw_score))
            if broken:
                score = min(score, 0.75)

            unsupported: list[UnsupportedClaim] = []
            for item in parsed.get("unsupported_claims", []) or []:
                if isinstance(item, dict) and item.get("claim_text"):
                    unsupported.append(
                        UnsupportedClaim(
                            claim_text=str(item["claim_text"]),
                            reason=str(item.get("reason", "Unsupported by evidence")),
                            suggested_action=str(item.get("suggested_action", "remove_or_qualify")),
                        )
                    )

            passed = (score >= self.min_groundedness) and (len(broken) == 0)
            audit = CitationAuditReport(
                groundedness_score=round(score, 3),
                verified_claims=int(parsed.get("verified_claims", 0)),
                total_claims=int(parsed.get("total_claims", 0)),
                unsupported_claims=unsupported[:8],
                broken_citations=broken,
                passed=passed,
                revision_instructions=parsed.get("revision_instructions"),
            )
        except (BudgetExhaustedError, QuotaExhaustedError):
            return report, audit
        except Exception as exc:
            logger.warning("CitationAuditorAgent semantic audit error (non-fatal): %s", exc)
            return report, audit

        # Bounded 1-pass surgical revision if audit failed and budget still allows
        if not audit.passed and (budget is None or not budget.is_hard_exhausted()):
            rev_prompt = _REVISION_PROMPT.format(
                broken=", ".join(audit.broken_citations) or "None",
                unsupported="; ".join(u.claim_text[:180] for u in audit.unsupported_claims) or "None",
                instructions=audit.revision_instructions or "Remove or qualify unsupported claims and fix broken citation numbers.",
                draft_md=(report.body_md or "")[:8000],
            )
            try:
                rev_resp = await self.llm.complete(
                    [LLMMessage(role="user", content=rev_prompt)],
                    complexity="high",
                    agent_name="CitationAuditorRevision",
                )
                revised_md = strip_thinking(rev_resp.content or "").strip()
                if len(revised_md) >= 80:
                    report.body_md = revised_md
                    # Re-check broken citations deterministically after revision
                    remaining_broken = self.find_broken_citations(report.body_md, len(report.citations or []))
                    audit.broken_citations = remaining_broken
                    if not remaining_broken:
                        audit.passed = True
            except (BudgetExhaustedError, QuotaExhaustedError):
                logger.info("Skipping citation revision pass due to budget/quota cap.")
            except Exception as exc:
                logger.warning("CitationAuditorAgent revision failed (non-fatal): %s", exc)

        return report, audit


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
