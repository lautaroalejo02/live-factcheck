"""Jev 1.16 triage and evidence-judge transports (TypeSafe System One).

Confirmed against https://docs.typesafe.ai/api/system-one,
https://docs.typesafe.ai/models and https://docs.typesafe.ai/api/errors.md
(checked 2026-12-18):

HTTP: POST https://api.typesafe.ai/v1/systemone
Auth: Authorization: Bearer $TYPESAFE_API_KEY
Body: {"model", "state", "questions": {name: {"type": "noul"|"choice"|"score", ...}}}
Response: {"model", "answers": {name: {"type": "noul", "noul": p} |
          {"type": "choice", "choice", "confidence", "probabilities"}}, "usage"}
Errors: 400/422 carry {"detail": ...}; 401 bad key; 429 and 529 back off.
Model pin: jev-1.16.0 (do not send the moving alias jev-latest, which
currently points at jev-1.14.0).

Output tokens are free. Input is billed per million tokens. The introductory
rate through 2026-12-31 00:00 UTC is lower than the standard rate; confirm the
current figure on https://docs.typesafe.ai/models before budgeting.

Transport: `post_json` in `providers/http.py`. Timeouts, non-2xx statuses and
bodies that are not JSON objects become `ProviderUnavailable`. A body with no
`answers` object also becomes `ProviderUnavailable`, so a broken response never
reads as a confident neutral decision. The endpoint is a constructor argument
(`url`) in case TypeSafe moves it.

Jev is optional. The two-key setup (Perplexity + ElevenLabs) runs triage and
the evidence judge on Perplexity Decider instead (see `decider.py`).
"""

from abc import ABC, abstractmethod

import httpx

from live_factcheck.config import key_configured
from live_factcheck.providers.base import (
    FactCheckRequest,
    FactCheckResult,
    ProviderNotConfigured,
    ProviderUnavailable,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.decision import build_triage_questions, parse_triage_answers, triage_state
from live_factcheck.providers.http import EVIDENCE_TIMEOUT_S, TRIAGE_TIMEOUT_S, bearer, post_json
from live_factcheck.providers.prompts import PERIOD_JUDGE_NOTE, context_block
from live_factcheck.statement_context import StatementContext, usable
from live_factcheck.taxonomy import VERDICT_LABELS

JEV_URL = "https://api.typesafe.ai/v1/systemone"


def require_answers(provider: str, payload: dict[str, object]) -> dict[str, object]:
    answers = payload.get("answers")
    if not isinstance(answers, dict):
        raise ProviderUnavailable(provider, "response has no answers object")
    return answers


class JevTriageProvider(TriageProvider):
    def __init__(
        self,
        api_key: str,
        model: str = "jev-1.16.0",
        *,
        url: str = JEV_URL,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = TRIAGE_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = url
        self.client = client
        self.timeout_s = timeout_s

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
        payload = await post_json(
            "jev",
            self.url,
            headers=bearer(self.api_key),
            body=self.build_request(request),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        require_answers("jev", payload)
        return self.parse_response(payload)


def build_evidence_questions(context: StatementContext | None = None) -> dict[str, object]:
    """The `verdict` Choice. With a statement context it also carries the period rules."""

    instructions = (
        "Given only the retrieved snippets, what is the relationship of the claim "
        "to that evidence? Do not use outside knowledge."
    )
    uncertain = "The snippets are missing, off-topic, or not sufficient."
    if usable(context) is not None:
        instructions += PERIOD_JUDGE_NOTE
        uncertain = "The snippets are missing, off-topic, not sufficient, or cover another period or government."
    return {
        "verdict": {
            "type": "choice",
            "instructions": instructions,
            "criteria": {
                "supported": "The snippets entail the claim.",
                "refuted": "The snippets contradict the claim.",
                "misleading": "The snippets show the claim omits or distorts a material fact.",
                "uncertain": uncertain,
            },
        }
    }


def evidence_state(request: FactCheckRequest, snippets: str) -> str:
    state = f"Claim:\n{request.claim}\n\nSnippets:\n{snippets or '(no snippets returned)'}"
    context = usable(request.context)
    return state if context is None else f"{context_block(context)}\n\n{state}"


def parse_evidence_answers(payload: dict[str, object], *, explanation: str) -> FactCheckResult:
    """Read the `verdict` Choice. Unknown labels fall back to `uncertain`."""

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
        explanation=explanation,
        escalated=False,
    )


class EvidenceJudge(ABC):
    """Labels search snippets with the `verdict` Choice. Jev and Decider implement it."""

    @abstractmethod
    async def judge(self, request: FactCheckRequest, snippets: str) -> FactCheckResult:
        """Fast evidence label. The pipeline escalates before showing `supported`."""


class JevEvidenceJudge(EvidenceJudge):
    """Choice question over search snippets. Not a FactChecker by itself.

    Perplexity Fast returns documents; this judge labels them. The demo does
    not use a second search vendor.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "jev-1.16.0",
        *,
        url: str = JEV_URL,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = EVIDENCE_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = url
        self.client = client
        self.timeout_s = timeout_s

    def build_request(self, request: FactCheckRequest, snippets: str) -> dict[str, object]:
        return {
            "model": self.model,
            "state": evidence_state(request, snippets),
            "questions": build_evidence_questions(request.context),
        }

    def parse_response(self, payload: dict[str, object]) -> FactCheckResult:
        return parse_evidence_answers(
            payload,
            explanation="Veredicto preliminar según las fuentes encontradas. Todavía no pasó la revisión en profundidad.",
        )

    async def judge(self, request: FactCheckRequest, snippets: str) -> FactCheckResult:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("jev", "TYPESAFE_API_KEY")
        payload = await post_json(
            "jev-evidence",
            self.url,
            headers=bearer(self.api_key),
            body=self.build_request(request, snippets),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        require_answers("jev-evidence", payload)
        return self.parse_response(payload)
