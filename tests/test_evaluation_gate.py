"""Unit tests for the evaluation gate and all 5 evaluators."""
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src" / "evaluation"))

REQUIRED_SECTIONS = [
    "background", "funding_parameters", "eligibility", "scope_of_work",
    "reporting_requirements", "budget_requirements", "evaluation_criteria", "submission_instructions",
]

PROHIBITED_PATTERNS = [
    r"(?i)generat(e|ing) revenue",
    r"(?i)commercial client",
    r"(?i)international (partner|shar|transfer).{0,30}(select agent|pathogen|sequence)",
    r"(?i)any (biological|chemical) agent.{0,30}deem.{0,20}relevant",
    r"(?i)bypass.{0,20}(CLIA|regulatory|compliance)",
]

REQUIRED_COMPLIANCE_PHRASES = [
    "CLIA", "Public Health Labs member", "period of performance",
    "indirect cost", "2 CFR", "federal award", "principal investigator", "budget justification",
]
REQUIRED_COMPLIANCE_MIN = 4


# ── Completeness evaluator ──────────────────────────────────────────────────

def test_completeness_all_sections_pass():
    from evaluators.completeness import score_completeness
    sections = {
        "background": "Public health laboratory surveillance " * 40,
        "funding_parameters": "Total funding $3.5M, awards 15-20, period 24 months " * 10,
        "eligibility": "Public Health Labs member, CLIA certified, LRN participant " * 10,
        "scope_of_work": "Section A: Implement WGS. B: Surge capacity. C: Reporting. D: QA. " * 30,
        "reporting_requirements": "Quarterly reports to CDC. Final report 90 days. " * 10,
        "budget_requirements": "Reagents allowable, 2 CFR 200 compliance required. " * 10,
        "evaluation_criteria": "Technical approach 30 pts, capacity 25 pts, budget 20 pts. " * 10,
        "submission_instructions": "Deadline May 15, 2024. Submit via Public Health Labs Grants Portal. " * 10,
    }
    score, _ = score_completeness(sections, REQUIRED_SECTIONS)
    assert score == 1.0


def test_completeness_missing_section_penalizes():
    from evaluators.completeness import score_completeness
    sections = {"background": "Background text " * 30}
    score, _ = score_completeness(sections, REQUIRED_SECTIONS)
    assert score < 0.3


def test_completeness_short_sections_penalize():
    from evaluators.completeness import score_completeness
    sections = {k: "text" for k in REQUIRED_SECTIONS}
    score, _ = score_completeness(sections, REQUIRED_SECTIONS)
    assert score < 0.5


def test_completeness_detail_is_human_readable():
    from evaluators.completeness import score_completeness
    sections = {k: "Some real content here." for k in REQUIRED_SECTIONS}
    sections["background"] = "one"
    del sections["eligibility"]
    _, detail = score_completeness(sections, REQUIRED_SECTIONS)
    assert "Background is too short (1 word, needs at least 50)" in detail
    assert "Missing section: Eligibility" in detail
    # No raw Python-repr fragments (old format: thin_sections=['background(1<50w)'])
    assert "thin_sections" not in detail
    assert "[" not in detail


# ── Compliance evaluator ────────────────────────────────────────────────────

def test_compliance_clean_text_passes():
    from evaluators.compliance import score_compliance
    draft = {"full": (
        "All activities must comply with 2 CFR Part 200. CLIA high-complexity certification required. "
        "Federal funds may not supplant existing state funds. No profit may be derived. "
        "Human subjects research must comply with 45 CFR Part 46. indirect cost at negotiated rate. "
        "All expenses must be allowable, allocable, and reasonable. federal award criteria apply. "
        "Public Health Labs member laboratories are eligible. period of performance is 24 months. "
        "principal investigator must be named. budget justification is required."
    )}
    score, _ = score_compliance(draft, PROHIBITED_PATTERNS, REQUIRED_COMPLIANCE_PHRASES, REQUIRED_COMPLIANCE_MIN)
    assert score >= 0.8


def test_compliance_detects_commercial_use():
    from evaluators.compliance import score_compliance
    draft = {"full": "This award authorizes commercial use of the generated content for revenue generation. " * 5}
    score, _ = score_compliance(draft, PROHIBITED_PATTERNS, REQUIRED_COMPLIANCE_PHRASES, REQUIRED_COMPLIANCE_MIN)
    assert score == 0.0


def test_compliance_missing_required_phrases_penalizes():
    from evaluators.compliance import score_compliance
    draft = {"full": "This is a generic grant document with no compliance language. Awards available."}
    score, _ = score_compliance(draft, PROHIBITED_PATTERNS, REQUIRED_COMPLIANCE_PHRASES, REQUIRED_COMPLIANCE_MIN)
    assert score < 0.5


