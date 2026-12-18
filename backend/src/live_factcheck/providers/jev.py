"""Jev 1.16 triage and evidence-judge skeletons.

HTTP: POST https://api.typesafe.ai/v1/systemone
Auth: Authorization: Bearer $TYPESAFE_API_KEY
Model pin: jev-1.16.0 (do not send the moving alias jev-latest).

Output tokens are free. Input is billed per million tokens. The introductory
rate through 2026-12-31 00:00 UTC is lower than the standard rate; confirm the
current figure on https://docs.typesafe.ai/models before budgeting.

This module builds and parses requests. The socket call is Track B.
"""

from live_factcheck.config import key_configured
from live_factcheck.providers.base import (
    FactCheckRequest,
    FactCheckResult,
    ProviderNotConfigured,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.decision import build_triage_questions, parse_triage_answers, triage_state
from live_factcheck.taxonomy import VERDICT_LABELS


class JevTriageProvider(TriageProvider):
    def __init__(self, api_key: str, model: str = "jev-1.16.0") -> None:
        self.api_key = api_key
        self.model = model

    def build_request(self, request: TriageRequest) -> dict[str, object]:
        return {
            "model": self.model,
            "state": triage_state(request),
            "questions": build_triage_questions(include_locate=False),
        }

    def parse_response(self, payload: dict[str, object]) -> TriageDecision:
        answers = payload.get("answers")
        if not isinstance(answers, dict):
            return TriageDecision.neutral()
        return parse_triage_answers(answers)

    async def triage(self, request: TriageRequest) -> TriageDecision:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("jev", "TYPESAFE_API_KEY")
        raise NotImplementedError("Jev HTTP transport is a Track B task. Use build_request and parse_response.")


def build_evidence_questions() -> dict[str, object]:
    return {
        "verdict": {
            "type": "choice",
            "instructions": (
                "Given only the retrieved snippets, what is the relationship of the claim "
                "to that evidence? Do not use outside knowledge."
            ),
            "criteria": {
                "supported": "The snippets entail the claim.",
                "refuted": "The snippets contradict the claim.",
                "misleading": "The snippets show the claim omits or distorts a material fact.",
                "uncertain": "The snippets are missing, off-topic, or not sufficient.",
            },
        }
    }


class JevEvidenceJudge:
    """Choice question over search snippets. Not a FactChecker by itself.

    Perplexity Fast returns documents; this judge labels them. Exa Decisions
    does both in one HTTP call, so that adapter does not use this class.
    """

    def __init__(self, api_key: str, model: str = "jev-1.16.0") -> None:
        self.api_key = api_key
        self.model = model

    def build_request(self, request: FactCheckRequest, snippets: str) -> dict[str, object]:
        return {
            "model": self.model,
            "state": f"Claim:\n{request.claim}\n\nSnippets:\n{snippets}",
            "questions": build_evidence_questions(),
        }

    def parse_response(self, payload: dict[str, object]) -> FactCheckResult:
        answers = payload.get("answers")
        verdict = "uncertain"
        confidence = 0.0
        if isinstance(answers, dict):
            block = answers.get("verdict")
            if isinstance(block, dict) and isinstance(block.get("choice"), str):
                choice = str(block["choice"])
                if choice in VERDICT_LABELS:
                    verdict = choice
                raw_confidence = block.get("confidence", 0.0)
                if isinstance(raw_confidence, (int, float)):
                    confidence = max(0.0, min(1.0, float(raw_confidence)))
        return FactCheckResult(
            verdict=verdict,  # type: ignore[arg-type]
            confidence=confidence,
            explanation="Fast evidence label from Jev. Escalate before showing a supported verdict.",
            escalated=False,
        )

    async def judge(self, request: FactCheckRequest, snippets: str) -> FactCheckResult:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("jev", "TYPESAFE_API_KEY")
        raise NotImplementedError("Jev evidence HTTP is a Track B task.")
