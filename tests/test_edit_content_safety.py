"""Regression tests for the content-safety edit bypass.

Before the fix, /drafts/{id}/edit and /drafts/{id}/edit/ai mutated
cached["sections"] *before* _check_content_safety ran, so a 422-rejected edit
still left the flagged text in the draft cache — and /export would happily
upload it. A rejected edit must leave the cached draft exactly as it was.
"""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "api"))
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "bot"))

import main  # noqa: E402
from models import (  # noqa: E402
    DraftStatus,
    EvaluationResult,
    EvaluatorScores,
    GateDecision,
    RfpRequest,
    TokenUsage,
)


class _FakeSafetyClient:
    """Stand-in for ContentSafetyClient with a canned verdict."""

    def __init__(self, safe: bool, flagged: list[str]):
        self._safe = safe
        self._flagged = flagged
        self.checked_texts: list[str] = []

    async def is_safe(self, text: str) -> tuple[bool, list[str]]:
        self.checked_texts.append(text)
        return self._safe, list(self._flagged)


def _cached_draft(draft_id: str = "d1") -> dict:
    """A cached draft shaped exactly like the one generate-and-evaluate stores:
    gate-PASS and human-APPROVED, so a rejected edit must change nothing."""
    return {
        "rfp_id": "Public Health Labs-RFP-IMMUNIZ-abc123",
        "sections": {
            "objective": "Original clean objective text.",
            "scope": "Original clean scope text.",
        },
        "program_area": "Immunization",
        "federal_sponsor": "CDC",
        "generated_at": "2026-01-01T00:00:00Z",
        "token_usage": TokenUsage(),
        "request": RfpRequest(
            program_area="Immunization",
            federal_sponsor="CDC",
            total_funding=5_000_000,
            period_of_performance_months=36,
        ),
        "status": DraftStatus.APPROVED,
        "gate_decision": GateDecision.PASS,
        "reject_reason": None,
        "edit_version": 0,
    }


def _snapshot(cached: dict) -> dict:
    """Copy the mutable parts of a cache entry for before/after comparison."""
    return {
        "sections": dict(cached["sections"]),
        "status": cached["status"],
        "gate_decision": cached["gate_decision"],
        "edit_version": cached["edit_version"],
    }


@pytest_asyncio.fixture
async def api_client():
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
def draft_in_cache():
    draft_id = "d1"
    main._draft_cache[draft_id] = _cached_draft(draft_id)
    yield draft_id
    main._draft_cache.pop(draft_id, None)


@pytest.mark.asyncio
async def test_rejected_edit_leaves_cached_draft_unchanged(api_client, draft_in_cache):
    draft_id = draft_in_cache
    before = _snapshot(main._draft_cache[draft_id])
    flagged_client = _FakeSafetyClient(safe=False, flagged=["Hate"])
    mock_eval = AsyncMock()

    with patch.object(main, "_content_safety_client", flagged_client), \
         patch.object(main, "_run_evaluation", mock_eval):
        resp = await api_client.post(
            f"/drafts/{draft_id}/edit",
            json={"sections": {"objective": "harmful replacement text"}},
        )

    assert resp.status_code == 422
    assert "Hate" in resp.json()["detail"]

    cached = main._draft_cache[draft_id]
    assert _snapshot(cached) == before, "a 422-rejected edit must not touch the cached draft"
    assert cached["sections"]["objective"] == "Original clean objective text."
    mock_eval.assert_not_awaited()  # gate never runs on rejected text


@pytest.mark.asyncio
async def test_rejected_ai_edit_leaves_cached_draft_unchanged(api_client, draft_in_cache):
    draft_id = draft_in_cache
    before = _snapshot(main._draft_cache[draft_id])
    flagged_client = _FakeSafetyClient(safe=False, flagged=["SelfHarm"])
    mock_eval = AsyncMock()

    with patch.object(main, "_content_safety_client", flagged_client), \
         patch.object(main, "_azure_openai_chat",
                      AsyncMock(return_value='{"new_text": "harmful rewritten text"}')), \
         patch.object(main, "_run_evaluation", mock_eval):
        resp = await api_client.post(
            f"/drafts/{draft_id}/edit/ai",
            json={"section_key": "objective", "instruction": "make it harmful"},
        )

    assert resp.status_code == 422
    assert "SelfHarm" in resp.json()["detail"]

    cached = main._draft_cache[draft_id]
    assert _snapshot(cached) == before, "a 422-rejected AI edit must not touch the cached draft"
    assert cached["sections"]["objective"] == "Original clean objective text."
    mock_eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_accepted_edit_is_applied_and_reevaluated(api_client, draft_in_cache):
    """The fix must not break the happy path: a safety-clean edit still updates
    the cache, resets status to PENDING and re-runs the gate."""
    draft_id = draft_in_cache
    safe_client = _FakeSafetyClient(safe=True, flagged=[])
    mock_eval = AsyncMock(return_value=EvaluationResult(
        draft_id=draft_id,
        rfp_id="Public Health Labs-RFP-IMMUNIZ-abc123",
        gate_decision=GateDecision.PASS,
        scores=EvaluatorScores(
            completeness=1.0, parameter_accuracy=1.0, compliance=1.0,
            groundedness=1.0, coherence=1.0,
        ),
    ))

    with patch.object(main, "_content_safety_client", safe_client), \
         patch.object(main, "_run_evaluation", mock_eval):
        resp = await api_client.post(
            f"/drafts/{draft_id}/edit",
            json={"sections": {"objective": "New clean objective text."}},
        )

    assert resp.status_code == 200
    cached = main._draft_cache[draft_id]
    assert cached["sections"]["objective"] == "New clean objective text."
    assert cached["sections"]["scope"] == "Original clean scope text."  # untouched key survives
    assert cached["status"] == DraftStatus.PENDING  # an edit un-decides the draft
    mock_eval.assert_awaited_once()
    # The safety check saw the *candidate* text, not the stale cached one.
    assert len(safe_client.checked_texts) == 1
    checked = safe_client.checked_texts[0]
    assert "New clean objective text." in checked
    assert "Original clean objective text." not in checked