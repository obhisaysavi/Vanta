"""
Official lightweight Python SDK for Vanta RaaS (Research-as-a-Service).

Zero external dependencies beyond `httpx`. Automatically attaches
`Idempotency-Key` headers and honors `429 Retry-After` backoff so callers
never double-bill or hammer API quotas.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, AsyncIterator, Optional

import httpx


class VantaClient:
    """Async client for the Vanta Deep Research RaaS API."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = 30.0,
        max_429_retries: int = 3,
        extra_headers: Optional[dict[str, str]] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.max_429_retries = max_429_retries
        self.extra_headers = extra_headers or {}

    def _headers(self, idempotency_key: Optional[str] = None) -> dict[str, str]:
        h = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            **self.extra_headers,
        }
        if idempotency_key:
            h["Idempotency-Key"] = idempotency_key
        return h

    async def _request(
        self,
        method: str,
        path: str,
        json_body: Optional[dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = self._headers(idempotency_key=idempotency_key)
        for attempt in range(self.max_429_retries + 1):
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.request(method, url, json=json_body, headers=headers)
            if resp.status_code == 429 and attempt < self.max_429_retries:
                retry_after = float(resp.headers.get("Retry-After", 2 * (attempt + 1)))
                await asyncio.sleep(min(30.0, max(0.5, retry_after)))
                continue
            resp.raise_for_status()
            return resp.json() if resp.content else {}
        raise RuntimeError("Vanta SDK: exhausted 429 retries")

    async def submit_research(
        self,
        query: str,
        mode: str = "research",
        max_rounds: int = 3,
        auto_approve: bool = True,
        budget: Optional[dict[str, Any]] = None,
        worker_model: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "query": query,
            "mode": mode,
            "max_rounds": max_rounds,
            "auto_approve": auto_approve,
        }
        if budget is not None:
            payload["budget"] = budget
        if worker_model:
            payload["worker_model"] = worker_model
        return await self._request(
            "POST",
            "/v1/research",
            json_body=payload,
            idempotency_key=idempotency_key or f"idem_{uuid.uuid4().hex[:16]}",
        )

    async def approve_plan(
        self,
        job_id: str,
        approved: bool = True,
        sub_questions: Optional[list[str]] = None,
        budget: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"approved": approved}
        if sub_questions is not None:
            payload["sub_questions"] = sub_questions
        if budget is not None:
            payload["budget"] = budget
        return await self._request("POST", f"/v1/research/{job_id}/approve", json_body=payload)

    async def submit_batch(
        self,
        queries: list[str],
        mode: str = "research",
        total_max_cost_usd: float = 5.0,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/v1/research/batch",
            json_body={
                "queries": queries,
                "mode": mode,
                "total_max_cost_usd": total_max_cost_usd,
            },
        )

    async def get_job(self, job_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/research/{job_id}")

    async def wait_for_report(
        self,
        job_id: str,
        poll_interval_s: float = 3.0,
        timeout_s: float = 600.0,
    ) -> dict[str, Any]:
        elapsed = 0.0
        while elapsed < timeout_s:
            job = await self.get_job(job_id)
            if job.get("status") in ("completed", "completed_with_warnings", "failed", "cancelled", "awaiting_approval"):
                return job
            await asyncio.sleep(poll_interval_s)
            elapsed += poll_interval_s
        raise TimeoutError(f"Timed out waiting for Vanta job {job_id}")

    async def stream_events(self, job_id: str) -> AsyncIterator[dict[str, Any]]:
        url = f"{self.base_url}/v1/research/{job_id}/stream"
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream("GET", url, headers=self._headers()) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if line.startswith("data:"):
                        raw = line.removeprefix("data:").strip()
                        try:
                            yield json.loads(raw)
                        except json.JSONDecodeError:
                            continue