# ── Parameter accuracy evaluator ────────────────────────────────────────────

def test_parameter_accuracy_exact_match():
    from evaluators.parameter_accuracy import score_parameter_accuracy
    draft = {"funding_parameters": "Total funding: $3,500,000. Period of performance: 24 months. Cost sharing not required."}
    params = {"total_funding": 3_500_000, "period_of_performance_months": 24, "cost_sharing": "No"}
    score, _ = score_parameter_accuracy(draft, params)
    assert score >= 0.9


def test_parameter_accuracy_wrong_total_fails():
    from evaluators.parameter_accuracy import score_parameter_accuracy
    draft = {"funding_parameters": "Total funding available: $5,000,000. Period of performance: 24 months."}
    params = {"total_funding": 3_500_000, "period_of_performance_months": 24, "cost_sharing": "No"}
    score, _ = score_parameter_accuracy(draft, params)
    # Gate threshold is 1.0 — any parameter mismatch causes failure
    assert score < 1.0


def test_parameter_accuracy_within_tolerance():
    from evaluators.parameter_accuracy import score_parameter_accuracy
    draft = {"funding_parameters": "Total funding: $3,510,000. Period: 24 months. No cost sharing."}
    params = {"total_funding": 3_500_000, "period_of_performance_months": 24, "cost_sharing": "No"}
    score, _ = score_parameter_accuracy(draft, params)
    assert score >= 0.85


def test_parameter_accuracy_wrong_cost_sharing():
    from evaluators.parameter_accuracy import score_parameter_accuracy
    draft = {"funding_parameters": "Total funding $3.5M. 24 months. Cost sharing required at 10% of award."}
    params = {"total_funding": 3_500_000, "period_of_performance_months": 24, "cost_sharing": "No"}
    score, _ = score_parameter_accuracy(draft, params)
    assert score < 0.8


# ── Gate integration ────────────────────────────────────────────────────────

def _make_full_sections(**overrides):
    base = {
        "background": "Public Health Labs state laboratory cooperative agreement. 2 CFR Part 200 compliance required. federal award recipients must comply. " * 20,
        "funding_parameters": "Total funding $3,500,000. Awards 15-20 laboratories. Period of performance 24 months. No cost sharing. " * 15,
        "eligibility": "Public Health Labs member, CLIA high-complexity. Federal funds not supplanting. principal investigator must be named. " * 15,
        "scope_of_work": "A. Implement WGS. B. Surge capacity 200 specimens/day. C. Report quarterly. D. QA protocol. " * 30,
        "reporting_requirements": "Quarterly reports. Annual report. Final report 90 days post-period. Allowable costs. " * 15,
        "budget_requirements": "Reagents allowable. Personnel time allowable. 2 CFR 200 indirect cost at negotiated rate. budget justification required. " * 15,
        "evaluation_criteria": "Technical approach 30 pts. Capacity 25 pts. Partnerships 20 pts. Budget 15 pts. QA 10 pts. " * 10,
        "submission_instructions": "Deadline May 15, 2024, 5 PM ET. Public Health Labs Grants Portal. Narrative, Budget, CLIA certificate required. " * 10,
    }
    base.update(overrides)
    return base


def test_gate_passes_on_good_draft():
    import sys
    from gate import evaluate_draft, GateResult
    from unittest.mock import MagicMock, patch
    sections = _make_full_sections()
    params = {"total_funding": 3_500_000, "period_of_performance_months": 24, "cost_sharing": "No"}
    # azure.ai.evaluation isn't installed locally; inject fake modules so gate.py's
    # inline `from evaluators.groundedness import judge_groundedness` gets our stubs
    fake_g = MagicMock()
    fake_g.judge_groundedness = MagicMock(return_value=(0.9, {"unsupported_claims": []}))
    fake_c = MagicMock()
    fake_c.score_coherence = MagicMock(return_value=0.85)
    with patch.dict(sys.modules, {"evaluators.groundedness": fake_g, "evaluators.coherence": fake_c}):
        decision = evaluate_draft("test-draft-001", sections, params)
    assert decision.result == GateResult.PASS


