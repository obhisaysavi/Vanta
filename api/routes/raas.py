"""Multi-tenant RaaS management routes: Organizations, API Keys, Usage & Credits."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from core.raas.control_plane import generate_raas_api_key
from db.models.tenant import ApiKey, CreditLedger, Organization
from db.session import get_db_session

router = APIRouter(prefix="/v1/orgs", tags=["raas"])


class CreateOrgRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    plan_tier: str = Field(default="free")
    initial_credits_usd: float = Field(default=10.0, ge=0.0)
    rate_limit_rpm: int = Field(default=30, ge=1, le=600)
    concurrency_limit: int = Field(default=2, ge=1, le=20)


class CreateApiKeyRequest(BaseModel):
    scopes: list[str] = Field(default_factory=lambda: ["research:read", "research:write"])
    rate_limit_rpm: Optional[int] = Field(default=None, ge=1, le=600)


@router.post("", status_code=201)
async def create_organization(body: CreateOrgRequest):
    org_id = f"org_{uuid.uuid4().hex[:12]}"
    raw_key, key_prefix, key_hash = generate_raas_api_key()
    key_id = f"key_{uuid.uuid4().hex[:12]}"
    now = datetime.now(timezone.utc)

    async with get_db_session() as db:
        org = Organization(
            id=org_id,
            name=body.name,
            plan_tier=body.plan_tier,
            credit_balance_usd=body.initial_credits_usd,
            concurrency_limit=body.concurrency_limit,
            rate_limit_rpm=body.rate_limit_rpm,
            created_at=now,
        )
        db.add(org)
        db.add(
            ApiKey(
                id=key_id,
                org_id=org_id,
                key_prefix=key_prefix,
                key_hash=key_hash,
                scopes_json=json.dumps(["research:read", "research:write", "admin"]),
                rate_limit_rpm=body.rate_limit_rpm,
                created_at=now,
            )
        )
        if body.initial_credits_usd > 0:
            db.add(
                CreditLedger(
                    id=f"ldg_{uuid.uuid4().hex[:12]}",
                    org_id=org_id,
                    delta_usd=body.initial_credits_usd,
                    balance_after_usd=body.initial_credits_usd,
                    reason="initial_grant",
                    created_at=now,
                )
            )

    return {
        "org_id": org_id,
        "name": body.name,
        "plan_tier": body.plan_tier,
        "credit_balance_usd": body.initial_credits_usd,
        "api_key": raw_key,  # Shown once!
        "api_key_prefix": key_prefix,
    }


@router.post("/{org_id}/keys", status_code=201)
async def create_org_api_key(org_id: str, body: CreateApiKeyRequest):
    raw_key, key_prefix, key_hash = generate_raas_api_key()
    key_id = f"key_{uuid.uuid4().hex[:12]}"

    async with get_db_session() as db:
        org = await db.get(Organization, org_id)
        if not org:
            raise HTTPException(status_code=404, detail="Organization not found")
        db.add(
            ApiKey(
                id=key_id,
                org_id=org_id,
                key_prefix=key_prefix,
                key_hash=key_hash,
                scopes_json=json.dumps(body.scopes),
                rate_limit_rpm=body.rate_limit_rpm or org.rate_limit_rpm,
                created_at=datetime.now(timezone.utc),
            )
        )

    return {
        "key_id": key_id,
        "org_id": org_id,
        "api_key": raw_key,
        "api_key_prefix": key_prefix,
        "scopes": body.scopes,
    }


@router.get("/{org_id}/usage")
async def get_org_usage(org_id: str):
    async with get_db_session() as db:
        org = await db.get(Organization, org_id)
        if not org:
            raise HTTPException(status_code=404, detail="Organization not found")
        res = await db.execute(
            select(CreditLedger).where(CreditLedger.org_id == org_id).order_by(CreditLedger.created_at.desc()).limit(50)
        )
        entries = res.scalars().all()

    return {
        "org_id": org.id,
        "plan_tier": org.plan_tier,
        "credit_balance_usd": org.credit_balance_usd,
        "rate_limit_rpm": org.rate_limit_rpm,
        "concurrency_limit": org.concurrency_limit,
        "recent_ledger": [
            {
                "id": e.id,
                "job_id": e.job_id,
                "delta_usd": e.delta_usd,
                "balance_after_usd": e.balance_after_usd,
                "reason": e.reason,
                "created_at": e.created_at.isoformat(),
            }
            for e in entries
        ],
    }
