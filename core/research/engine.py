import asyncio
import json
import logging
import re
from typing import Callable, Awaitable

from core.llm.client import LLMClient
from core.llm.types import Message as LLMMessage
from core.llm.budget import ResearchBudget
from core.llm.errors import BudgetExhaustedError, QuotaExhaustedError
from core.research.schemas import BudgetPolicy, ResearchNote
from core.research.state import ResearchState, ValidatedSource, Finding
from core.research.agents.coordinator import CoordinatorAgent
from core.research.agents.supervisor import SupervisorAgent
from core.research.agents.gap_analyzer import GapAnalyzerAgent
from core.research.agents.citation_auditor import CitationAuditorAgent
from core.research.subagents.runner import SharedDedupeGuard
from core.events.bus import publish_job_event
from core.research.agents.search import SearchAgent
from core.research.agents.validator import ValidatorAgent
from core.research.agents.extractor import ExtractorAgent
from core.research.agents.contradiction import ContradictionAgent
from core.research.agents.synthesizer import SynthesizerAgent, ReportOutput
from core.research.agents.citation_verifier import CitationVerifierAgent
from core.research.modes import (
    get_mode_config, ModeConfig,
    VALID_CATEGORIES, CATEGORY_CLASSIFICATION_PROMPT,
)
from core.research.optimizer import current_date_context, strip_thinking
from integrations.searxng import search_searxng
from integrations.fetcher import fetch_url
from core.config import settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Planning prompt (Odysseus / IterResearch-inspired)
# ---------------------------------------------------------------------------

# Slim plan prompt — avoids multi-shot examples to save tokens
RESEARCH_PLAN_PROMPT = """\
Analyze this question and return a JSON research plan:
{question}

JSON fields:
- "sub_questions": 2-4 specific sub-questions
- "key_topics": key topics/angles
- "success_criteria": one sentence
"""

STOP_CHECK_PROMPT = """\
Is this research report comprehensive enough to answer: {question}?

Rounds: {round_num}/{max_rounds}
Report summary:
{report}

Reply ONLY "YES" or "NO" + one-sentence reason."""

# ---------------------------------------------------------------------------
# Progress callback types
# ---------------------------------------------------------------------------

class RoundResult:
    def __init__(
        self,
        round_number: int,
        new_findings: list[Finding],
        total_findings: int,
        progress_pct: int,
        sources: list[ValidatedSource],
    ):
        self.round_number = round_number
        self.new_findings = new_findings
        self.total_findings = total_findings
        self.progress_pct = progress_pct
        self.sources = sources


ProgressCallback = Callable[[RoundResult], Awaitable[None]]


async def _noop_progress(result: RoundResult) -> None:
    pass


# ---------------------------------------------------------------------------
# Main research function
# ---------------------------------------------------------------------------

