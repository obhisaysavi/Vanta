<div align="center">

# Vanta

**Autonomous Multi-Agent Deep Research Agent**

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.111-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![License](https://img.shields.io/badge/License-MIT-6366f1?style=flat-square)](LICENSE)

[Web Console](https://vanta-hazel.vercel.app/console) • [Architecture](docs/architecture.md) • [Deployment](docs/deployment.md)

</div>

---

## How It Works

Vanta decomposes a complex question into a structured research plan, dispatches parallel specialist sub-agents in isolated context windows, detects gaps iteratively, and audits every citation before returning a report:

`Clarifier → Planner (optional HITL approval) → Supervisor ⇉ Parallel Sub-Agents → Gap Analyzer → Synthesizer → Citation Auditor`

- **5 Specialist Sub-Agents**: General Researcher, Evidence & Numbers Hunter, Skeptic / Counter-Evidence, Mechanism Explainer, and Domain Specialist — returning condensed notes with `sha256`-hashed excerpts.
- **Rate-Limit & Quota Safe**: Hard USD/token/tool-call caps (20% finalization reserve), tiered lead/worker model routing, AIMD concurrency throttling on 429s, and query/URL deduplication.
- **Bring Any Key (BYOK)**: OpenAI, Anthropic, Gemini, OpenRouter (including `:free` models), Groq, DeepSeek, or local Ollama.
- **Pluggable Search & MCP Tools**: Tavily, Exa, SearXNG, arXiv, Wikipedia fallback, Firecrawl/Crawl4AI/PDF reading, and sanitized MCP tools.
- **Exports & Evals**: Markdown, JSON, styled PDF with provenance hashes, and a 20-question LLM-as-judge eval suite.

---

## Quickstart

```bash
# Backend
alembic upgrade head
uvicorn api.app:app --port 8000 --reload

# Frontend Agentic Console
cd frontend && npm install && npm run dev
```

## Tests & Evals

```bash
pytest tests/unit/ -q
python -m evals.runner --limit 3 --max-total-cost-usd 2.0
```

## License

MIT — see [LICENSE](LICENSE).
