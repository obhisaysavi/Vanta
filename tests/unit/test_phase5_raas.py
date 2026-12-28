import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from core.raas.control_plane import (
    CreditGuard,
    IdempotencyStore,
    OrgRateLimiter,
    generate_raas_api_key,
    verify_api_key_hash,
)
from sdk.python.vanta_sdk import VantaClient


def test_raas_api_key_generation_and_verification():
    raw, prefix, key_hash = generate_raas_api_key()
    assert raw.startswith("vnt_live_")
    assert raw.startswith(prefix)
    assert len(key_hash) == 64
    assert verify_api_key_hash(raw, key_hash)
    assert not verify_api_key_hash(raw + "x", key_hash)


def test_org_rate_limiter_enforces_rpm_and_concurrency():
    limiter = OrgRateLimiter()

    # RPM=2
    assert limiter.check_request_rpm("key_1", max_rpm=2, now=1000.0).allowed
    assert limiter.check_request_rpm("key_1", max_rpm=2, now=1005.0).allowed
    d3 = limiter.check_request_rpm("key_1", max_rpm=2, now=1010.0)
    assert not d3.allowed
    assert d3.reason == "org_rpm_exceeded"
    assert d3.retry_after_s >= 49.0

    # Window slides past 60s -> allowed again
    assert limiter.check_request_rpm("key_1", max_rpm=2, now=1061.0).allowed

    # Concurrency limit = 1
    assert limiter.try_acquire_job_slot("org_1", concurrency_limit=1).allowed
    d_conc = limiter.try_acquire_job_slot("org_1", concurrency_limit=1)
    assert not d_conc.allowed
    assert d_conc.reason == "org_concurrency_exceeded"
    limiter.release_job_slot("org_1")
    assert limiter.try_acquire_job_slot("org_1", concurrency_limit=1).allowed


def test_idempotency_store_prevents_duplicate_jobs():
    store = IdempotencyStore(ttl_s=3600.0)
    assert store.get("org_1", "req-abc") is None
    store.set("org_1", "req-abc", "job_12345")
    assert store.get("org_1", "req-abc") == "job_12345"
    # Tenant-isolated: another org cannot see org_1's key
    assert store.get("org_2", "req-abc") is None


def test_credit_guard_preflight_and_settlement():
    ok, _ = CreditGuard.can_start_job(balance_usd=5.0, estimated_max_cost_usd=1.50)
    assert ok
    ok2, reason = CreditGuard.can_start_job(balance_usd=0.50, estimated_max_cost_usd=1.50)
    assert not ok2
    assert "Insufficient credits" in reason

    delta, new_bal = CreditGuard.settle(balance_usd=5.0, actual_cost_usd=0.37)
    assert delta == -0.37
    assert new_bal == 4.63


@pytest.mark.asyncio
async def test_vanta_python_sdk_retries_429_and_sends_idempotency_key():
    sdk = VantaClient(base_url="http://localhost:8000", api_key="vnt_live_test", max_429_retries=2)

    resp_429 = MagicMock()
    resp_429.status_code = 429
    resp_429.headers = {"Retry-After": "1"}

    resp_202 = MagicMock()
    resp_202.status_code = 202
    resp_202.content = b'{"id": "job_sdk_1", "status": "queued"}'
    resp_202.json.return_value = {"id": "job_sdk_1", "status": "queued"}
    resp_202.raise_for_status = MagicMock()

    seen_headers = []

    async def fake_request(self, method, url, json=None, headers=None):
        seen_headers.append(headers or {})
        return resp_429 if len(seen_headers) == 1 else resp_202

    with patch("httpx.AsyncClient.request", new=fake_request), \
         patch("asyncio.sleep", new=AsyncMock()):
        res = await sdk.submit_research("Compare Rust vs Go for proxies", mode="brief")

    assert res["id"] == "job_sdk_1"
    assert len(seen_headers) == 2
    assert seen_headers[0]["Idempotency-Key"] == seen_headers[1]["Idempotency-Key"]
    assert seen_headers[0]["Authorization"] == "Bearer vnt_live_test"