async def run_research(
    question: str,
    llm: LLMClient,
    searxng_url: str,
    max_rounds: int = 3,
    on_progress: ProgressCallback = _noop_progress,
    cancelled: asyncio.Event | None = None,
    job_id: str | None = None,
    mode: str = "research",
    min_rounds: int = 2,
    max_empty_rounds: int = 2,
    synthesis_window: int = 6,
    budget_policy: BudgetPolicy | None = None,
    pause_after_plan: bool = False,
    approved_sub_questions: list[str] | None = None,
    use_multi_agent: bool = True,
    search_fn: Callable | None = None,
):
    # Validate self-hosted providers that need an explicit base_url
    _provider = getattr(llm.config, "provider", "")
    _base_url = getattr(llm.config, "base_url", "") or ""
    _NEEDS_CUSTOM_URL = {"ollama_cloud"}
    if _provider in _NEEDS_CUSTOM_URL and "localhost" not in _base_url and "api.ollama.com" not in _base_url:
        if _base_url in ("", "https://api.ollama.com/v1"):
            return ReportOutput(
                query=question,
                summary="Provider requires a custom base URL.",
                body_md=(
                    f"**{_provider}** requires you to specify the remote endpoint URL.\n\n"
                    "In the console → LLM Settings, set **Base URL Override** to your "
                    "Ollama-compatible API endpoint (e.g. `http://your-server:11434/v1`)."
                ),
                citations=[],
            )
    mode_config = get_mode_config(mode)
    policy = budget_policy or BudgetPolicy.for_mode(mode_config.name)
    requested_rounds = max_rounds if max_rounds else mode_config.default_rounds
    effective_rounds = min(requested_rounds, mode_config.max_rounds_cap, policy.max_rounds)
    state = ResearchState(
        question=question,
        max_rounds=effective_rounds,
        mode=mode_config.name,
        mode_config=mode_config,
        budget=ResearchBudget.from_policy(policy),
    )
    # Wire budget into the LLM client so every call auto-records token & USD usage
    attach_fn = getattr(llm, "attach_budget", None)
    if callable(attach_fn):
        res = attach_fn(state.budget)
        if asyncio.iscoroutine(res):
            res.close()
    max_conc = min(settings.extraction_concurrency, max(1, policy.max_parallel_subagents))
    sem = asyncio.Semaphore(max_conc)

    from core.research.memory import MemoryStore
    memory = MemoryStore(job_id=job_id, llm=llm) if job_id else None

    # -----------------------------------------------------------------------
    # Instantiate agents
    # -----------------------------------------------------------------------
    coordinator_agent = CoordinatorAgent(llm)
    search_agent = SearchAgent(llm)
    validator_agent = ValidatorAgent(llm)
    extractor_agent = ExtractorAgent(llm)
    contradiction_agent = ContradictionAgent(llm)
    from core.research.agents.challenge import ChallengeAgent
    challenge_agent = ChallengeAgent(llm)
    synthesizer_agent = SynthesizerAgent(llm)
    citation_verifier_agent = CitationVerifierAgent(llm)

    # -----------------------------------------------------------------------
    # PLAN: analyze question, create structured ResearchBrief and ResearchPlan
    # -----------------------------------------------------------------------
    from core.llm.errors import CircuitOpenError, PermanentLLMError
    from core.research.planning.brief import understand_question
    from core.research.planning.plan import create_research_plan

    try:
        state.brief = await understand_question(question, llm)
        if approved_sub_questions:
            state.brief.sub_questions = list(approved_sub_questions)
        state.plan = await create_research_plan(state.brief, llm)
    except (PermanentLLMError, QuotaExhaustedError, CircuitOpenError) as exc:
        err_msg = str(exc)
        logger.error("Fatal LLM auth/quota error during planning — aborting immediately: %s", err_msg)
        is_auth = isinstance(exc, PermanentLLMError) or any(k in err_msg.lower() for k in ("401", "403", "auth", "api key"))
        title = "LLM Authentication / Key Error" if is_auth else "Provider Quota / Rate Limit Reached"
        return ReportOutput(
            query=question,
            summary=f"{title}: {err_msg}",
            body_md=(
                f"### {title}\n\n"
                f"Vanta could not reach your LLM provider:\n\n"
                f"> `{err_msg}`\n\n"
                "**How to fix:**\n"
                "- Open **API Key** in the top bar and paste a valid key (Gemini, Groq, OpenAI, Anthropic, or OpenRouter)\n"
                "- If using OpenRouter free tier (`:free`), note it caps at 50 requests/day across all free models\n"
                "- Or switch to local **Ollama** (`http://localhost:11434/v1`) with zero quota limits"
            ),
            citations=[],
            warnings=[err_msg],
            status="failed",
        )
    state.research_plan = state.plan.to_text_summary()
    logger.info(f"Structured Research Plan created with {len(state.plan.search_tracks)} tracks.")

    # Category from brief
    state.category = state.brief.question_type.value

    # HITL Plan Approval Gate: pause before spending exploration quota
    if pause_after_plan:
        plan_report = ReportOutput(
            query=question,
            summary="Research plan ready for approval.",
            body_md=state.research_plan,
            citations=[],
            status="awaiting_approval",
        )
        plan_report.plan_data = {
            "brief": state.brief.to_dict(),
            "sub_questions": list(state.plan.sub_questions),
            "search_tracks": [
                {
                    "track_id": t.track_id,
                    "sub_question": t.sub_question,
                    "focus_areas": t.focus_areas,
                    "preferred_source_types": t.preferred_source_types,
                    "is_critical": t.is_critical,
                }
                for t in state.plan.search_tracks
            ],
            "stopping_conditions": list(state.plan.stopping_conditions),
            "budget": state.budget.summary(),
        }
        return plan_report

    # -----------------------------------------------------------------------
    # Research loop (Multi-Agent Supervisor + Parallel Sub-Agents OR Legacy)
    # -----------------------------------------------------------------------
    consecutive_empty_rounds = 0
    _last_search_error: str | None = None

    if use_multi_agent:
        supervisor = SupervisorAgent(llm)
        gap_analyzer = GapAnalyzerAgent(llm)
        dedupe = SharedDedupeGuard()
        last_gap = None

        # Use SearchRouter when Tavily/Exa/Deep academic search is configured;
        # keep `search_searxng` directly when unconfigured so test patches work seamlessly.
        active_search_fn = search_fn or search_searxng
        if search_fn is None and (settings.tavily_api_key or settings.exa_api_key or mode_config.name == "deep"):
            from integrations.search.router import SearchRouter
            router = SearchRouter.from_config(
                searxng_url=searxng_url,
                tavily_api_key=settings.tavily_api_key or None,
                exa_api_key=settings.exa_api_key or None,
                include_academic=(mode_config.name == "deep"),
            )
            active_search_fn = router.search_compat

        active_fetch_fn = fetch_url
        if settings.firecrawl_api_key or settings.crawl4ai_url:
            from integrations.reader import PageReader
            reader = PageReader(
                firecrawl_api_key=settings.firecrawl_api_key or None,
                crawl4ai_url=settings.crawl4ai_url or None,
                fallback_fetch_fn=fetch_url,
            )
            active_fetch_fn = reader.read

        while not state.is_done:
            if cancelled and cancelled.is_set():
                break
            if state.current_round > state.max_rounds:
                break
            if state.budget and state.budget.should_stop_exploring():
                logger.info(
                    "Budget reserve triggered at round %d — stopping exploration. %s",
                    state.current_round, state.budget.summary()
                )
                break

            assignments = supervisor.plan_assignments(state, policy, gap_analysis=last_gap)
            if not assignments:
                break

            await publish_job_event(job_id, "subagent.dispatched", {
                "round": state.current_round,
                "agents": [{"id": a.agent_id, "role": a.role.value, "track_id": a.track_id} for a in assignments],
            })

            round_notes, sa_warnings = await supervisor.dispatch_parallel(
                assignments=assignments,
                searxng_url=searxng_url,
                dedupe=dedupe,
                budget=state.budget,
                policy=policy,
                job_id=job_id,
                min_trust_score=mode_config.min_trust_score,
                search_fn=active_search_fn,
                fetch_fn=active_fetch_fn,
            )
            state.warnings.extend(sa_warnings)
            state.notes.extend(round_notes)

            await publish_job_event(job_id, "subagent.completed", {
                "round": state.current_round,
                "notes_count": len(round_notes),
                "budget": state.budget.summary() if state.budget else {},
            })

            new_sources, new_findings = _notes_to_sources_and_findings(
                round_notes, round_number=state.current_round
            )
            state.sources.extend(new_sources)
            state.findings.extend(new_findings)

            if not new_findings:
                consecutive_empty_rounds += 1
                if consecutive_empty_rounds >= max_empty_rounds:
                    logger.warning("Multi-agent search dry after %d rounds; stopping early.", consecutive_empty_rounds)
                    break
            else:
                consecutive_empty_rounds = 0

            # Incremental evolving report: skip in 1-round / brief mode to save LLM quota
            if new_findings and effective_rounds > 1 and mode_config.name != "brief":
                window_findings = new_findings[-synthesis_window:]
                try:
                    state.evolving_report = await synthesizer_agent.synthesize_round(state, window_findings)
                except (BudgetExhaustedError, QuotaExhaustedError) as exc:
                    state.warnings.append(f"Incremental synthesis stopped by budget/quota: {exc}")
                    break

            # Contradiction detection: skip in brief / 1-round mode to save quota
            if (
                effective_rounds > 1
                and mode_config.name != "brief"
                and (state.budget is None or not state.budget.should_stop_exploring())
            ):
                try:
                    state.contradictions = await contradiction_agent.run(state)
                except Exception as exc:
                    logger.warning("Contradiction detection failed (non-fatal): %s", exc)

            await on_progress(RoundResult(
                round_number=state.current_round,
                new_findings=new_findings,
                total_findings=len(state.findings),
                progress_pct=int((state.current_round / max(1, effective_rounds)) * 90),
                sources=new_sources,
            ))

            # Gap Analyzer decides whether to run another targeted round
            gap = await gap_analyzer.analyze(state, state.notes, policy)
            state.gap_history.append(gap)
            last_gap = gap
            await publish_job_event(job_id, "gap.analyzed", {
                "round": state.current_round,
                "should_continue": gap.should_continue,
                "reason": gap.reason,
                "track_coverage": gap.track_coverage,
            })
            state.current_round += 1

            if not gap.should_continue:
                logger.info("GapAnalyzer stopped exploration: %s", gap.reason)
                break
    else:
        while not state.is_done:
            if cancelled and cancelled.is_set():
                break

            # Hard stop on round count
            if state.current_round > state.max_rounds:
                break

            # Budget: stop exploring if finalization reserve is threatened
            if state.budget and state.budget.should_stop_exploring():
                logger.info(
                    "Budget reserve triggered at round %d — stopping exploration. %s",
                    state.current_round, state.budget.summary()
                )
                break

            # 1. Coordinator decides next step (round-count guard + quick sanity check)
            try:
                decision = await coordinator_agent.run(state)
            except (BudgetExhaustedError, QuotaExhaustedError) as exc:
                logger.warning("Stopping exploration due to budget/quota limit: %s", exc)
                state.warnings.append(f"Exploration stopped early: {exc}")
                break
            if decision == "SYNTHESIZE":
                break

            # 2. Search Agent — date-grounded, plan-aware, query-deduped
            try:
                queries = await search_agent.run(state)
            except (BudgetExhaustedError, QuotaExhaustedError) as exc:
                logger.warning("Stopping exploration during search planning: %s", exc)
                state.warnings.append(f"Exploration stopped early: {exc}")
                break
            llm.search_queries_issued += len(queries)
            if state.budget:
                state.budget.record_tool_call(len(queries))
            state.queries.extend(queries)

            search_tasks = [search_searxng(q, searxng_url, num_results=5) for q in queries]
            search_results_nested = await asyncio.gather(*search_tasks, return_exceptions=True)

            urls = []
            seen = {f.url for f in state.findings}
            for result_list in search_results_nested:
                if isinstance(result_list, Exception):
                    _last_search_error = str(result_list)
                    logger.warning(f"Search error: {result_list}")
                    continue
                if isinstance(result_list, list):
                    for r in result_list:
                        if r.url not in seen:
                            urls.append(r.url)
                            seen.add(r.url)

            # 3. Fetch → Validator → Extractor pipeline
            async def process_url(url: str):
                async with sem:
                    if state.budget and state.budget.should_stop_exploring():
                        return None
                    page = await fetch_url(url)
                    if not page.success:
                        return None
                    llm.sources_fetched += 1
                    if state.budget:
                        state.budget.record_tool_call(1)

                    from core.security.content_sanitizer import sanitize_external_content
                    sanitized_text, provenance = sanitize_external_content(
                        page.text, source_url=url, job_id=job_id, trust_score=getattr(page, "trust_score", 50)
                    )
                    page.text = sanitized_text

                    validated_source = await validator_agent.run(page)
                    validated_source.provenance = provenance.to_dict()
                    validated_source.data_label = provenance.data_label.value
                    if validated_source.trust_score < mode_config.min_trust_score:
                        return None

                    findings = await extractor_agent.run(
                        validated_source, question, state.current_round, memory, mode_config=mode_config
                    )
                    return (validated_source, findings)

            extract_tasks = [process_url(url) for url in urls[:10]]  # cap per-round fetches
            results = await asyncio.gather(*extract_tasks, return_exceptions=True)

            new_findings: list[Finding] = []
            new_sources: list[ValidatedSource] = []
            for r in results:
                if isinstance(r, tuple):
                    source, findings = r
                    new_sources.append(source)
                    new_findings.extend(findings)
                    for f in findings:
                        claim_obj = getattr(f, "atomic_claim", None)
                        if claim_obj is not None:
                            state.claims.append(claim_obj)

            state.sources.extend(new_sources)
            state.findings.extend(new_findings)

            # 4. Empty-round guard
            if not new_findings:
                consecutive_empty_rounds += 1
                err_detail = f" (last error: {_last_search_error})" if _last_search_error else ""
                logger.warning(
                    f"Round {state.current_round}: no new findings "
                    f"({consecutive_empty_rounds} consecutive empty rounds){err_detail}"
                )
                if consecutive_empty_rounds >= max_empty_rounds:
                    logger.warning(
                        f"Search appears dry — stopping early{err_detail}. "
                        "Check SearXNG and ensure search engines are reachable."
                    )
                    break
            else:
                consecutive_empty_rounds = 0
                _last_search_error = None

            # 5. Incremental synthesis — update evolving report each round (sliding window)
            if new_findings:
                window_findings = new_findings[-synthesis_window:]
                state.evolving_report = await synthesizer_agent.synthesize_round(state, window_findings)

            # 6. Contradiction detection (graceful degradation)
            try:
                state.contradictions = await contradiction_agent.run(state)
            except Exception as exc:
                logger.warning(f"Contradiction detection failed (non-fatal): {exc}")
                state.warnings.append(f"Contradiction detection failed in round {state.current_round}: {exc}")

            # 7. Challenge / Devil's Advocate stage (falsification & counterevidence)
            try:
                new_challenges = await challenge_agent.run(state)
                if new_challenges:
                    state.challenges.extend(new_challenges)
                    # Seed suggested investigation query into next search round
                    for ch in new_challenges:
                        if ch.suggested_investigation_query and ch.suggested_investigation_query not in state.queries_used:
                            state.queries.append(ch.suggested_investigation_query)
            except Exception as exc:
                logger.warning(f"ChallengeAgent failed (non-fatal): {exc}")

            # 7. Progress callback — include budget info
            await on_progress(RoundResult(
                round_number=state.current_round,
                new_findings=new_findings,
                total_findings=len(state.findings),
                progress_pct=int((state.current_round / effective_rounds) * 90),
                sources=new_sources,
            ))

            state.current_round += 1

            # 8. LLM-driven stop check (after min_rounds)
            if state.current_round > min_rounds and state.evolving_report:
                should_stop = await _should_stop(question, state.evolving_report, state.current_round - 1, effective_rounds, llm)
                if should_stop:
                    logger.info(f"LLM decided to stop after round {state.current_round - 1}")
                    break

    # -----------------------------------------------------------------------
    # Final report
    # -----------------------------------------------------------------------
    if not state.findings:
        quota_warns = [w for w in state.warnings if any(k in w.lower() for k in ("quota", "rate", "circuit", "credit", "429", "401", "403"))]
        if quota_warns:
            return ReportOutput(
                query=question,
                summary="Provider quota or rate limit reached before research could complete.",
                body_md=(
                    "### Provider Quota / Rate Limit Reached\n\n"
                    f"Your LLM provider rejected requests before sources could be processed:\n\n"
                    f"> `{quota_warns[0]}`\n\n"
                    "**How to fix:**\n"
                    "- Switch to a key with remaining daily quota (OpenRouter free tier is capped at 50 requests/day across all free models)\n"
                    "- Or use a paid model preset / local Ollama (`http://localhost:11434/v1`)"
                ),
                citations=[],
                warnings=list(state.warnings),
                status="failed",
            )
        err_detail = f"\n\n**Search error:** {_last_search_error}" if _last_search_error else ""
        return ReportOutput(
            query=question,
            summary="No findings could be gathered for this query.",
            body_md=(
                "No findings could be gathered. The search rounds returned no usable content.\n\n"
                "**Possible causes:**\n"
                "- The model is rate-limited (avoid `openrouter/free`; use a specific model)\n"
                "- Search queries did not match relevant pages\n"
                "- Fetched pages are paywalled or JS-rendered"
                + err_detail
            ),
            citations=[],
        )

    # Pre-synthesis: Evidence Audit and Structured Report Planning (skip LLM call in brief/1R mode)
    if mode_config.name != "brief" and effective_rounds > 1:
        try:
            from core.research.synthesis.planner import audit_evidence, create_report_plan
            audit_result = audit_evidence(state)
            state.report_plan = await create_report_plan(state, audit_result, llm)
        except Exception as exc:
            logger.warning(f"Evidence audit/report planning failed (non-fatal): {exc}")

    try:
        report = await synthesizer_agent.run(state)
        if not (report.body_md or "").strip():
            logger.warning("Synthesizer returned empty body_md; using evolving/fallback report")
            evolving = (state.evolving_report or "").strip()
            fallback_body = evolving if len(evolving.split()) >= 40 else _fallback_report(question, state.findings)
            report.body_md = fallback_body
            if not (report.summary or "").strip():
                report.summary = f"Research completed with {len(state.findings)} findings."
            state.warnings.append("Synthesizer returned empty output; used fallback compilation")
    except Exception as exc:
        logger.warning(f"Final synthesis failed; compiling fallback report: {exc}")
        state.warnings.append(f"Synthesizer failed: {exc}; fallback report generated")
        fallback_body = _fallback_report(question, state.findings)
        report = ReportOutput(
            query=question,
            summary=f"Research completed with {len(state.findings)} findings (synthesis failed).",
            body_md=fallback_body,
            citations=[
                {"id": f"src_{i+1}", "url": f.url, "title": f.title}
                for i, f in enumerate(state.findings)
            ],
            warnings=list(state.warnings),
            status="completed_with_warnings",
        )

    # Claim verification (audit against atomic claims & findings)
    try:
        from core.research.agents.claim_verifier import ClaimVerifierAgent
        claim_verifier = ClaimVerifierAgent(llm)
        await claim_verifier.run(state, report)
    except Exception as exc:
        logger.warning(f"Claim verification failed (non-fatal): {exc}")

    # Citation entailment & syntax verification
    try:
        report = await citation_verifier_agent.run(state, report)
    except Exception as exc:
        logger.warning(f"Citation verification failed (non-fatal): {exc}")
        state.warnings.append(f"Citation verification failed: {exc}")
        if hasattr(report, "status"):
            report.status = "completed_with_warnings"

    # Closed-loop Citation Auditor / Critic (content-hash provenance + 1-pass bounded revision)
    try:
        auditor = CitationAuditorAgent(llm)
        report, audit_report = await auditor.audit_and_revise(state, report)
        report.audit_report = audit_report.model_dump()
        await publish_job_event(job_id, "audit.completed", {
            "groundedness_score": audit_report.groundedness_score,
            "passed": audit_report.passed,
            "broken_citations": audit_report.broken_citations,
        })
        if not audit_report.passed:
            state.warnings.append(
                f"CitationAuditor: groundedness={audit_report.groundedness_score:.2f}, "
                f"broken={len(audit_report.broken_citations)}"
            )
    except Exception as exc:
        logger.warning(f"CitationAuditorAgent failed (non-fatal): {exc}")

    # Final editing (density, flow, redundancy reduction, citation preservation)
    try:
        from core.research.agents.editor import EditorAgent
        editor = EditorAgent(llm)
        report = await editor.run(state, report)
    except Exception as exc:
        logger.warning(f"EditorAgent failed (non-fatal): {exc}")

    # Final Quality Gate evaluation
    try:
        from core.research.quality.gate import evaluate_quality_gate
        gate_result = evaluate_quality_gate(state, report)
        if not gate_result.passed:
            for issue in gate_result.issues:
                if issue not in state.warnings:
                    state.warnings.append(f"QualityGate: {issue}")
    except Exception as exc:
        logger.warning(f"Final quality gate evaluation failed (non-fatal): {exc}")

    if state.warnings and hasattr(report, "warnings"):
        for w in state.warnings:
            if w not in report.warnings:
                report.warnings.append(w)
        if report.warnings and getattr(report, "status", "") == "completed":
            report.status = "completed_with_warnings"

    return report


