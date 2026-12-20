"""
Groundedness evaluator — uses the Azure AI Foundry Evaluation SDK
(azure-ai-evaluation) directly, not a hand-rolled REST call.

Evaluates whether the RFP content is supported by what it was written from:
the request parameters and the excerpts of similar RFPs that retrieval gave
the generator (input_spec["_grounding_context"]). The score is reported but
never blocks (see gate.py).

Auth: DefaultAzureCredential (managed identity) — no API keys.
"""

import os

from azure.ai.evaluation import AzureOpenAIModelConfiguration, GroundednessEvaluator
from azure.identity import DefaultAzureCredential

AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT", "")
MINI_DEPLOYMENT = os.getenv("AZURE_OPENAI_MINI_DEPLOYMENT", "gpt-6-luna")

_model_config = AzureOpenAIModelConfiguration(
    azure_endpoint=AZURE_OPENAI_ENDPOINT,
    azure_deployment=MINI_DEPLOYMENT,
)
# is_reasoning_model=True: without it the SDK sends the legacy chat-completions
# shape the gpt-6 deployments reject with a 400 (confirmed against the real
# deployments, 2026-12).
_evaluator = GroundednessEvaluator(
    model_config=_model_config,
    credential=DefaultAzureCredential(),
    is_reasoning_model=True,
)


def score_groundedness(generated_text: str, input_spec: dict) -> float:
    """Likert 1-5 groundedness from the SDK evaluator, normalized to 0-1."""
    params_summary = ", ".join(
        f"{k}={v}" for k, v in input_spec.items()
        if k not in ("_grounding_context",) and v is not None
    )
    context = f"Program parameters: {params_summary}"
    sources = input_spec.get("_grounding_context")
    if sources:
        context += f"\n\nExcerpts from similar RFPs the draft was written from:\n{sources}"
    result = _evaluator(
        query="Generate a federal public health cooperative agreement RFP consistent with these parameters.",
        response=generated_text,
        context=context,
    )
    raw = result.get("groundedness", 3.0)
    return (float(raw) - 1.0) / 4.0
