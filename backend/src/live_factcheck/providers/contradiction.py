"""Contradiction judge: one Decider Noul over two claims from the same speaker.

Same endpoint and body as the Decider triage adapter (see `decider.py` for the
docs it was checked against): POST {PERPLEXITY_BASE_URL}/v1/decisions with
exactly `model`, `state`, `questions`. Unknown top-level fields are a 400.

`state` carries both verbatim quotes and both standalone claims, earlier claim
first. The question text tells the model that a number that changed because it
refers to another period or date is not a contradiction, and neither is a
refinement, a different quantity, or a quoted third party. The card is still a
*possible* contradiction: the viewer sees both quotes and both timestamps.

`CONTRADICTION_PROVIDER=decider` selects it. `none` (the default) keeps the
judge that never alerts.
"""

from __future__ import annotations

from typing import Any

import httpx

from live_factcheck.config import key_configured
from live_factcheck.providers.base import (
    ContradictionJudge,
    ContradictionRequest,
    ContradictionResult,
    ProviderNotConfigured,
    ProviderUnavailable,
)
from live_factcheck.providers.decider import DEFAULT_BASE_URL, decisions_url
from live_factcheck.providers.http import bearer, post_json
from live_factcheck.providers.jev import require_answers
from live_factcheck.taxonomy import NOUL_YES

PROVIDER = "perplexity-decider-contradiction"
Q_CONTRADICTION = "contradiction"
# Two short claims; runs on the slow path after the fact card is out.
CONTRADICTION_TIMEOUT_S = 6.0

CONTRADICTION_INSTRUCTIONS = (
    "¿La afirmación nueva contradice la afirmación anterior del mismo orador? "
    "Contestá que sí solo si las dos no pueden ser ciertas a la vez: le asignan valores o hechos "
    "incompatibles a la misma cosa, en el mismo lugar y en el mismo período. "
    "Si un número cambió porque habla de otro año, mes, trimestre, gestión o fecha "
    "(por ejemplo, la inflación de 2023 y la de 2024, o la pobreza al asumir y la de hoy), "
    "eso es un cambio en el tiempo, no una contradicción. "
    "Tampoco es contradicción si una afirmación precisa, redondea o matiza a la otra, si hablan "
    "de magnitudes distintas (mensual contra anual, total contra per cápita), si cambia de tema, "
    "o si el orador cita lo que dijo otra persona. El voseo y el lunfardo no cambian el sentido."
)
CONTRADICTION_CRITERIA = {
    "true": (
        "Las dos afirmaciones no pueden ser ciertas a la vez: dicen cosas incompatibles sobre la "
        "misma magnitud o el mismo hecho, en el mismo período."
    ),
    "false": (
        "Pueden ser ciertas las dos: hablan de períodos o fechas distintas, de magnitudes distintas, "
        "una precisa o matiza a la otra, citan a otra persona, o no tienen relación."
    ),
}


def build_contradiction_questions() -> dict[str, object]:
    return {
        Q_CONTRADICTION: {
            "type": "noul",
            "instructions": CONTRADICTION_INSTRUCTIONS,
            "criteria": dict(CONTRADICTION_CRITERIA),
        }
    }


def contradiction_state(request: ContradictionRequest) -> str:
    when = f" (dicha el {request.prior_said_on})" if request.prior_said_on else " (dicha antes en esta sesión)"
    return (
        "Mismo orador. Dos afirmaciones en el orden en que las dijo.\n\n"
        f"Afirmación anterior{when}:\n"
        f"Cita textual: «{request.prior_quote}»\n"
        f"Afirmación autónoma: {request.prior_normalized_claim}\n\n"
        "Afirmación nueva:\n"
        f"Cita textual: «{request.new_quote}»\n"
        f"Afirmación autónoma: {request.new_claim}"
    )


def parse_contradiction_answers(payload: dict[str, Any]) -> ContradictionResult:
    answers = require_answers(PROVIDER, payload)
    answer = answers.get(Q_CONTRADICTION)
    value = answer.get("noul") if isinstance(answer, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProviderUnavailable(PROVIDER, "response has no contradiction answer")
    probability = max(0.0, min(1.0, float(value)))
    contradicts = probability >= NOUL_YES
    percent = round(probability * 100)
    if contradicts:
        explanation = (
            f"Decider le asigna un {percent} % de probabilidad a que esta afirmación contradiga "
            "lo que el mismo orador dijo antes."
        )
    else:
        explanation = f"Decider no ve una contradicción ({percent} % de probabilidad)."
    return ContradictionResult(contradicts=contradicts, confidence=probability, explanation=explanation)


class DeciderContradictionJudge(ContradictionJudge):
    def __init__(
        self,
        api_key: str,
        model: str = "pplx-decider-v1.3",
        *,
        base_url: str = DEFAULT_BASE_URL,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = CONTRADICTION_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = decisions_url(base_url)
        self.client = client
        self.timeout_s = timeout_s

    def build_request(self, request: ContradictionRequest) -> dict[str, object]:
        return {
            "model": self.model,
            "state": contradiction_state(request),
            "questions": build_contradiction_questions(),
        }

    def parse_response(self, payload: dict[str, Any]) -> ContradictionResult:
        return parse_contradiction_answers(payload)

    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured(PROVIDER, "PERPLEXITY_API_KEY")
        payload = await post_json(
            PROVIDER,
            self.url,
            headers=bearer(self.api_key),
            body=self.build_request(request),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        return self.parse_response(payload)
