import uuid
import json
from datetime import datetime, timezone
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from typing import Optional
from sqlalchemy import select
from db.session import get_db_session
from db.models.research_job import ResearchJob
from db.models.report import Report
from db.models.source import Source
from arq import create_pool
from core.queue.worker import get_redis_settings
from core.llm.client import LLMClient
from core.llm.types import LLMConfig, Message as LLMMessage
from core.research.modes import get_mode_config, list_available_modes
from core.research.schemas import BudgetPolicy, PlanApprovalRequest
router = APIRouter(prefix="/v1", tags=["research"])


class ResearchRequest(BaseModel):
    query: str
    max_rounds: int = 3
    priority: int = 3
    mode: Optional[str] = "research"
    model_override: Optional[str] = None
    metadata: Optional[dict] = None
    provider: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    worker_model: Optional[str] = None
    auto_approve: bool = True
    budget: Optional[BudgetPolicy] = None


class ResearchResponse(BaseModel):
    id: str
    status: str
    query: str
    mode: Optional[str] = "research"
    created_at: str


class ChatMessage(BaseModel):
    role: str
    content: str

class ChatRequest(BaseModel):
    message: str
    history: list[ChatMessage] = []
    provider: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None


class BatchResearchRequest(BaseModel):
    queries: list[str]
    mode: Optional[str] = "research"
    max_rounds: int = 3
    total_max_cost_usd: float = 5.0
    auto_approve: bool = True
    worker_model: Optional[str] = None


@router.get("/modes")
async def get_modes():
    return {"modes": list_available_modes()}


@router.post("/research", response_model=ResearchResponse, status_code=202)
async def submit_research(body: ResearchRequest, request: Request):
    from core.sentinel.policy import validate_job_policy
    from core.raas.control_plane import get_idempotency_store
    from fastapi import HTTPException

    # Idempotency-Key guard: prevent duplicate job creation / double billing on retries
    idem_key = request.headers.get("Idempotency-Key")
    tenant_scope = getattr(request.state, "org_id", None) or "byok"
    if idem_key:
        existing_id = get_idempotency_store().get(tenant_scope, idem_key)
        if existing_id:
            async with get_db_session() as db:
                existing_job = await db.get(ResearchJob, existing_id)
                if existing_job:
                    return ResearchResponse(
                        id=existing_job.id,
                        status=existing_job.status,
                        query=existing_job.query,
                        mode=getattr(existing_job, "mode", None) or "research",
                        created_at=existing_job.created_at.isoformat(),
                    )

    provider = body.provider or (
        getattr(request.state, "transient_backend", None) or {}
    ).get("provider")

    # Phase 4: Sentinel gate — enforced before anything else runs
    sentinel = validate_job_policy(
        query=body.query,
        provider=provider,
        requested_rounds=body.max_rounds or 3,
    )
    if not sentinel.allowed:
        raise HTTPException(status_code=422, detail={"error": sentinel.reason, "code": "SENTINEL_REJECTED"})

    # Use sanitized query from this point forward
    sanitized_query = sentinel.sanitized_query

    job_id = f"job_{uuid.uuid4().hex[:12]}"

    transient_backend = getattr(request.state, "transient_backend", None)

    final_backend = transient_backend.copy() if transient_backend else {}
    if body.provider:
        final_backend["provider"] = body.provider
    if body.api_key:
        final_backend["api_key"] = body.api_key
    if body.base_url:
        final_backend["base_url"] = body.base_url
    if body.model:
        final_backend["model"] = body.model
    if body.worker_model:
        final_backend["worker_model"] = body.worker_model

    mode_cfg = get_mode_config(body.mode)
    metadata = dict(body.metadata) if body.metadata else {}
    metadata["mode"] = mode_cfg.name
    metadata["auto_approve"] = body.auto_approve
    if body.budget is not None:
        metadata["budget"] = body.budget.model_dump()


    if final_backend:
        if "api_key" in final_backend and final_backend["api_key"]:
            from core.security.encryption import encrypt
            from core.security.credentials.broker import store as broker_store
            raw_key = final_backend["api_key"]
            # Phase 3: store in broker — plaintext never written to DB
            cred_id = await broker_store(
                api_key=raw_key,
                provider=final_backend.get("provider", "openai"),
                model=final_backend.get("model", "gpt-4o"),
                base_url=final_backend.get("base_url", "https://api.openai.com/v1"),
            )
            # Also store encrypted blob in transient_backend so ARQ workers
            # can restore the credential into their own broker instance.
            final_backend["api_key_encrypted"] = encrypt(raw_key).decode("utf-8")
            final_backend["credential_id"] = cred_id
            final_backend.pop("api_key", None)
            metadata["credential_id"] = cred_id
        metadata["transient_backend"] = final_backend


    rounds = body.max_rounds if body.max_rounds else mode_cfg.default_rounds
    effective_rounds = min(rounds, mode_cfg.max_rounds_cap)

    async with get_db_session() as db:
        job = ResearchJob(
            id=job_id,
            query=sanitized_query,   # Sentinel-sanitized, never raw user input

            status="queued",
            mode=mode_cfg.name,
            max_rounds=effective_rounds,
            priority=max(1, min(5, body.priority)),
            model_override=body.model_override,
            metadata_json=json.dumps(metadata) if metadata else None,
            created_at=datetime.now(timezone.utc),
        )
        db.add(job)


    request.state.query_text = body.query

    redis = await create_pool(get_redis_settings())
    await redis.enqueue_job("run_research_job", job_id, _job_id=job_id)
    await redis.aclose()

    if idem_key:
        get_idempotency_store().set(tenant_scope, idem_key, job_id)

    return ResearchResponse(
        id=job_id,
        status="queued",
        query=body.query,
        mode=mode_cfg.name,
        created_at=job.created_at.isoformat(),
    )