def _notes_to_sources_and_findings(
    notes: list[ResearchNote],
    round_number: int,
) -> tuple[list[ValidatedSource], list[Finding]]:
    """Convert condensed ResearchNotes into ValidatedSources and Findings for downstream synthesis."""
    sources: list[ValidatedSource] = []
    findings: list[Finding] = []
    seen_urls: set[str] = set()

    for note in notes:
        combined_facts = list(note.key_facts) + list(note.quantitative_data)
        if note.counter_evidence:
            combined_facts.extend(f"[Counter-evidence] {c}" for c in note.counter_evidence)
        facts_text = "\n".join(combined_facts) if combined_facts else note.summary

        for snip in note.sources:
            if snip.source_url not in seen_urls:
                seen_urls.add(snip.source_url)
                sources.append(
                    ValidatedSource(
                        url=snip.source_url,
                        title=snip.title or snip.source_url,
                        text=snip.excerpt,
                        trust_score=snip.trust_score,
                        flags="None",
                        provenance={"content_hash": snip.content_hash, "role": note.role.value, "track_id": note.track_id},
                    )
                )
            findings.append(
                Finding(
                    url=snip.source_url,
                    title=snip.title or snip.source_url,
                    facts=facts_text,
                    round_number=round_number,
                    trust_score=snip.trust_score,
                    rational=f"[{note.role.value} | {note.track_id}]",
                    evidence=f"[hash:{snip.content_hash}] {snip.excerpt}",
                    summary=note.summary,
                )
            )
    return sources, findings


