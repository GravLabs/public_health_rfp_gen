"""Request-shape tests for _azure_openai_chat (the 2026-12 gpt-6 migration).

Tested facts these pin (design-lead, against the real deployments):
  - the gpt-6 deployments reject the legacy `max_tokens` body key with a 400;
    the request must use `max_completion_tokens`;
  - without `reasoning_effort: "none"` the models spend part of the output
    limit on hidden reasoning;
  - api-version 2024-06-01 works and stays;
  - the default chat deployment is now gpt-6-sol.
"""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "api"))
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "bot"))

import main  # noqa: E402


def _fake_chat_env():
    """httpx.AsyncClient + azure.identity.aio credential mocks; returns the
    client mock whose .post.call_args carries (url, json=body)."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"choices": [{"message": {"content": "ok"}}]}

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.post = AsyncMock(return_value=mock_resp)

    mock_cred = AsyncMock()
    mock_cred.__aenter__ = AsyncMock(return_value=mock_cred)
    mock_cred.__aexit__ = AsyncMock(return_value=False)
    mock_cred.get_token = AsyncMock(return_value=MagicMock(token="tok"))

    return mock_client, MagicMock(return_value=mock_cred)


@pytest.mark.asyncio
async def test_chat_request_uses_max_completion_tokens_and_reasoning_none(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://fake.openai.azure.com/")
    monkeypatch.delenv("AZURE_OPENAI_GPT_DEPLOYMENT", raising=False)
    mock_client, cred_cls = _fake_chat_env()

    with patch("main.httpx.AsyncClient", return_value=mock_client), \
         patch("azure.identity.aio.DefaultAzureCredential", cred_cls):
        result = await main._azure_openai_chat([{"role": "user", "content": "hi"}])

    assert result == "ok"
    url = mock_client.post.call_args.args[0]
    body = mock_client.post.call_args.kwargs["json"]

    # Default deployment is gpt-6-sol; endpoint trailing slash stripped;
    # api-version unchanged (2024-06-01 works on the new models).
    assert url == ("https://fake.openai.azure.com"
                   "/openai/deployments/gpt-6-sol/chat/completions?api-version=2024-06-01")
    assert body["max_completion_tokens"] == 2000
    assert "max_tokens" not in body
    assert body["reasoning_effort"] == "none"
    assert body["temperature"] == 0.1
    assert "response_format" not in body


@pytest.mark.asyncio
async def test_chat_request_custom_limit_and_json_mode(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://fake.openai.azure.com")
    monkeypatch.setenv("AZURE_OPENAI_GPT_DEPLOYMENT", "gpt-6-sol")
    mock_client, cred_cls = _fake_chat_env()

    with patch("main.httpx.AsyncClient", return_value=mock_client), \
         patch("azure.identity.aio.DefaultAzureCredential", cred_cls):
        await main._azure_openai_chat(
            [{"role": "user", "content": "hi"}], max_tokens=300, json_mode=True)

    body = mock_client.post.call_args.kwargs["json"]
    assert body["max_completion_tokens"] == 300
    assert "max_tokens" not in body
    assert body["reasoning_effort"] == "none"
    assert body["response_format"] == {"type": "json_object"}

@pytest.mark.asyncio
async def test_review_sends_the_whole_proposal():
    """Only the first 8,000 characters used to reach the model, with no warning."""
    text = "Methods. " * 2000 + "LAST LINE OF THE PROPOSAL"
    chat = AsyncMock(return_value='{"scores": {}, "total_score": 0, "recommendation": "revise", "flags": []}')
    with patch.object(main, "_azure_openai_chat", chat):
        await main.review_proposal(main.ReviewRequest(proposal_text=text))

    assert text in chat.call_args.args[0][-1]["content"]


@pytest.mark.asyncio
async def test_audit_budget_sends_the_whole_budget_with_room_for_the_answer():
    """An unallowable cost after character 8,000 used to go unchecked."""
    text = "Reagents $1,000. " * 1000 + "Alcohol for staff party $5,000"
    chat = AsyncMock(return_value='{"line_items": [], "flags": [], "recommendation": "revise"}')
    with patch.object(main, "_azure_openai_chat", chat):
        await main.audit_budget(main.BudgetAuditRequest(budget_text=text, total_funding=2500000))

    assert text in chat.call_args.args[0][-1]["content"]
    assert chat.call_args.kwargs["max_tokens"] == 8000
