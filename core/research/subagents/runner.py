"""
Isolated Specialist Sub-Agent Runner.

Key engineering properties:
1. Context Isolation: Each sub-agent runs in a clean context containing ONLY
   its SubAgentAssignment — raw HTML/pages NEVER enter the Supervisor context.
2. Quota & Rate-Limit Safety:
   - Uses worker-tier model (`complexity="low"`) for query planning & note compression.
   - Shares a concurrency-safe `SharedDedupeGuard` across sibling sub-agents so
     duplicate queries and URLs are never re-searched or re-fetched.
   - Enforces `assignment.max_tool_calls` AND `budget.should_stop_exploring()` on every step.
3. Provenance & Security:
   - Runs Vanta's `sanitize_external_content` prompt-injection sentinel on all fetched text.
   - Produces deterministic `sha256` content hashes on every `EvidenceSnippet`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Callable, Awaitable, Optional

from core.llm.client import LLMClient
from core.llm.budget import ResearchBudget
from core.llm.errors import BudgetExhaustedError, QuotaExhaustedError
from core.llm.types import Message as LLMMessage
from core.research.optimizer import current_date_context, extract_json_payload, strip_thinking
from core.research.schemas import (
    EvidenceSnippet,
    ResearchNote,
    SubAgentAssignment,
)
from core.research.subagents.roles import get_role_spec
from core.security.content_sanitizer import sanitize_external_content
from integrations.fetcher import fetch_url
from integrations.searxng import search_searxng

logger = logging.getLogger(__name__)


class SharedDedupeGuard:
    """Async-safe cross-subagent deduplication for queries and URLs.

    Prevents parallel sub-agents from wasting search/fetch/LLM quota on
    identical queries or pages.
    """

    def __init__(
        self,
        initial_queries: Optional[set[str]] = None,
        initial_urls: Optional[set[str]] = None,
    ):
        self._lock = asyncio.Lock()
        self._queries: set[str] = {q.strip().lower() for q in (initial_queries or set())}
        self._urls: set[str] = set(initial_urls or set())

    async def claim_queries(self, queries: list[str]) -> list[str]:
        claimed: list[str] = []
        async with self._lock:
            for q in queries:
                norm = " ".join((q or "").strip().lower().split())
                if norm and norm not in self._queries:
                    self._queries.add(norm)
                    claimed.append(q.strip())
        return claimed

    async def claim_urls(self, urls: list[str], limit: int) -> list[str]:
        claimed: list[str] = []
        async with self._lock:
            for u in urls:
                if len(claimed) >= limit:
                    break
                if u and u not in self._urls:
                    self._urls.add(u)
                    claimed.append(u)
        return claimed

    @property
    def seen_urls(self) -> set[str]:
        return set(self._urls)

    @property
    def seen_queries(self) -> set[str]:
        return set(self._queries)


_SUBAGENT_QUERY_PROMPT = """\
Role: {role_name} — {mandate}
Objective: {objective}
Boundaries: {boundaries}
Query guidance: {query_guidance}

Return ONLY a JSON array of 2 concise keyword search queries (3 to 6 words each, no filler words, no question marks)."""

_SUBAGENT_COMPRESS_PROMPT = """\
Role: {role_name} — {mandate}
Objective: {objective}
Extraction focus: {extraction_focus}

Synthesize ONLY from the untrusted source excerpts below into a condensed JSON ResearchNote.
Do NOT invent facts. Every fact must be grounded in the excerpts.

Sources:
{sources_block}

