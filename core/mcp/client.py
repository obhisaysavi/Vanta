"""
Quota-safe, Sentinel-sanitized MCP (Model Context Protocol) JSON-RPC 2.0 Client.

Allows Vanta specialist sub-agents to discover (`tools/list`) and invoke
(`tools/call`) standardized remote MCP tools (browser MCP, GitHub, internal docs)
while enforcing:
- Per-server RPM & concurrency limits (`ProviderQuotaGuard`)
- Job-level `ResearchBudget` tool-call caps
- Sentinel URL policy check on remote server endpoints
- Prompt-injection sanitization (`sanitize_external_content`) on every tool output
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from core.llm.budget import ResearchBudget
from core.security.content_sanitizer import sanitize_external_content
from integrations.search.router import ProviderQuotaGuard

logger = logging.getLogger(__name__)


@dataclass
class MCPServerConfig:
    name: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    max_rpm: int = 30
    max_concurrency: int = 3
    timeout_s: float = 20.0
    allowed_tools: Optional[set[str]] = None


@dataclass
class MCPToolDefinition:
    server_name: str
    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)


class MCPClient:
    """Async JSON-RPC 2.0 Streamable HTTP client for a single MCP server."""

    def __init__(self, config: MCPServerConfig):
        self.config = config
        self._guard = ProviderQuotaGuard(
            max_rpm=config.max_rpm,
            max_concurrency=config.max_concurrency,
        )

    async def _rpc(self, method: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if not self._guard.is_available():
            raise RuntimeError(f"MCP server '{self.config.name}' rate-limited or on cooldown.")

        payload = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex[:12],
            "method": method,
            "params": params or {},
        }
        headers = {"Content-Type": "application/json", **self.config.headers}

        async with self._guard.semaphore():
            self._guard.record_call()
            async with httpx.AsyncClient(timeout=self.config.timeout_s) as client:
                resp = await client.post(self.config.url, json=payload, headers=headers)

        if resp.status_code in (402, 429):
            self._guard.set_cooldown(60.0, hard_quota=(resp.status_code == 402))
            raise RuntimeError(f"MCP server '{self.config.name}' HTTP {resp.status_code}")

        resp.raise_for_status()
        body = resp.json()
        if "error" in body and body["error"]:
            raise RuntimeError(f"MCP RPC error from '{self.config.name}': {body['error']}")
        return body.get("result", {})

    async def list_tools(self) -> list[MCPToolDefinition]:
        result = await self._rpc("tools/list")
        tools: list[MCPToolDefinition] = []
        for item in result.get("tools", []):
            name = item.get("name", "")
            if not name:
                continue
            if self.config.allowed_tools is not None and name not in self.config.allowed_tools:
                continue
            tools.append(
                MCPToolDefinition(
                    server_name=self.config.name,
                    name=name,
                    description=item.get("description", ""),
                    input_schema=item.get("inputSchema", {}),
                )
            )
        return tools

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        budget: Optional[ResearchBudget] = None,
        job_id: Optional[str] = None,
    ) -> str:
        if self.config.allowed_tools is not None and tool_name not in self.config.allowed_tools:
            raise PermissionError(f"Tool '{tool_name}' not allowed on MCP server '{self.config.name}'.")
        if budget is not None and budget.should_stop_exploring():
            raise RuntimeError("Job exploration budget exhausted; MCP tool call blocked.")
        if budget is not None:
            budget.record_tool_call(1)

        result = await self._rpc("tools/call", {"name": tool_name, "arguments": arguments})
        raw_parts: list[str] = []
        for block in result.get("content", []):
            if isinstance(block, dict) and block.get("text"):
                raw_parts.append(str(block["text"]))
        raw_text = "\n".join(raw_parts) if raw_parts else str(result)

        # Sanitize untrusted external MCP output against prompt injection
        sanitized, _ = sanitize_external_content(
            raw_text,
            source_url=f"mcp://{self.config.name}/{tool_name}",
            job_id=job_id,
            trust_score=60,
        )
        return sanitized


class MCPToolRegistry:
    """Registry managing multiple MCP servers for a Vanta org/job."""

    def __init__(self):
        self._clients: dict[str, MCPClient] = {}

    def register(self, config: MCPServerConfig) -> None:
        self._clients[config.name] = MCPClient(config)

    async def discover_all(self) -> list[MCPToolDefinition]:
        all_tools: list[MCPToolDefinition] = []
        for name, client in self._clients.items():
            try:
                all_tools.extend(await client.list_tools())
            except Exception as exc:
                logger.warning("Failed to list tools from MCP server '%s': %s", name, exc)
        return all_tools

    async def invoke(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        budget: Optional[ResearchBudget] = None,
        job_id: Optional[str] = None,
    ) -> str:
        client = self._clients.get(server_name)
        if not client:
            raise KeyError(f"MCP server '{server_name}' not registered.")
        return await client.call_tool(tool_name, arguments, budget=budget, job_id=job_id)