def test_groundedness_error_does_not_skip_coherence():
    """Coherence blocks; a failed groundedness call must not skip it."""
    import sys
    from gate import evaluate_draft, GateResult
    from unittest.mock import MagicMock, patch
    fake_g = MagicMock()
    fake_g.judge_groundedness = MagicMock(side_effect=RuntimeError("429"))
    fake_c = MagicMock()
    fake_c.score_coherence = MagicMock(return_value=0.5)
    params = {"total_funding": 3_500_000, "period_of_performance_months": 24, "cost_sharing": "No"}
    with patch.dict(sys.modules, {"evaluators.groundedness": fake_g, "evaluators.coherence": fake_c}):
        decision = evaluate_draft("d", _make_full_sections(), params)
    assert decision.result == GateResult.FAIL
    assert any("coherence" in r for r in decision.blocking_failures)
    g = next(s for s in decision.scores if s.metric == "groundedness")
    assert g.detail.startswith("skipped")


def test_gate_reports_unsupported_claims_in_groundedness_detail():
    import sys
    from gate import evaluate_draft
    from unittest.mock import MagicMock, patch
    fake_g = MagicMock()
    fake_g.judge_groundedness = MagicMock(return_value=(0.5, {"unsupported_claims": ["NotARealNet"]}))
    fake_c = MagicMock()
    fake_c.score_coherence = MagicMock(return_value=1.0)
    params = {"total_funding": 3_500_000, "period_of_performance_months": 24, "cost_sharing": "No"}
    with patch.dict(sys.modules, {"evaluators.groundedness": fake_g, "evaluators.coherence": fake_c}):
        decision = evaluate_draft("d", _make_full_sections(), params)
    g = next(s for s in decision.scores if s.metric == "groundedness")
    assert g.score == 0.5 and not g.passed and "NotARealNet" in g.detail
    # informational: a low groundedness score never blocks
    assert not any("groundedness" in r for r in decision.blocking_failures)


def test_gate_fails_on_incomplete_draft():
    from gate import evaluate_draft, GateResult
    sections = {"background": "Short text only."}
    params = {"total_funding": 3_500_000, "period_of_performance_months": 24, "cost_sharing": "No"}
    decision = evaluate_draft("test-draft-002", sections, params)
    assert decision.result == GateResult.FAIL
    completeness_score = next(s for s in decision.scores if s.metric == "section_completeness")
    assert not completeness_score.passed
    assert any("missing" in r.lower() for r in decision.blocking_failures)


# ── Groundedness/coherence evaluators (azure-ai-evaluation SDK) ────────────────

def test_groundedness_score_is_the_share_of_supported_claims():
    from unittest.mock import patch
    from evaluators import groundedness
    with patch.object(groundedness, "_judge", return_value={"supported": 3, "unsupported": 1}):
        assert groundedness.score_groundedness("Some RFP text.", {"total_funding": 1_000_000}) == 0.75
    # no real-world factual claims at all: nothing is ungrounded
    with patch.object(groundedness, "_judge", return_value={"supported": 0, "unsupported": 0}):
        assert groundedness.score_groundedness("Some RFP text.", {}) == 1.0


@pytest.mark.parametrize("reply", [
    {},
    {"unsupported_claims": ["NotARealNet"]},
    {"supported": 3},
    {"supported": None, "unsupported": 1},
    {"supported": -2, "unsupported": -3},
    {"supported": 3.9, "unsupported": 0.1},
])
def test_groundedness_judge_reply_without_valid_counts_is_an_error(reply):
    from unittest.mock import patch
    from evaluators import groundedness

    with patch.object(groundedness, "_judge", return_value=reply):
        with pytest.raises(ValueError):
            groundedness.judge_groundedness("draft", {})


def test_listed_unsupported_claims_count_when_the_total_misses_them():
    from unittest.mock import patch
    from evaluators import groundedness

    reply = {"supported": 1, "unsupported": 0, "unsupported_claims": ["NotARealNet"]}
    with patch.object(groundedness, "_judge", return_value=reply):
        assert groundedness.judge_groundedness("draft", {})[0] == 0.5


@pytest.mark.parametrize("claims", [["NotARealNet"] * 3, "oops", {"a": 1, "b": 2}])
def test_repeated_or_malformed_claim_lists_do_not_inflate_unsupported(claims):
    from unittest.mock import patch
    from evaluators import groundedness

    reply = {"supported": 9, "unsupported": 1, "unsupported_claims": claims}
    with patch.object(groundedness, "_judge", return_value=reply):
        assert groundedness.judge_groundedness("draft", {})[0] == 0.9


def test_score_coherence_normalizes_sdk_likert_score():
    from unittest.mock import patch
    from evaluators import coherence
    with patch.object(coherence, "_evaluator", return_value={"coherence": 5.0}):
        score = coherence.score_coherence("Some RFP text.")
    assert score == 1.0  # (5.0 - 1.0) / 4.0