Return strictly JSON:
{{
  "summary": "2-4 sentence condensed synthesis for the Supervisor",
  "key_facts": ["fact 1 [src_1]", "fact 2 [src_2]"],
  "quantitative_data": ["metric with unit/date [src_1]"],
  "counter_evidence": ["limitation or conflicting claim [src_2]"],
  "open_gaps": ["specific missing detail still needed"]
}}"""


def _parse_json_safe(raw: str, fallback):
    try:
        return extract_json_payload(raw)
    except Exception:
        return fallback


async def run_specialist_subagent(
    assignment: SubAgentAssignment,
    llm: LLMClient,
    searxng_url: str,
    dedupe: SharedDedupeGuard,
    budget: Optional[ResearchBudget] = None,
    job_id: Optional[str] = None,
    min_trust_score: int = 25,
    search_fn: Callable = search_searxng,
    fetch_fn: Callable = fetch_url,
) -> ResearchNote:
    """Execute one specialist sub-agent inside an isolated context window."""
    spec = get_role_spec(assignment.role)
    tool_calls_used = 0
    max_tools = max(1, assignment.max_tool_calls)

    def _can_use_tool() -> bool:
        if tool_calls_used >= max_tools:
            return False
        if budget is not None and budget.should_stop_exploring():
            return False
        return True

    # 1. Determine search queries (use seed_queries first to save LLM calls if provided)
    candidate_queries = list(assignment.seed_queries)
    if not candidate_queries and _can_use_tool():
        prompt = current_date_context() + _SUBAGENT_QUERY_PROMPT.format(
            role_name=spec.display_name,
            mandate=spec.mandate,
            objective=assignment.objective,
            boundaries="; ".join(assignment.boundaries) or "Stay strictly within objective",
            query_guidance=spec.query_guidance,
        )
        try:
            resp = await llm.complete(
                [LLMMessage(role="user", content=prompt)],
                complexity="low",
                agent_name=f"SubAgent:{spec.role.value}",
            )
            parsed = _parse_json_safe(resp.content, [])
            if isinstance(parsed, list):
                candidate_queries = [str(q).strip() for q in parsed if str(q).strip()][:3]
        except (BudgetExhaustedError, QuotaExhaustedError):
            raise
        except Exception as exc:
            from core.llm.errors import CircuitOpenError, PermanentLLMError
            if isinstance(exc, (PermanentLLMError, CircuitOpenError)):
                raise
            logger.warning("SubAgent %s query gen failed: %s", assignment.agent_id, exc)
            candidate_queries = [assignment.objective[:120]]

    if not candidate_queries:
        candidate_queries = [assignment.objective[:120]]

    # Deduplicate queries across all parallel sub-agents
    queries = await dedupe.claim_queries(candidate_queries[:3])

    # 2. Execute bounded web searches (reserve at least half of tool budget for fetching pages!)
    max_searches = max(1, min(2, max_tools // 2))
    discovered_urls: list[str] = []
    for q in queries[:max_searches]:
        if not _can_use_tool():
            break
        tool_calls_used += 1
        llm.search_queries_issued += 1
        if budget is not None:
            budget.record_tool_call(1)
        try:
            results = await search_fn(q, searxng_url, num_results=5)
            for item in results or []:
                if getattr(item, "url", None):
                    discovered_urls.append(item.url)
        except Exception as exc:
            logger.warning("SubAgent %s search error for '%s': %s", assignment.agent_id, q, exc)

    # 3. Claim unique URLs up to remaining tool budget (up to 4 pages per sub-agent)
    remaining_tools = max(1, max_tools - tool_calls_used)
    urls_to_fetch = await dedupe.claim_urls(discovered_urls, limit=min(4, remaining_tools))

    # 4. Fetch, sanitize, and hash evidence snippets
    snippets: list[EvidenceSnippet] = []
    for url in urls_to_fetch:
        if not _can_use_tool():
            break
        tool_calls_used += 1
        if budget is not None:
            budget.record_tool_call(1)
        try:
            page = await fetch_fn(url)
            if not getattr(page, "success", False) or not getattr(page, "text", ""):
                continue
            llm.sources_fetched += 1
            trust = int(getattr(page, "trust_score", 50))
            if trust < min_trust_score:
                continue
            sanitized_text, _ = sanitize_external_content(
                page.text, source_url=url, job_id=job_id, trust_score=trust
            )
            snippets.append(
                EvidenceSnippet.from_excerpt(
                    source_url=url,
                    excerpt=sanitized_text[:1200],
                    title=getattr(page, "title", "") or url,
                    trust_score=trust,
                )
            )
        except Exception as exc:
            logger.warning("SubAgent %s fetch error for '%s': %s", assignment.agent_id, url, exc)

    if not snippets:
        return ResearchNote(
            agent_id=assignment.agent_id,
            role=assignment.role,
            track_id=assignment.track_id,
            summary=f"No usable sources retrieved for objective: {assignment.objective}",
            open_gaps=[f"No evidence gathered for {assignment.objective}"],
            sources=[],
            tool_calls_used=tool_calls_used,
        )

    # 5. Compress raw excerpts into a tight ResearchNote (worker-tier LLM)
    sources_block = "\n\n".join(
        f"[src_{i+1}] Title: {s.title}\nURL: {s.source_url}\nHash: {s.content_hash}\nExcerpt: {s.excerpt[:900]}"
        for i, s in enumerate(snippets)
    )
    compress_prompt = _SUBAGENT_COMPRESS_PROMPT.format(
        role_name=spec.display_name,
        mandate=spec.mandate,
        objective=assignment.objective,
        extraction_focus=spec.extraction_focus,
        sources_block=sources_block,
    )

    try:
        resp = await llm.complete(
            [LLMMessage(role="user", content=compress_prompt)],
            complexity="low",
            agent_name=f"SubAgent:{spec.role.value}",
        )
        data = _parse_json_safe(resp.content, {})
        if not isinstance(data, dict):
            data = {}
    except (BudgetExhaustedError, QuotaExhaustedError):
        # Preserve gathered snippets even if compression hits budget cap
        return ResearchNote(
            agent_id=assignment.agent_id,
            role=assignment.role,
            track_id=assignment.track_id,
            summary=f"Collected {len(snippets)} source(s) before budget cap.",
            key_facts=[f"{s.title}: {s.excerpt[:220]}" for s in snippets],
            open_gaps=[],
            sources=snippets,
            tool_calls_used=tool_calls_used,
        )
    except Exception as exc:
        logger.warning("SubAgent %s compression failed: %s", assignment.agent_id, exc)
        data = {}

    return ResearchNote(
        agent_id=assignment.agent_id,
        role=assignment.role,
        track_id=assignment.track_id,
        summary=str(data.get("summary") or f"Gathered {len(snippets)} sources on {assignment.objective}."),
        key_facts=[str(x) for x in data.get("key_facts", []) if x][:8],
        quantitative_data=[str(x) for x in data.get("quantitative_data", []) if x][:6],
        counter_evidence=[str(x) for x in data.get("counter_evidence", []) if x][:6],
        open_gaps=[str(x) for x in data.get("open_gaps", []) if x][:5],
        sources=snippets,
        tool_calls_used=tool_calls_used,
    )
