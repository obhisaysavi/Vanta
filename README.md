<div align="center">

# Vanta

**Self-Hosted Research-as-a-Service (RaaS) & Deep Research Agent**

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.111-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![License](https://img.shields.io/badge/License-MIT-6366f1?style=flat-square)](LICENSE)

[Hosted Web App](https://vanta-hazel.vercel.app/console) • [Architecture](docs/architecture.md) • [API Reference](docs/api.md) • [Deployment](docs/deployment.md)

</div>

---

## What It Does

Vanta turns a single question into a cited, audited research report using a **Supervisor + parallel specialist sub-agents** pipeline:

`Clarifier → Planner (optional HITL approval) → Parallel Sub-Agents → Gap Analyzer → Synthesizer → Citation Auditor`

- **Multi-Agent Research**: Spawns isolated specialist sub-agents (General, Evidence/Numbers, Skeptic, Mechanism, Domain) that return condensed notes with `sha256`-hashed source excerpts.
- **Rate-Limit & Quota Safe**: Hard USD/token/tool-call budgets (with 20% finalization reserve), tiered lead/worker model routing, AIMD concurrency throttling on 429s, and query/URL deduplication.
- **Bring Any Key (BYOK) or Multi-Tenant RaaS**: Works with OpenAI, Anthropic, Gemini, OpenRouter, Groq, DeepSeek, or local Ollama — plus scoped `vnt_live_...` org API keys, credits, idempotency, and batch jobs.
- **Pluggable Search & Tools**: Tavily, Exa, SearXNG, arXiv, Wikipedia fallback, Firecrawl/Crawl4AI/PDF reading, and MCP tools.
- **Exports & Evals**: Markdown, JSON, and styled PDF exports, real-time SSE streaming, Python SDK, and a 20-question LLM-as-judge eval suite.

---

## Quickstart

### 1. Local Install
```bash
# macOS / Linux
curl -sSL https://raw.githubusercontent.com/obhisaysavi/Vanta/main/install.sh | bash
```
```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/obhisaysavi/Vanta/main/install.ps1 | iex
```

### 2. Run Locally (Dev)
```bash
alembic upgrade head
uvicorn api.app:app --port 8000 --reload
# Frontend
cd frontend && npm install && npm run dev
```

### 3. Python SDK
```python
import asyncio
from sdk.python.vanta_sdk import VantaClient

async def main():
    client = VantaClient("http://localhost:8000", api_key="sk-...")
    job = await client.submit_research(
        "Compare Snowflake, Databricks, and ClickHouse Cloud TCO at 50TB",
        mode="research",
        auto_approve=False,
        budget={"max_cost_usd": 1.50, "max_rounds": 3},
    )
    await client.wait_for_report(job["id"])          # pauses at awaiting_approval
    await client.approve_plan(job["id"], approved=True)
    result = await client.wait_for_report(job["id"])
    print(result["report"]["body_md"])

asyncio.run(main())
```

---

## Tests & Evals

```bash
pytest tests/unit/ -q
python -m evals.runner --limit 3 --max-total-cost-usd 2.0
```

## License

MIT — see [LICENSE](LICENSE).
