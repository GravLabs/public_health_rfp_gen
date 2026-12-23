"""
Groundedness evaluator: are the draft's real-world factual claims supported by
what it was written from?

A model judge (the evaluation deployment, gpt-6-luna) lists the draft's
factual claims about the world outside the RFP (named programs, networks,
agencies, laws and regulations, technical standards, epidemiological facts)
and checks each against the request parameters and the excerpts of similar
RFPs that retrieval gave the generator (input_spec["_grounding_context"]).

Terms the RFP sets for itself (deadlines, amounts, targets, milestones,
criteria, eligibility rules, reporting schedules, required documents) are not
claims about the world, so they are not judged. The azure-ai-evaluation
GroundednessEvaluator judged every statement, and scored every live draft 2/5
because a new RFP must set terms no source contains.

Score = supported claims / all factual claims (1.0 when there are none).
The gate reports it and never blocks on it.

Auth: DefaultAzureCredential (managed identity), no API keys.
"""

import json
import os

import httpx
from azure.identity import DefaultAzureCredential

AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT", "")
MINI_DEPLOYMENT = os.getenv("AZURE_OPENAI_MINI_DEPLOYMENT", "gpt-6-luna")

_credential = DefaultAzureCredential()

JUDGE_INSTRUCTIONS = """You check a draft public health RFP for factual grounding.

A factual claim is a statement about the real world outside this RFP: named programs,
networks and surveillance systems, agencies and offices, laws, regulations and citations,
technical standards and methods, and historical or epidemiological facts.

These are NOT factual claims; ignore them: terms the RFP sets for itself, such as
deadlines and dates, funding amounts, award counts and ranges, performance targets,
milestones, deliverables, evaluation criteria and points, eligibility rules, reporting
schedules, page limits and required documents.

Judge each factual claim in the DRAFT against the PARAMETERS and SOURCES only, not
your own knowledge. Supported: the parameters or sources state it or plainly imply it.
Unsupported: they do not, or they contradict it.

Return JSON only:
{"supported": <int>, "unsupported": <int>, "unsupported_claims": [<up to 10 short quotes>]}"""


def _judge(messages: list[dict]) -> dict:
    token = _credential.get_token("https://cognitiveservices.azure.com/.default").token
    url = (f"{AZURE_OPENAI_ENDPOINT.rstrip('/')}/openai/deployments/{MINI_DEPLOYMENT}"
           f"/chat/completions?api-version=2024-06-01")
    # Same request shape as the API's other model calls: max_completion_tokens
    # and reasoning_effort "none" (the gpt-6 deployments reject max_tokens).
    body = {
        "messages": messages,
        "max_completion_tokens": 1500,
        "reasoning_effort": "none",
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    with httpx.Client(timeout=120) as client:
        resp = client.post(url, headers={"Authorization": f"Bearer {token}"}, json=body)
        resp.raise_for_status()
        return json.loads(resp.json()["choices"][0]["message"]["content"])


def judge_groundedness(generated_text: str, input_spec: dict) -> tuple[float, dict]:
    """Return (score 0-1, the judge's verdict)."""
    params_summary = ", ".join(
        f"{k}={v}" for k, v in input_spec.items()
        if k not in ("_grounding_context",) and v is not None
    )
    sources = input_spec.get("_grounding_context") or "(none)"
    verdict = _judge([
        {"role": "system", "content": JUDGE_INSTRUCTIONS},
        {"role": "user", "content": (
            f"PARAMETERS:\n{params_summary}\n\nSOURCES:\n{sources}\n\nDRAFT:\n{generated_text}"
        )},
    ])
    # JSON mode guarantees JSON, not these keys. Without valid counts there is no
    # score: raise, and the gate reports the metric as skipped instead of 1.0.
    supported, unsupported = verdict.get("supported"), verdict.get("unsupported")
    if not all(type(n) is int and n >= 0 for n in (supported, unsupported)):
        raise ValueError(f"judge reply has no valid claim counts: {verdict}")
    # A claim the judge listed as unsupported counts even if its total missed it.
    claims = verdict.get("unsupported_claims")
    listed = {str(c) for c in claims} if isinstance(claims, list) else set()
    unsupported = max(unsupported, len(listed))
    total = supported + unsupported
    return (supported / total if total else 1.0), verdict


def score_groundedness(generated_text: str, input_spec: dict) -> float:
    """Share of the draft's factual claims supported by its parameters and sources."""
    return judge_groundedness(generated_text, input_spec)[0]
