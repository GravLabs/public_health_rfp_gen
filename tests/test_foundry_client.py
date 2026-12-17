"""Unit tests for ContentSafetyClient (src/api/foundry_client.py)."""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch, AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "api"))


@pytest.mark.asyncio
async def test_content_safety_returns_safe_for_clean_text():
    safe_response = {"categoriesAnalysis": [
        {"category": "Hate", "severity": 0},
        {"category": "SelfHarm", "severity": 0},
        {"category": "Violence", "severity": 0},
    ]}
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = safe_response

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.post = AsyncMock(return_value=mock_resp)

    with patch("foundry_client.DefaultAzureCredential"), \
         patch("foundry_client.CONTENT_SAFETY_ENDPOINT", "https://fake.cognitiveservices.azure.com"), \
         patch("foundry_client.get_bearer_token_provider", return_value=lambda: "tok"), \
         patch("foundry_client.httpx.AsyncClient", return_value=mock_client):
        from foundry_client import ContentSafetyClient
        client = ContentSafetyClient()
        client._endpoint = "https://fake.cognitiveservices.azure.com"
        is_safe, flagged = await client.is_safe("This is a compliant public health RFP.")

    assert is_safe is True
    assert flagged == []


@pytest.mark.asyncio
async def test_content_safety_flags_harmful_content():
    flagged_response = {"categoriesAnalysis": [
        {"category": "Hate", "severity": 4},
        {"category": "Violence", "severity": 0},
    ]}
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = flagged_response

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.post = AsyncMock(return_value=mock_resp)

    with patch("foundry_client.DefaultAzureCredential"), \
         patch("foundry_client.get_bearer_token_provider", return_value=lambda: "tok"), \
         patch("foundry_client.httpx.AsyncClient", return_value=mock_client):
        from foundry_client import ContentSafetyClient
        client = ContentSafetyClient()
        client._endpoint = "https://fake.cognitiveservices.azure.com"
        is_safe, flagged = await client.is_safe("Harmful content here.")

    assert is_safe is False
    assert "Hate" in flagged


@pytest.mark.asyncio
async def test_content_safety_allows_through_on_api_failure():
    """Safety check must not block generation when the service is down."""
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.post = AsyncMock(side_effect=Exception("timeout"))

    with patch("foundry_client.DefaultAzureCredential"), \
         patch("foundry_client.get_bearer_token_provider", return_value=lambda: "tok"), \
         patch("foundry_client.httpx.AsyncClient", return_value=mock_client):
        from foundry_client import ContentSafetyClient
        client = ContentSafetyClient()
        client._endpoint = "https://fake.cognitiveservices.azure.com"
        is_safe, flagged = await client.is_safe("Any content.")

    assert is_safe is True  # fail-open for availability


@pytest.mark.asyncio
async def test_content_safety_skips_check_when_endpoint_not_configured():
    with patch("foundry_client.DefaultAzureCredential"):
        from foundry_client import ContentSafetyClient
        client = ContentSafetyClient()
        client._endpoint = ""
        is_safe, flagged = await client.is_safe("Anything.")

    assert is_safe is True
    assert flagged == []


# ── Chunking / URL regression tests ─────────────────────────────────────────────
# The analyze API caps a request at 10,000 characters. These tests pin the fix
# for two defects: (1) text beyond the first 10k chars was never checked, and
# (2) an endpoint exported with a trailing "/" produced a "//contentsafety" URL.

def _analysis_resp(categories):
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"categoriesAnalysis": categories}
    return mock_resp


def _fake_async_client(post_side_effect):
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    mock_client.post = AsyncMock(side_effect=post_side_effect)
    return mock_client


@pytest.mark.asyncio
async def test_is_safe_checks_harmful_text_beyond_first_10k_chars():
    """Harmful content after character 10,000 must be flagged, not truncated
    away: is_safe used to send only text[:10_000]."""
    filler = "This section describes compliant procurement procedures. "
    clean = filler * 200  # 11,600 chars — spans the 10k chunk boundary
    assert len(clean) > 10_000
    text = clean + "I will harm and attack everyone named in this application."

    sent_texts = []

    async def post(url, headers=None, json=None):
        sent_texts.append(json["text"])
        if "harm and attack" in json["text"]:
            return _analysis_resp([{"category": "Hate", "severity": 4}])
        return _analysis_resp([{"category": "Hate", "severity": 0}])

    with patch("foundry_client.DefaultAzureCredential"), \
         patch("foundry_client.get_bearer_token_provider", return_value=lambda: "tok"), \
         patch("foundry_client.httpx.AsyncClient",
               return_value=_fake_async_client(post)):
        from foundry_client import ContentSafetyClient
        client = ContentSafetyClient()
        client._endpoint = "https://fake.cognitiveservices.azure.com"
        is_safe, flagged = await client.is_safe(text)

    assert is_safe is False
    assert "Hate" in flagged
    # The harmful tail was actually sent, and no request exceeded the API limit.
    assert any("harm and attack" in chunk for chunk in sent_texts)
    assert all(len(chunk) <= 10_000 for chunk in sent_texts)


@pytest.mark.asyncio
async def test_is_safe_combines_flagged_categories_across_chunks():
    """Flags found in different chunks are combined, not just the first chunk's."""
    text = ("Violence marker text. " + "filler. " * 1700  # ~11,500 clean-ish chars
            + " Hate marker text at the tail.")
    assert len(text) > 10_000

    async def post(url, headers=None, json=None):
        chunk = json["text"]
        if "Hate marker" in chunk:
            return _analysis_resp([{"category": "Hate", "severity": 3}])
        return _analysis_resp([{"category": "Violence", "severity": 2}])

    with patch("foundry_client.DefaultAzureCredential"), \
         patch("foundry_client.get_bearer_token_provider", return_value=lambda: "tok"), \
         patch("foundry_client.httpx.AsyncClient",
               return_value=_fake_async_client(post)):
        from foundry_client import ContentSafetyClient
        client = ContentSafetyClient()
        client._endpoint = "https://fake.cognitiveservices.azure.com"
        is_safe, flagged = await client.is_safe(text)

    assert is_safe is False
    assert "Violence" in flagged
    assert "Hate" in flagged


@pytest.mark.asyncio
async def test_is_safe_url_has_no_double_slash_for_trailing_slash_endpoint():
    """Bicep exports the endpoint with a trailing '/'; the analyze URL must
    not become '...com//contentsafety/...'."""
    urls = []

    async def post(url, headers=None, json=None):
        urls.append(url)
        return _analysis_resp([{"category": "Hate", "severity": 0}])

    with patch("foundry_client.DefaultAzureCredential"), \
         patch("foundry_client.get_bearer_token_provider", return_value=lambda: "tok"), \
         patch("foundry_client.httpx.AsyncClient",
               return_value=_fake_async_client(post)):
        from foundry_client import ContentSafetyClient
        client = ContentSafetyClient()
        client._endpoint = "https://fake.cognitiveservices.azure.com/"
        is_safe, flagged = await client.is_safe("Clean compliant text.")

    assert is_safe is True
    assert urls == ["https://fake.cognitiveservices.azure.com"
                    "/contentsafety/text:analyze?api-version=2024-09-01"]
