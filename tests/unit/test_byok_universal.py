import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from core.llm.providers.openai import call_openai, embed_openai
from core.llm.types import LLMConfig, Message
from core.research.optimizer import extract_json_payload, strip_thinking


@pytest.mark.asyncio
async def test_call_openai_falls_back_to_reasoning_field_when_content_empty():
    cfg = LLMConfig(
        provider="openrouter",
        api_key="sk-or-test",
        base_url="https://openrouter.ai/api/v1",
        model="nvidia/nemotron-3.5-lightning:free",
    )
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.is_success = True
    mock_resp.headers = {}
    mock_resp.json.return_value = {
        "model": "nvidia/nemotron-3.5-lightning:free",
        "choices": [{"message": {"content": "", "reasoning": '{"ok": true}'}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 15},
    }
    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_resp)

    with patch("core.llm.providers.openai.get_http_client", return_value=mock_client):
        res = await call_openai([Message(role="user", content="test")], cfg)

    assert res.content == '{"ok": true}'


@pytest.mark.asyncio
async def test_embed_openai_uses_byok_base_url():
    cfg = LLMConfig(
        provider="ollama",
        api_key=None,
        base_url="http://localhost:11434/v1",
        model="nomic-embed-text",
    )
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"data": [{"embedding": [0.1, 0.2, 0.3]}]}
    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=mock_resp)

    with patch("core.llm.providers.openai.get_http_client", return_value=mock_client):
        emb = await embed_openai("hello", cfg)

    assert emb == [0.1, 0.2, 0.3]
    called_url = mock_client.post.call_args.args[0]
    assert called_url == "http://localhost:11434/v1/embeddings"


def test_strip_thinking_handles_closed_and_unclosed_blocks():
    assert strip_thinking("<think>reasoning</think>Final answer") == "Final answer"
    assert strip_thinking("Final answer <think>cut off mid-thought") == "Final answer"
    # If ONLY unclosed think exists, preserve inner text instead of returning ""
    assert strip_thinking("<think>Only reasoning text") == "Only reasoning text"


def test_extract_json_payload_handles_prose_fences_and_thinking():
    raw = '<think>let me plan</think>Sure! Here is the JSON:\n```json\n{"sub_questions": ["Q1", "Q2"]}\n```\nHope this helps!'
    assert extract_json_payload(raw) == {"sub_questions": ["Q1", "Q2"]}

    raw_arr = 'Queries to run: ["postgres mvcc", "vacuum freeze"]'
    assert extract_json_payload(raw_arr) == ["postgres mvcc", "vacuum freeze"]
