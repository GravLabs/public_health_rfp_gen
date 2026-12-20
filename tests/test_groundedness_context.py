"""Groundedness is judged against what the draft was written from.

The judge checks the draft's real-world factual claims against the request
parameters and the retrieved RFP excerpts.

Before the fix the evaluator's only context was five request numbers, so it
scored every live draft 2 out of 5 (0.25): almost nothing in a full RFP can be
supported by a funding total and a month count. The retrieved RFP excerpts the
orchestrator gave the generator now reach the evaluator as context.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "evaluation"))
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "api"))
sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "bot"))

import main  # noqa: E402
from models import RfpDraft, RfpRequest  # noqa: E402

SOURCES = "[RFP: RFP-2021-FLU-016 | Section: scope_of_work]\nEstablish ICU-based SARI surveillance."


class _Recorder:
    def __init__(self):
        self.user = None

    def __call__(self, messages):
        self.user = messages[-1]["content"]
        return {"supported": 3, "unsupported": 1}


def test_judge_sees_parameters_and_retrieved_sources(monkeypatch):
    from evaluators import groundedness
    rec = _Recorder()
    monkeypatch.setattr(groundedness, "_judge", rec)
    groundedness.score_groundedness("draft", {"program_area": "Influenza", "_grounding_context": SOURCES})
    assert "PARAMETERS:\nprogram_area=Influenza" in rec.user
    assert f"SOURCES:\n{SOURCES}" in rec.user
    # the sources are not repeated inside the parameter list
    assert "_grounding_context" not in rec.user


def test_judge_without_sources_says_so(monkeypatch):
    from evaluators import groundedness
    rec = _Recorder()
    monkeypatch.setattr(groundedness, "_judge", rec)
    groundedness.score_groundedness("draft", {"program_area": "Influenza", "_grounding_context": ""})
    assert "SOURCES:\n(none)" in rec.user


def test_judge_instructions_exclude_terms_the_rfp_sets():
    """The judge checks claims about the world, not the RFP's own terms
    (the SDK metric scored every live draft 2/5 for setting deadlines)."""
    from evaluators.groundedness import JUDGE_INSTRUCTIONS
    for term in ("deadlines", "performance targets", "milestones", "evaluation criteria"):
        assert term in JUDGE_INSTRUCTIONS
    assert "not\nyour own knowledge" in JUDGE_INSTRUCTIONS


def _request():
    return RfpRequest(program_area="Influenza Surveillance", federal_sponsor="CDC",
                      total_funding=2_500_000, period_of_performance_months=24,
                      fiscal_year="2026", key_requirements=["CLIA"])


def _draft(**kw):
    return RfpDraft(draft_id="d1", rfp_id="r1", program_area="Influenza Surveillance",
                    federal_sponsor="CDC", generated_at="2026-12-20T00:00:00Z",
                    sections={"background": "text"}, **kw)


@pytest.mark.asyncio
async def test_run_evaluation_passes_grounding_text_and_request_details():
    seen = {}

    def fake_evaluate(draft_id, draft, input_spec):
        seen.update(input_spec)
        return SimpleNamespace(result="PASS", scores=[], blocking_failures=[])

    fake_gate = SimpleNamespace(evaluate_draft=fake_evaluate, GateResult=SimpleNamespace(PASS="PASS"))
    with patch.dict(sys.modules, {"gate": fake_gate}):
        await main._run_evaluation(_draft(grounding_text=SOURCES), _request())
    assert seen["_grounding_context"] == SOURCES
    assert seen["program_area"] == "Influenza Surveillance"
    assert seen["fiscal_year"] == "2026"
    # parameter accuracy still gets its keys
    assert seen["total_funding"] == 2_500_000
    assert seen["period_of_performance_months"] == 24


class _FakeStreamResponse:
    def __init__(self, lines):
        self._lines = lines

    def raise_for_status(self):
        pass

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _FakeStreamCtx:
    def __init__(self, lines):
        self._resp = _FakeStreamResponse(lines)

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, *a):
        return False


class _FakeClient:
    def __init__(self, lines):
        self._lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def stream(self, *a, **kw):
        return _FakeStreamCtx(self._lines)


@pytest.mark.asyncio
async def test_stream_collects_grounding_text_for_the_gate(monkeypatch):
    lines = [
        json.dumps({"type": "started", "total": 1, "groundingText": "SHARED "}),
        json.dumps({"type": "section", "sectionKey": "background", "sectionText": "t",
                    "index": 1, "total": 1, "groundingText": "SECTION"}),
    ]
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda *a, **kw: _FakeClient(lines))
    seen = {}

    async def fake_eval(draft, request):
        seen["grounding_text"] = draft.grounding_text
        raise RuntimeError("stop here")

    async def no_safety(sections):
        return None

    monkeypatch.setattr(main, "_run_evaluation", fake_eval)
    monkeypatch.setattr(main, "_check_content_safety", no_safety)
    resp = await main.generate_stream(_request())
    async for _ in resp.body_iterator:
        pass
    assert seen["grounding_text"] == "SHARED SECTION"