@router.post("/research/batch", status_code=202)
async def submit_research_batch(body: BatchResearchRequest, request: Request):
    """Submit up to 25 research jobs under a single shared USD cost ceiling."""
    if not body.queries or len(body.queries) > 25:
        raise HTTPException(status_code=422, detail="Batch must contain between 1 and 25 queries.")

    per_job_cost = round(max(0.05, body.total_max_cost_usd / len(body.queries)), 4)
    base_policy = BudgetPolicy.for_mode(body.mode or "research")
    shared_budget = base_policy.model_copy(update={"max_cost_usd": per_job_cost})

    batch_id = f"bat_{uuid.uuid4().hex[:12]}"
    created_jobs = []
    for q in body.queries:
        sub_req = ResearchRequest(
            query=q,
            mode=body.mode,
            max_rounds=body.max_rounds,
            auto_approve=body.auto_approve,
            worker_model=body.worker_model,
            budget=shared_budget,
            metadata={"batch_id": batch_id},
        )
        res = await submit_research(sub_req, request)
        created_jobs.append(res.model_dump())

    return {
        "batch_id": batch_id,
        "count": len(created_jobs),
        "total_max_cost_usd": body.total_max_cost_usd,
        "per_job_max_cost_usd": per_job_cost,
        "jobs": created_jobs,
    }


@router.get("/research/{job_id}")
async def get_research_job(job_id: str, request: Request):
    async with get_db_session() as db:
        job = await db.get(ResearchJob, job_id)

    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    duration_seconds = 0
    if job.finished_at and job.started_at:
        duration_seconds = max(0, int((job.finished_at - job.started_at).total_seconds()))
    elif job.started_at:
        duration_seconds = max(0, int((datetime.now(timezone.utc) - job.started_at).total_seconds()))

    response_data = {
        "id": job.id,
        "status": job.status,
        "query": job.query,
        "mode": getattr(job, "mode", None) or "research",
        "duration_seconds": duration_seconds,
        "created_at": job.created_at.isoformat(),
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "error": job.error,
    }
    if job.metadata_json:
        try:
            meta = json.loads(job.metadata_json)
            if "plan" in meta:
                response_data["plan"] = meta["plan"]
            if "budget" in meta:
                response_data["budget"] = meta["budget"]
        except Exception:
            pass

    if job.status in ("running", "completed"):
        async with get_db_session() as db:
            sources_result = await db.execute(select(Source).where(Source.job_id == job_id))
            sources = sources_result.scalars().all()
            
            partial_sources = []
            max_round = 0
            for s in sources:
                partial_sources.append({
                    "url": s.url,
                    "title": s.title,
                    "excerpt": s.excerpt,
                    "round_number": s.round_number
                })
                if s.round_number > max_round:
                    max_round = s.round_number
            
            response_data["partial_sources"] = partial_sources
            response_data["rounds_completed"] = max_round

    if job.status == "completed":
        async with get_db_session() as db:
            result = await db.execute(select(Report).where(Report.job_id == job_id))
            report = result.scalar_one_or_none()

            from db.models.usage_record import UsageRecord
            usage_res = await db.execute(select(UsageRecord).where(UsageRecord.job_id == job_id))
            usage = usage_res.scalar_one_or_none()
            if usage:
                response_data["usage"] = {
                    "tokens_in": usage.tokens_in,
                    "tokens_out": usage.tokens_out,
                    "sources_fetched": usage.sources_fetched,
                    "search_queries_issued": usage.search_queries_issued,
                    "duration_seconds": usage.duration_seconds,
                }

        if report:
            content_json = json.loads(report.content_json) if report.content_json else {}
            response_data["report"] = {
                "id": report.id,
                "summary": report.summary,
                "body_md": report.content_md,
                "citations": content_json.get("citations", []),
            }

    return response_data


