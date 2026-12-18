"""Perplexity Decider v1.3 triage skeleton.

Decider speaks the same Choice / Noul / Score answers as Jev and adds `locate`,
which returns verbatim spans (`start`, `end`, `text`) with `state[start:end] == text`.
The HTTP path for the hosted Decisions API has moved between previews. Track B
confirms the current URL and auth header against Perplexity's docs before
sending traffic. The request body below matches the published v1.3 schema
(state + questions), which is also what the open weights expect.

Locate mixed with decision questions costs a second forward pass. The default
triage request includes one locate question so the quote guard receives a span.
"""

from live_factcheck.config import key_configured
from live_factcheck.providers.base import ProviderNotConfigured, TriageDecision, TriageProvider, TriageRequest
from live_factcheck.providers.decision import build_triage_questions, parse_triage_answers, triage_state


class DeciderTriageProvider(TriageProvider):
    def __init__(self, api_key: str, model: str = "pplx-decider-v1.3") -> None:
        self.api_key = api_key
        self.model = model

    def build_request(self, request: TriageRequest) -> dict[str, object]:
        return {
            "model": self.model,
            "state": triage_state(request),
            "questions": build_triage_questions(include_locate=True),
        }

    def parse_response(self, payload: dict[str, object]) -> TriageDecision:
        answers = payload.get("answers")
        if not isinstance(answers, dict):
            return TriageDecision.neutral()
        decision = parse_triage_answers(answers)
        if decision.claim_span and not decision.fallacies:
            return decision
        if decision.claim_span and decision.fallacies:
            updated = decision.fallacies[0].model_copy(update={"quote": decision.claim_span})
            return decision.model_copy(update={"fallacies": [updated, *decision.fallacies[1:]]})
        return decision

    async def triage(self, request: TriageRequest) -> TriageDecision:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("perplexity-decider", "PERPLEXITY_API_KEY")
        raise NotImplementedError(
            "Decider HTTP transport is a Track B task. Confirm the current Decisions URL, then POST build_request."
        )