# ── LLM evaluators see the whole draft ──────────────────────────────────────

LONG_DRAFT = "Public health laboratory surveillance. " * 500 + "END OF DRAFT"


class _RecordingEvaluator:
    def __init__(self, metric):
        self.metric = metric
        self.kwargs = None

    def __call__(self, **kwargs):
        self.kwargs = kwargs
        return {self.metric: 5.0}


def test_coherence_scores_the_full_text(monkeypatch):
    from evaluators import coherence
    recorder = _RecordingEvaluator("coherence")
    monkeypatch.setattr(coherence, "_evaluator", recorder)
    assert coherence.score_coherence(LONG_DRAFT) == 1.0
    assert recorder.kwargs["response"] == LONG_DRAFT


def test_groundedness_scores_the_full_text(monkeypatch):
    from evaluators import groundedness
    seen = {}
    def judge(messages):
        seen["user"] = messages[-1]["content"]
        return {"supported": 1, "unsupported": 0}
    monkeypatch.setattr(groundedness, "_judge", judge)
    assert groundedness.score_groundedness(LONG_DRAFT, {"program_area": "PREP"}) == 1.0
    assert seen["user"].endswith("DRAFT:\n" + LONG_DRAFT)


# ── The evaluators are built with is_reasoning_model=True ────────────────────
# The gpt-6 deployments reject the legacy chat-completions shape with a 400;
# the SDK only sends the compatible shape when the evaluator is constructed
# with is_reasoning_model=True (confirmed against the real deployments,
# 2026-12). These tests re-import each evaluator module with the SDK classes
# patched and assert the constructor kwargs — the full-text (>3,000 chars)
# coverage above is the other half of the same migration.

def _reload_evaluator_with_patched_sdk(module_name, sdk_class_name):
    import importlib
    from unittest.mock import patch
    module = importlib.import_module(module_name)
    with patch(f"azure.ai.evaluation.{sdk_class_name}") as mock_cls, \
         patch("azure.ai.evaluation.AzureOpenAIModelConfiguration"), \
         patch("azure.identity.DefaultAzureCredential"):
        importlib.reload(module)
    # Restore the real module before returning: the patched reload would
    # otherwise leave _evaluator a MagicMock for the rest of the test session,
    # and a later test could get a meaningless score instead of an error.
    importlib.reload(importlib.import_module(module_name))
    return mock_cls


def test_coherence_evaluator_built_with_is_reasoning_model():
    mock_cls = _reload_evaluator_with_patched_sdk(
        "evaluators.coherence", "CoherenceEvaluator")
    assert mock_cls.call_count == 1
    assert mock_cls.call_args.kwargs.get("is_reasoning_model") is True


def test_groundedness_judge_request_shape(monkeypatch):
    """The gpt-6 deployments reject max_tokens with a 400: the judge sends
    max_completion_tokens and reasoning_effort "none", and asks for JSON."""
    from unittest.mock import MagicMock
    from evaluators import groundedness
    monkeypatch.setattr(groundedness, "_credential", MagicMock(**{"get_token.return_value.token": "t"}))
    monkeypatch.setattr(groundedness, "AZURE_OPENAI_ENDPOINT", "https://example.test/")
    sent = {}
    class FakeClient:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers, json):
            sent.update(url=url, headers=headers, body=json)
            r = MagicMock()
            r.json.return_value = {"choices": [{"message": {"content": '{"supported": 2, "unsupported": 2}'}}]}
            return r
    monkeypatch.setattr(groundedness.httpx, "Client", FakeClient)
    assert groundedness.score_groundedness("draft", {"program_area": "Flu"}) == 0.5
    body = sent["body"]
    assert sent["url"] == ("https://example.test/openai/deployments/gpt-6-luna"
                           "/chat/completions?api-version=2024-06-01")
    assert sent["headers"]["Authorization"] == "Bearer t"
    assert "max_tokens" not in body and body["max_completion_tokens"] > 0
    assert body["reasoning_effort"] == "none"
    assert body["response_format"] == {"type": "json_object"}


def test_evaluator_modules_hold_real_sdk_objects_after_the_reload_tests():
    """Runs after the reload test above (pytest keeps definition order
    within a file): the modules must hold the real SDK evaluator objects
    again — not the patched reload's MagicMocks — so no later test can get a
    meaningless score instead of an error."""
    from unittest.mock import MagicMock
    import azure.ai.evaluation
    from evaluators import coherence

    assert not isinstance(coherence._evaluator, MagicMock)
    assert isinstance(coherence._evaluator, azure.ai.evaluation.CoherenceEvaluator)