# ---------------------------------------------------------------------------
# Fallback report compiler (Odysseus-inspired)
# ---------------------------------------------------------------------------

def _fallback_report(question: str, findings: list) -> str:
    """Compile gathered findings into a basic markdown report.

    Used when the LLM synthesis step produced no output (e.g. it timed out)
    but the search rounds did collect findings — so the user still gets the
    material that was gathered instead of a bare 'No findings' message.
    """
    parts = [
        f"# {question}\n",
        f"_Automatic synthesis did not complete. This report lists the "
        f"{len(findings)} finding(s) gathered during research._\n",
    ]
    for i, f in enumerate(findings, 1):
        url = getattr(f, "url", "")
        title = getattr(f, "title", "") or url
        summary = getattr(f, "summary", "") or ""
        evidence = getattr(f, "evidence", "") or ""
        facts = str(getattr(f, "facts", "") or "")
        if summary and not summary.startswith("Gathered "):
            content = summary
        elif evidence:
            content = evidence[:2000]
        else:
            content = facts[:2000] or summary
        parts.append(f"**{i}. [{title}]({url})**\n\n{content}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Planning helper
# ---------------------------------------------------------------------------

async def _create_plan(question: str, llm: LLMClient) -> str:
    """LLM analyzes the question and creates a structured research plan."""
    prompt = current_date_context() + RESEARCH_PLAN_PROMPT.format(question=question)
    try:
        response = await llm.complete(
            [LLMMessage(role="user", content=prompt)],
            complexity="low",
            agent_name="CoordinatorAgent",
        )
        text = strip_thinking(response.content) or ""
        # Parse JSON plan
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-z]*\n?", "", text).rstrip("`").strip()
        try:
            parsed = json.loads(text)
            parts = []
            if parsed.get("sub_questions"):
                parts.append("Sub-questions: " + "; ".join(parsed["sub_questions"]))
            if parsed.get("key_topics"):
                parts.append("Key topics: " + ", ".join(parsed["key_topics"]))
            if parsed.get("success_criteria"):
                parts.append("Success: " + parsed["success_criteria"])
            return "\n".join(parts) if parts else text
        except (json.JSONDecodeError, AttributeError):
            return text
    except Exception as e:
        logger.warning(f"Research planning failed: {e}")
        return ""


# ---------------------------------------------------------------------------
# Category classifier
# ---------------------------------------------------------------------------

async def _classify_category(question: str, llm: LLMClient) -> str | None:
    """Fast one-shot LLM call to classify the research question."""
    prompt = CATEGORY_CLASSIFICATION_PROMPT.format(question=question)
    try:
        response = await llm.complete(
            [LLMMessage(role="user", content=prompt)],
            complexity="low",
            agent_name="CoordinatorAgent",
        )
        cat = (strip_thinking(response.content) or "").strip().lower()
        # Clean up and match
        first = cat.split()[0].strip(".,\"'*:") if cat.split() else ""
        if first in VALID_CATEGORIES:
            return first
        for c in VALID_CATEGORIES:
            if c in cat:
                return c
        return None
    except Exception as e:
        logger.warning(f"Category classification failed: {e}")
        return None


# ---------------------------------------------------------------------------
# LLM-driven stop check
# ---------------------------------------------------------------------------

async def _should_stop(
    question: str,
    report: str,
    round_num: int,
    max_rounds: int,
    llm: LLMClient,
) -> bool:
    """Let the LLM decide whether the report is comprehensive enough."""
    prompt = STOP_CHECK_PROMPT.format(
        question=question,
        report=report[:1500],  # tight cap — just enough to judge completeness
        round_num=round_num,
        max_rounds=max_rounds,
    )
    try:
        response = await llm.complete(
            [LLMMessage(role="user", content=prompt)],
            complexity="low",
            agent_name="CoordinatorAgent",
        )
        clean = strip_thinking(response.content or "").strip()
        # Tolerate "**YES**", "Yes.", etc.
        answer = re.sub(r'^[\s*_`"\'>#\-]+', "", clean).upper()
        logger.info(f"Stop decision (round {round_num}): {clean[:120]}")
        return answer.startswith("YES")
    except Exception as e:
        logger.warning(f"Stop decision failed: {e}")
        return False  # continue on error
