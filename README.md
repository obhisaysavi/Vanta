<div align="center">

# Vanta

**Multi-Tenant Research-as-a-Service (RaaS) & Autonomous Deep Research Agent**

*Supervisor + parallel isolated specialist sub-agents, AIMD rate-limit & quota governance, HITL plan approval, closed-loop citation auditing, and MCP tool integration.*

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.111-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![License](https://img.shields.io/badge/License-MIT-6366f1?style=flat-square)](LICENSE)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16+pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white)](https://github.com/pgvector/pgvector)
[![Redis](https://img.shields.io/badge/Redis-7-DC382D?style=flat-square&logo=redis&logoColor=white)](https://redis.io/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white)](https://docs.docker.com/compose/)

---

### [Try the Hosted Web App](https://vanta-hazel.vercel.app/console) &nbsp;•&nbsp; [Full Documentation](docs/)

</div>

---

## What's New in Vanta v2 (RaaS + Deep Research Agent)

- **Supervisor + Parallel Isolated Specialist Sub-Agents**: Dispatches 5 orthogonal specialist roles (`GeneralResearcher`, `EvidenceHunter`, `Skeptic`, `MechanismExplainer`, `DomainSpecialist`) in isolated context windows. Raw pages never pollute the lead context — sub-agents return condensed Pydantic `ResearchNote`s with `sha256`-hashed `EvidenceSnippet`s.
- **Bounded Gap-Detection Loop**: `GapAnalyzerAgent` scores `ResearchPlan` track coverage after each round and emits targeted follow-up assignments under hard round, token, tool-call, and USD cost caps.
- **Quota & API Rate-Limit Governance**:
  - **Tiered Model Routing**: Frontier lead model for planning/synthesis/auditing, fast high-RPM worker model (`gpt-4o-mini`, `claude-3-5-haiku`, `gemini-2.0-flash`, etc.) for sub-agents and extraction.
  - **AIMD Adaptive Concurrency Throttling**: Automatically halves parallel sub-agent fan-out on 429 pressure and gradually recovers after consecutive clean calls.
  - **Hard Budget & Finalization Reserve**: Reserves 20% of token/USD budget for synthesis & citation auditing; force-opens circuit immediately on `QuotaExhaustedError` without burning retries.
  - **Cross-Agent Deduplication & TTL Caching**: Deduplicates queries/URLs across parallel sub-agents and caches search/page reads to eliminate duplicate API credit burn.
- **Human-in-the-Loop (HITL) Plan Approval**: Set `auto_approve: false` on `POST /v1/research` to pause at `awaiting_approval`, inspect or edit sub-questions & budget, then resume via `POST /v1/research/{job_id}/approve`.
- **Pluggable Search Router & MCP Tool Bus**: Unified `SearchRouter` (Tavily, Exa, SearXNG, arXiv) with 402/429 cooldown failover, cached `PageReader` (Firecrawl, Crawl4AI, PDF, Playwright), and a Sentinel-sanitized JSON-RPC 2.0 `MCPToolRegistry`.
- **Closed-Loop Citation Auditor & Styled PDF Export**: Deterministic broken-`[N]` checks + `sha256` provenance hashes + semantic groundedness scoring with a bounded 1-pass surgical revision and print-ready PDF appendix.
- **Full Multi-Tenant RaaS Control Plane**:
  - Dual-mode auth: Scoped `vnt_live_...` RaaS keys (`POST /v1/orgs`, `POST /v1/orgs/{id}/keys`, `GET /v1/orgs/{id}/usage`) with per-org RPM/concurrency limits and `CreditLedger`, plus single-user BYOK (`sk-...`, `sk-ant-...`, `sk-or-...`, Ollama).
  - `Idempotency-Key` deduplication, `POST /v1/research/batch` (shared USD ceiling), real-time Redis Pub/Sub SSE (`GET /v1/research/{id}/stream`), execution traces (`GET /v1/research/{id}/trace`), and official Python SDK (`sdk/python/vanta_sdk.py`).
- **Automated 20-Question Deep Research Eval Suite**: Gold benchmark across 5 domains (`evals/dataset.jsonl`) with deterministic citation/cost metrics + LLM-as-judge (`python -m evals.runner --limit 5 --max-total-cost-usd 3.0`).

---

## Architecture Overview

```mermaid
flowchart TD
    Q["User Query + BudgetPolicy"] --> C["1. Clarifier -> ResearchBrief"]
    C --> P["2. Planner -> Tracks & Hypotheses"]
    P --> H{"HITL Gate\n(auto_approve?)"}
    H -- "false" --> Pause["awaiting_approval\nPOST /v1/research/{id}/approve"]
    Pause --> Sup
    H -- "true" --> Sup["3. SupervisorAgent\n(AIMD Concurrency + Hard Budgets)"]
    Sup --> SA1["General Researcher"]
    Sup --> SA2["Evidence / Numbers Hunter"]
    Sup --> SA3["Skeptic / Counter-Evidence"]
    Sup --> SA4["Mechanism / Domain Specialist"]
    SA1 --> Notes["Condensed ResearchNotes\n+ sha256 EvidenceSnippets"]
    SA2 --> Notes
    SA3 --> Notes
    SA4 --> Notes
    Notes --> Gap["4. GapAnalyzerAgent"]
    Gap -- "Gaps & Budget Remain" --> Sup
    Gap -- "Complete / Reserve Hit" --> Synth["5. Synthesizer -> Draft Report"]
    Synth --> Audit["6. CitationAuditor / Critic\n(Entailment + 1-Pass Revision)"]
    Audit --> Out["Final Report (MD / JSON / PDF) + Webhook + SSE"]
```

---

## Quickstart

### Local Installation (1-Command)
```bash
# macOS / Linux
curl -sSL https://raw.githubusercontent.com/obhisaysavi/Vanta/main/install.sh | bash
```
```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/obhisaysavi/Vanta/main/install.ps1 | iex
```

### Python RaaS SDK
```python
import asyncio
from sdk.python.vanta_sdk import VantaClient

async def main():
    client = VantaClient(base_url="http://localhost:8000", api_key="vnt_live_...")
    job = await client.submit_research(
        query="Compare Snowflake, Databricks, and ClickHouse Cloud TCO at 50TB scale",
        mode="research",
        auto_approve=False,
        budget={"max_cost_usd": 1.25, "max_rounds": 3, "max_parallel_subagents": 3},
    )
    plan_job = await client.wait_for_report(job["id"])  # pauses at awaiting_approval
    await client.approve_plan(job["id"], approved=True)
    final = await client.wait_for_report(job["id"])
    print(final["report"]["body_md"])

asyncio.run(main())
```

### Run Migrations, Tests & Evals
```bash
alembic upgrade head
pytest tests/unit/ -q
python -m evals.runner --limit 3 --max-total-cost-usd 2.0
```

---

## Documentation

| Document | Description |
|---|---|
| **[Architecture & Pipeline](docs/architecture.md)** | Multi-agent research pipeline, engine loop, and process topology |
| **[API Reference](docs/api.md)** | REST, HITL, Batch, Trace, and SSE endpoints |
| **[Database & Models](docs/database.md)** | PostgreSQL + `pgvector` + multi-tenant RaaS schema |
| **[Security Architecture](docs/security.md)** | Zero-trust credential broker, Sentinel, encryption, and audit logging |
| **[Cloud Deployment Guide](docs/deployment.md)** | Render, Railway, Fly.io, and self-hosted Caddy VPS |

---

## License

Distributed under the MIT License. See [LICENSE](LICENSE) for more information.
