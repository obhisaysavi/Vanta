"""
Multi-Tenant RaaS Control Plane for Vanta.

Provides:
1. Cryptographic RaaS API key generation & constant-time hash verification (`vnt_live_...`).
2. Per-Org / Per-Key sliding-window RPM & active-job concurrency limiter (`OrgRateLimiter`)
   so noisy tenants receive HTTP 429 + Retry-After before exhausting shared LLM/search quotas.
3. TTL `IdempotencyStore` preventing duplicate research jobs & double billing on client retries.
4. `CreditGuard` for pre-flight managed balance checks & post-job cost settlement.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Optional


def generate_raas_api_key(prefix: str = "vnt_live_") -> tuple[str, str, str]:
    """Generate (raw_key, key_prefix, sha256_hex). Raw key is shown once and never stored."""
    raw = f"{prefix}{secrets.token_urlsafe(32)}"
    return raw, raw[:16], hash_api_key(raw)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256((raw_key or "").encode("utf-8")).hexdigest()


def verify_api_key_hash(raw_key: str, expected_hash: str) -> bool:
    return hmac.compare_digest(hash_api_key(raw_key), expected_hash or "")


@dataclass
class RateLimitDecision:
    allowed: bool
    retry_after_s: float = 0.0
    reason: str = "ok"


class OrgRateLimiter:
    """Sliding-window RPM + concurrency limiter per organization / API key."""

    def __init__(self):
        self._req_windows: dict[str, deque] = defaultdict(deque)
        self._active_jobs: dict[str, int] = defaultdict(int)

    def check_request_rpm(self, key_id: str, max_rpm: int, now: Optional[float] = None) -> RateLimitDecision:
        if max_rpm <= 0:
            return RateLimitDecision(allowed=True)
        t = now if now is not None else time.time()
        win = self._req_windows[key_id]
        cutoff = t - 60.0
        while win and win[0] <= cutoff:
            win.popleft()
        if len(win) >= max_rpm:
            retry_after = max(1.0, round(60.0 - (t - win[0]), 1))
            return RateLimitDecision(allowed=False, retry_after_s=retry_after, reason="org_rpm_exceeded")
        win.append(t)
        return RateLimitDecision(allowed=True)

    def try_acquire_job_slot(self, org_id: str, concurrency_limit: int) -> RateLimitDecision:
        if concurrency_limit <= 0:
            return RateLimitDecision(allowed=True)
        cur = self._active_jobs[org_id]
        if cur >= concurrency_limit:
            return RateLimitDecision(allowed=False, retry_after_s=10.0, reason="org_concurrency_exceeded")
        self._active_jobs[org_id] = cur + 1
        return RateLimitDecision(allowed=True)

    def release_job_slot(self, org_id: str) -> None:
        cur = self._active_jobs.get(org_id, 0)
        self._active_jobs[org_id] = max(0, cur - 1)


class IdempotencyStore:
    """TTL map of (tenant_scope, idempotency_key) -> job_id to prevent duplicate job creation."""

    def __init__(self, ttl_s: float = 86400.0):
        self._ttl_s = ttl_s
        self._entries: dict[tuple[str, str], tuple[float, str]] = {}

    def get(self, scope: str, idempotency_key: str) -> Optional[str]:
        if not idempotency_key:
            return None
        key = (scope or "default", idempotency_key.strip())
        entry = self._entries.get(key)
        if not entry:
            return None
        ts, job_id = entry
        if (time.time() - ts) > self._ttl_s:
            self._entries.pop(key, None)
            return None
        return job_id

    def set(self, scope: str, idempotency_key: str, job_id: str) -> None:
        if not idempotency_key:
            return
        self._entries[(scope or "default", idempotency_key.strip())] = (time.time(), job_id)


class CreditGuard:
    """Pre-flight balance check and post-job settlement helper for managed RaaS accounts."""

    @staticmethod
    def can_start_job(balance_usd: float, estimated_max_cost_usd: float) -> tuple[bool, str]:
        if estimated_max_cost_usd <= 0.0:
            return True, "ok"
        if balance_usd < estimated_max_cost_usd:
            return (
                False,
                f"Insufficient credits: balance ${balance_usd:.2f} < required reserve ${estimated_max_cost_usd:.2f}",
            )
        return True, "ok"

    @staticmethod
    def settle(balance_usd: float, actual_cost_usd: float) -> tuple[float, float]:
        """Return (delta_usd, new_balance_usd) after deducting actual job cost."""
        charge = round(max(0.0, actual_cost_usd), 6)
        new_balance = round(max(0.0, balance_usd - charge), 6)
        return -charge, new_balance


_org_limiter = OrgRateLimiter()
_idempotency_store = IdempotencyStore()


def get_org_rate_limiter() -> OrgRateLimiter:
    return _org_limiter


def get_idempotency_store() -> IdempotencyStore:
    return _idempotency_store
