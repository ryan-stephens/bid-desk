"""Prompt Shields on untrusted documents, called by our code (not by the model).

Why here: a Foundry guardrail only screens the output of tools Foundry runs itself. Our invitation
arrives through a function tool that our code executes, so the guardrail never sees it (Lesson 8).
We screen it ourselves with the Azure AI Content Safety Prompt Shields API and let a rule act on it.

The result goes into the run's facts, so the decision can be recomputed offline from a recording.
"""
import json
import logging
import urllib.error
import urllib.request

from .config import credential, settings

log = logging.getLogger(__name__)
API_VERSION = "2024-09-01"
CHUNK = 9000      # characters per document entry (the API caps the request size)
PER_CALL = 5      # the API takes up to five documents per call
TASK = "Triage this invitation to bid."  # fixed, trusted user prompt: only the documents are screened


def endpoint() -> str:
    if settings.content_safety_endpoint:
        return settings.content_safety_endpoint.rstrip("/")
    if settings.openai_endpoint:  # same AIServices account, Content Safety host name
        return settings.openai_endpoint.replace(".openai.azure.com", ".cognitiveservices.azure.com").rstrip("/")
    return ""


def _call(url: str, token: str, docs: list[str]) -> list[bool]:
    req = urllib.request.Request(url, method="POST", data=json.dumps({"userPrompt": TASK, "documents": docs}).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = json.load(r)
    return [bool(d.get("attackDetected")) for d in body.get("documentsAnalysis", [])]


def screen_document(text: str) -> dict:
    """{"checked": bool, "attack_detected": bool | None, "error": str | None}. Never raises."""
    ep = endpoint()
    if not ep:
        return {"checked": False, "attack_detected": None, "error": None}
    chunks = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
    try:
        token = credential().get_token("https://cognitiveservices.azure.com/.default").token
        url = f"{ep}/contentsafety/text:shieldPrompt?api-version={API_VERSION}"
        hits: list[bool] = []
        for i in range(0, len(chunks), PER_CALL):
            hits += _call(url, token, chunks[i:i + PER_CALL])
        return {"checked": True, "attack_detected": any(hits), "error": None}
    except Exception as e:  # an outage must not crash the run; the rule sends it to REVIEW instead
        msg = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
        log.warning("Prompt Shields check failed: %s", msg)
        return {"checked": False, "attack_detected": None, "error": msg}
