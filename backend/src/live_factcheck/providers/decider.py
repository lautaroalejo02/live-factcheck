"""Perplexity Decider v1.3: triage and evidence judge over the Decisions API.

Confirmed against https://docs.perplexity.ai/api-reference/decisions-post and
https://docs.perplexity.ai/docs/decisions/decisions.md (checked 2026-12-18):

POST {PERPLEXITY_BASE_URL}/v1/decisions  (default https://api.perplexity.ai/v1/decisions)
Auth: Authorization: Bearer $PERPLEXITY_API_KEY  (an x-api-key header is not read)
Body: {"model": "pplx-decider-v1.3", "state": "...", "questions": {name: {...}}}
      Unknown top-level fields are a 400. Question types: noul, choice, score,
      locate. Only v1.3 models (or the -latest aliases) serve locate.
Response: {"model", "answers": {name: answer}, "usage"}
      noul   -> {"type": "noul", "noul": p_yes}
      choice -> {"type": "choice", "choice", "confidence", "probabilities"}
      locate -> {"type": "locate", "spans": [{"start", "end", "text", "score"}]}
                start/end are Unicode character offsets into `state`, end
                exclusive; `spans` is [] when nothing matches.
Limits: 10 requests per second per organization.

Decider speaks the same Choice / Noul answers as Jev, so triage reuses
`build_triage_questions` and `parse_triage_answers`. Locate mixed with
decision questions costs a second forward pass; the default triage request
includes one locate question so the quote guard receives a span. A span whose
offsets do not satisfy `state[start:end] == text` keeps its text (the pipeline
still runs `quote_verbatim` on it) but loses its offsets.

`DeciderEvidenceJudge` asks the `verdict` Choice from `build_evidence_questions`
over Fast Search snippets, so the fact-check lane needs no TypeSafe key.
"""

import httpx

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
from live_factcheck.providers.http import EVIDENCE_TIMEOUT_S, TRIAGE_TIMEOUT_S, bearer, post_json
from live_factcheck.providers.jev import (
    EvidenceJudge,
    build_evidence_questions,
    evidence_state,
    parse_evidence_answers,
    require_answers,
)

DEFAULT_BASE_URL = "https://api.perplexity.ai"
DECISIONS_PATH = "/v1/decisions"


def decisions_url(base_url: str) -> str:
    return f"{base_url.rstrip('/')}{DECISIONS_PATH}"


class DeciderTriageProvider(TriageProvider):
    def __init__(
        self,
        api_key: str,
        model: str = "pplx-decider-v1.3",
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = TRIAGE_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = decisions_url(base_url)
        self.client = client
        self.timeout_s = timeout_s

    def build_request(self, request: TriageRequest) -> dict[str, object]:
        return {
            "model": self.model,
            "state": triage_state(request),
            "questions": build_triage_questions(include_locate=True),
        }

    def parse_response(self, payload: dict[str, object], state: str | None = None) -> TriageDecision:
        answers = payload.get("answers")
        if not isinstance(answers, dict):
            return TriageDecision.neutral()
        decision = parse_triage_answers(answers)
        if state is not None and decision.claim_span is not None:
            start, end = decision.claim_span_start, decision.claim_span_end
            if start is None or end is None or state[start:end] != decision.claim_span:
                decision = decision.model_copy(update={"claim_span_start": None, "claim_span_end": None})
        if decision.claim_span and not decision.fallacies:
            return decision
        if decision.claim_span and decision.fallacies:
            updated = decision.fallacies[0].model_copy(update={"quote": decision.claim_span})
            return decision.model_copy(update={"fallacies": [updated, *decision.fallacies[1:]]})
        return decision

    async def triage(self, request: TriageRequest) -> TriageDecision:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("perplexity-decider", "PERPLEXITY_API_KEY")
        body = self.build_request(request)
        payload = await post_json(
            "perplexity-decider",
            self.url,
            headers=bearer(self.api_key),
            body=body,
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        require_answers("perplexity-decider", payload)
        return self.parse_response(payload, state=str(body["state"]))


class DeciderEvidenceJudge(EvidenceJudge):
    """The `verdict` Choice over search snippets, answered by Decider."""

    def __init__(
        self,
        api_key: str,
        model: str = "pplx-decider-v1.3",
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = EVIDENCE_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = decisions_url(base_url)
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
            explanation=(
                "Veredicto preliminar según las fuentes encontradas. "
                "Todavía no pasó la revisión en profundidad."
            ),
        )

    async def judge(self, request: FactCheckRequest, snippets: str) -> FactCheckResult:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("perplexity-decider-evidence", "PERPLEXITY_API_KEY")
        payload = await post_json(
            "perplexity-decider-evidence",
            self.url,
            headers=bearer(self.api_key),
            body=self.build_request(request, snippets),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        require_answers("perplexity-decider-evidence", payload)
        return self.parse_response(payload)
