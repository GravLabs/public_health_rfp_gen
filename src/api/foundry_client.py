"""
Azure AI Foundry integration — first-class component of the Public Health RFP POC.
Responsibilities:
  1. Content Safety: check generated drafts for harmful content
  2. Tracing: AI Foundry native tracing for prompt/response spans
  3. Project metadata: list deployments, connections, evaluation runs

Groundedness/coherence evaluation lives in src/evaluation/evaluators/ instead
(it needs to run there regardless of which service calls the gate, and shares
the same azure-ai-evaluation SDK usage pattern this file used to duplicate).

Authentication: DefaultAzureCredential → Cognitive Services OpenAI User role on
the AI Foundry resource.
"""
from __future__ import annotations

import logging
import os
from typing import Optional

from azure.identity import DefaultAzureCredential, get_bearer_token_provider
import httpx

log = logging.getLogger(__name__)

# AI Foundry project connection — set by post-provision.sh via AZD env vars
FOUNDRY_PROJECT_ENDPOINT = os.getenv("AZURE_AI_FOUNDRY_PROJECT_ENDPOINT", "")
FOUNDRY_SUBSCRIPTION_ID = os.getenv("AZURE_SUBSCRIPTION_ID", "")
FOUNDRY_RESOURCE_GROUP = os.getenv("AZURE_RESOURCE_GROUP", "")
FOUNDRY_PROJECT_NAME = os.getenv("AZURE_AI_FOUNDRY_PROJECT_NAME", "")
# The unified Foundry resource (Microsoft.CognitiveServices/accounts): model
# deployments belong to the account, not to an ML workspace or a project.
FOUNDRY_ACCOUNT_NAME = os.getenv("AZURE_AI_FOUNDRY_NAME", "")
AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT", "")
AZURE_OPENAI_GPT_DEPLOYMENT = os.getenv("AZURE_OPENAI_GPT_DEPLOYMENT", "gpt-6-sol")
CONTENT_SAFETY_ENDPOINT = os.getenv("AZURE_CONTENT_SAFETY_ENDPOINT", "")


class ContentSafetyClient:
    """
    Azure AI Content Safety — checks generated RFP drafts for harmful content.
    Required before returning any draft to the caller.
    Endpoint: AZURE_CONTENT_SAFETY_ENDPOINT — the same unified AI Foundry
    resource as AZURE_OPENAI_ENDPOINT (infra/modules/foundry.bicep); an
    AIServices account serves /contentsafety/* alongside /openai/*, no
    separate resource needed.
    """

    # The text:analyze API caps a single request at 10,000 characters.
    MAX_CHARS_PER_REQUEST = 10_000

    def __init__(self, credential: Optional[DefaultAzureCredential] = None):
        self._credential = credential or DefaultAzureCredential()
        self._endpoint = CONTENT_SAFETY_ENDPOINT

    async def is_safe(self, text: str) -> tuple[bool, list[str]]:
        """
        Check text for harmful content categories.
        Returns (is_safe, list_of_flagged_categories).

        Text longer than the 10,000-char API limit is checked in consecutive
        chunks and the flagged categories are combined — previously only
        text[:10_000] was ever sent, so anything past it went unchecked.
        A failing chunk fails open (documented design: a Content Safety
        outage must not block generation), but flags found in chunks that
        did succeed are still reported.
        """
        if not self._endpoint:
            log.debug("Content Safety endpoint not configured — skipping check")
            return True, []

        token = get_bearer_token_provider(
            self._credential, "https://cognitiveservices.azure.com/.default"
        )()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        # The Bicep-exported endpoint ends in "/", which would otherwise
        # produce a "...com//contentsafety/..." URL.
        endpoint = self._endpoint.rstrip("/")
        url = f"{endpoint}/contentsafety/text:analyze?api-version=2024-09-01"

        flagged: list[str] = []
        async with httpx.AsyncClient(timeout=30) as client:
            for start in range(0, len(text), self.MAX_CHARS_PER_REQUEST):
                body = {
                    "text": text[start:start + self.MAX_CHARS_PER_REQUEST],
                    "categories": ["Hate", "SelfHarm", "Violence"],
                    "outputType": "FourSeverityLevels"
                }
                try:
                    resp = await client.post(url, headers=headers, json=body)
                    resp.raise_for_status()
                    results = resp.json().get("categoriesAnalysis", [])
                    flagged.extend(
                        r["category"] for r in results if r.get("severity", 0) >= 2
                    )
                except Exception as e:
                    log.warning("Content Safety check failed (allowing through): %s", e)

        # Combine chunk results, de-duplicated and order-preserving.
        return len(flagged) == 0, list(dict.fromkeys(flagged))


class FoundryTracer:
    """
    Configures AI Foundry native tracing (OpenTelemetry → Azure Monitor).
    Call setup() once at application startup.
    """

    @staticmethod
    def setup(project_endpoint: Optional[str] = None, app_insights_conn_str: Optional[str] = None) -> None:
        endpoint = project_endpoint or FOUNDRY_PROJECT_ENDPOINT
        conn_str = app_insights_conn_str or os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")

        if not conn_str:
            log.warning("AI Foundry tracing: no App Insights connection string — traces will not be exported")
            return

        try:
            from azure.monitor.opentelemetry import configure_azure_monitor
            configure_azure_monitor(connection_string=conn_str)
            # Enable Semantic Kernel / AI SDK instrumentation
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry import trace
            log.info("AI Foundry tracing configured → App Insights")
        except ImportError as e:
            log.warning("AI Foundry tracing setup failed (missing package): %s", e)

    @staticmethod
    def get_tracer(name: str = "pubhealth.rfp.foundry"):
        from opentelemetry import trace
        return trace.get_tracer(name)


class FoundryProjectClient:
    """
    Management-plane client for the AI Foundry project.
    Lists deployments, connections, and evaluation run history.
    """

    def __init__(self, credential: Optional[DefaultAzureCredential] = None):
        self._credential = credential or DefaultAzureCredential()
        from azure.identity import get_bearer_token_provider
        self._token_provider = get_bearer_token_provider(
            self._credential, "https://management.azure.com/.default"
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token_provider()}"}

    async def list_deployments(self) -> list[dict]:
        """List the model deployments of the AI Foundry account.

        The deployments are Microsoft.CognitiveServices/accounts/deployments
        resources (see infra/modules/foundry.bicep), so they are listed from
        the account — the old MachineLearningServices workspace path belongs
        to the pre-migration topology and always comes back empty here.
        """
        url = (
            f"https://management.azure.com/subscriptions/{FOUNDRY_SUBSCRIPTION_ID}"
            f"/resourceGroups/{FOUNDRY_RESOURCE_GROUP}"
            f"/providers/Microsoft.CognitiveServices/accounts/{FOUNDRY_ACCOUNT_NAME}"
            f"/deployments?api-version=2024-10-01"
        )
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.get(url, headers=self._headers())
                resp.raise_for_status()
                return resp.json().get("value", [])
        except Exception as e:
            log.warning("Failed to list Foundry deployments: %s", e)
            return []

    async def get_project_info(self) -> dict:
        """Return key AI Foundry project metadata for health checks."""
        return {
            "endpoint": FOUNDRY_PROJECT_ENDPOINT,
            "project_name": FOUNDRY_PROJECT_NAME,
            "chat_deployment": AZURE_OPENAI_GPT_DEPLOYMENT,
            "content_safety_configured": bool(CONTENT_SAFETY_ENDPOINT),
        }