@router.get("/research/{job_id}/trace")
async def get_research_trace(job_id: str, request: Request):
    """Return full agent execution trace and cost breakdown for observability."""
    from db.models.tenant import AgentTrace

    async with get_db_session() as db:
        job = await db.get(ResearchJob, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        res = await db.execute(
            select(AgentTrace).where(AgentTrace.job_id == job_id).order_by(AgentTrace.created_at.asc())
        )
        traces = res.scalars().all()

    total_tokens = sum((t.tokens_in + t.tokens_out) for t in traces)
    total_cost = round(sum(t.cost_usd for t in traces), 6)
    total_latency_ms = sum(t.latency_ms for t in traces)

    return {
        "job_id": job_id,
        "status": job.status,
        "summary": {
            "step_count": len(traces),
            "total_tokens": total_tokens,
            "total_cost_usd": total_cost,
            "total_latency_ms": total_latency_ms,
        },
        "steps": [
            {
                "id": t.id,
                "node_name": t.node_name,
                "agent_role": t.agent_role,
                "model": t.model,
                "tokens_in": t.tokens_in,
                "tokens_out": t.tokens_out,
                "cost_usd": t.cost_usd,
                "latency_ms": t.latency_ms,
                "created_at": t.created_at.isoformat(),
            }
            for t in traces
        ],
    }


@router.get("/research/{job_id}/stream")
async def stream_research_progress(job_id: str, request: Request):
    """Real-time SSE stream backed by Redis Pub/Sub with DB progress fallback."""
    import asyncio
    from core.config import settings

    async def event_generator():
        last_pct = -1
        last_source_count = -1
        pubsub = None
        redis_client = None
        try:
            import redis.asyncio as aioredis
            redis_client = aioredis.from_url(settings.redis_url, decode_responses=True)
            pubsub = redis_client.pubsub()
            await pubsub.subscribe(f"vanta:events:{job_id}")
        except Exception:
            pubsub = None

        try:
            while True:
                if await request.is_disconnected():
                    break

                # Drain any real-time Pub/Sub events immediately (non-blocking)
                if pubsub is not None:
                    try:
                        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
                        while msg is not None:
                            if msg.get("type") == "message" and msg.get("data"):
                                parsed = json.loads(msg["data"])
                                ev_name = parsed.get("event", "progress")
                                yield f"event: {ev_name}\ndata: {json.dumps(parsed)}\n\n"
                            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.05)
                    except Exception:
                        pass

                async with get_db_session() as db:
                    job = await db.get(ResearchJob, job_id)
                    if not job:
                        yield 'event: error\ndata: {"message": "Job not found"}\n\n'
                        break

                    sources_result = await db.execute(select(Source.id).where(Source.job_id == job_id))
                    source_count = len(sources_result.scalars().all())

                    if job.progress_pct != last_pct or source_count != last_source_count:
                        payload = json.dumps({
                            "status": job.status,
                            "progress_pct": job.progress_pct,
                            "source_count": source_count,
                            "error": job.error,
                        })
                        yield f"event: progress\ndata: {payload}\n\n"
                        last_pct = job.progress_pct
                        last_source_count = source_count

                    if job.status in ("completed", "completed_with_warnings", "failed", "cancelled", "awaiting_approval"):
                        break

                await asyncio.sleep(1.5)
        finally:
            if pubsub is not None:
                try:
                    await pubsub.unsubscribe(f"vanta:events:{job_id}")
                    await pubsub.aclose()
                except Exception:
                    pass
            if redis_client is not None:
                try:
                    await redis_client.aclose()
                except Exception:
                    pass

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/research/{job_id}/approve")
async def approve_research_plan(job_id: str, body: PlanApprovalRequest, request: Request):
    """HITL gate: approve (or edit) a paused research plan and resume execution."""
    async with get_db_session() as db:
        job = await db.get(ResearchJob, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        if job.status != "awaiting_approval":
            raise HTTPException(
                status_code=409,
                detail=f"Job is not awaiting approval (current status: {job.status})",
            )

        if not body.approved:
            job.status = "cancelled"
            job.finished_at = datetime.now(timezone.utc)
            return {"id": job.id, "status": "cancelled"}

        meta = json.loads(job.metadata_json or "{}")
        meta["plan_approved"] = True
        if body.sub_questions:
            meta["approved_sub_questions"] = body.sub_questions
        if body.budget is not None:
            meta["budget"] = body.budget.model_dump()
        if body.notes:
            meta["approval_notes"] = body.notes
        job.metadata_json = json.dumps(meta)
        job.status = "queued"

    redis = await create_pool(get_redis_settings())
    await redis.enqueue_job("run_research_job", job_id, _job_id=f"{job_id}_resumed")
    await redis.aclose()

    return {"id": job_id, "status": "queued", "plan_approved": True}


@router.delete("/research/{job_id}", status_code=204)
async def cancel_research_job(job_id: str, request: Request):
    async with get_db_session() as db:
        job = await db.get(ResearchJob, job_id)

        if not job:
            raise HTTPException(status_code=404, detail="Job not found")

        if job.status in ("completed", "failed", "cancelled"):
            raise HTTPException(
                status_code=409,
                detail=f"Cannot cancel job with status: {job.status}"
            )

        job.status = "cancelled"
        job.finished_at = datetime.now(timezone.utc)

@router.post("/research/{job_id}/chat")
async def chat_with_report(job_id: str, body: ChatRequest, request: Request):
    async with get_db_session() as db:
        job = await db.get(ResearchJob, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
            
        result = await db.execute(select(Report).where(Report.job_id == job_id))
        report = result.scalar_one_or_none()
        
    if not report:
        raise HTTPException(status_code=404, detail="Report not yet generated for this job")

    transient_backend = getattr(request.state, "transient_backend", None)
    final_backend = transient_backend.copy() if transient_backend else {}
    if body.provider:
        final_backend["provider"] = body.provider
    if body.api_key:
        final_backend["api_key"] = body.api_key
    if body.base_url:
        final_backend["base_url"] = body.base_url
    if body.model:
        final_backend["model"] = body.model

    if not final_backend:
        raise HTTPException(status_code=401, detail="No LLM backend configuration found. Pass your API key as Bearer token.")

    config = LLMConfig(
        provider=final_backend.get("provider", "openai"),
        api_key=final_backend.get("api_key"),
        base_url=final_backend.get("base_url"),
        model=final_backend.get("model", "gpt-4o"),
        temperature=0.7
    )
    llm = LLMClient(config)

    system_prompt = (
        "[Research context]\n"
        "The user previously ran a Vanta investigation. "
        "Use the report below as your primary knowledge base when answering follow-up questions. "
        "If the user asks something not covered, say so plainly rather than guessing.\n\n"
        "=== ORIGINAL QUERY ===\n" + job.query + "\n\n"
        "=== REPORT ===\n" + report.content_md
    )

    messages = [LLMMessage(role="system", content=system_prompt)]
    for msg in body.history:
        messages.append(LLMMessage(role=msg.role, content=msg.content))
    messages.append(LLMMessage(role="user", content=body.message))

    llm_response = await llm.complete(messages)

    return {"response": llm_response.content}

@router.get("/knowledge-graph/search")
async def search_knowledge_graph(q: str, limit: int = 10, request: Request = None):
    if not q:
        raise HTTPException(status_code=400, detail="Query parameter 'q' is required")
        
    transient_backend = getattr(request.state, "transient_backend", None) if request else None
    
    config = LLMConfig(
        provider=transient_backend.get("provider", "openai") if transient_backend else "openai",
        api_key=transient_backend.get("api_key") if transient_backend else None,
        base_url=transient_backend.get("base_url") if transient_backend else None,
        model=transient_backend.get("model", "gpt-4o") if transient_backend else "gpt-4o"
    )
    
    if not config.api_key:
        raise HTTPException(status_code=401, detail="No LLM backend configuration found. Pass your API key as Bearer token.")

    llm = LLMClient(config)
    
    from core.research.memory import MemoryStore
    memory = MemoryStore(job_id=None, llm=llm)
    
    claims = await memory.search_global_memory(q, limit=limit)
    return {"claims": claims}

