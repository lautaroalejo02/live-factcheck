"""Request bodies the adapters build for one fixed turn, claim and search result.

`test_statement_context.py` compares these with `http_fixtures/no_context_bodies.json`,
which was captured from the code before statement contexts existed. Only API that
predates the context is used here, so the same file can regenerate that fixture.
"""

from __future__ import annotations

from live_factcheck.providers.anthropic_text import build_escalation_body, build_extract_body, build_rewrite_body
from live_factcheck.providers.base import EscalationRequest, FactCheckRequest, FactCheckResult, RewriteRequest
from live_factcheck.providers.decider import DeciderEvidenceJudge
from live_factcheck.providers.jev import JevEvidenceJudge, build_evidence_questions, evidence_state
from live_factcheck.providers.openai_text import (
    build_openai_escalation_body,
    build_openai_extract_body,
    build_openai_rewrite_body,
)
from live_factcheck.providers.perplexity_chat import PerplexityEscalator, PerplexityRewriter
from live_factcheck.providers.perplexity_search import render_snippets
from live_factcheck.protocol import SourceLink

TURN = "Durante nuestra gestión aumentó la cantidad de personas que buscan trabajo."
WINDOW = f"[Orador] {TURN}"
CLAIM = "Durante la gestión de Ana Pérez aumentó la cantidad de personas que buscan trabajo."
SEARCH_PAYLOAD = {
    "results": [
        {"title": "EPH INDEC", "url": "https://www.indec.gob.ar/eph", "snippet": "Desocupación 7,6 %.", "date": "2024-05-01"},
        {"title": "Informe 2017", "url": "https://example.org/2017", "snippet": "Otra gestión.", "date": "2017-08-02"},
        {"title": "Sin fecha", "url": "https://example.org/x", "snippet": "Texto."},
    ]
}


def rewrite_request(**extra) -> RewriteRequest:
    return RewriteRequest(utterance_id="u1", text=TURN, window_text=WINDOW, max_claims=3, **extra)


def fact_request(**extra) -> FactCheckRequest:
    return FactCheckRequest(utterance_id="u1", claim=CLAIM, numerical_or_temporal=True, **extra)


def fast_result() -> FactCheckResult:
    return FactCheckResult(
        verdict="supported",
        confidence=0.62,
        explanation="Veredicto preliminar.",
        sources=[SourceLink(title="EPH INDEC", url="https://www.indec.gob.ar/eph")],
        evidence=render_snippets(SEARCH_PAYLOAD),
    )


def escalation_request(**extra) -> EscalationRequest:
    return EscalationRequest(utterance_id="u1", claim=CLAIM, fast=fast_result(), numerical_or_temporal=True, **extra)


def bodies(**context) -> dict[str, object]:
    """Every body for the fixed inputs. `context` goes to the requests that accept one."""

    rewrite, fact, escalation = rewrite_request(**context), fact_request(**context), escalation_request(**context)
    judge = DeciderEvidenceJudge("k", "m")
    jev = JevEvidenceJudge("k", "m")
    return {
        "anthropic_rewrite": build_rewrite_body(rewrite, "small"),
        "anthropic_extract": build_extract_body(rewrite, "small"),
        "anthropic_escalation": build_escalation_body(escalation, "big"),
        "openai_rewrite": build_openai_rewrite_body(rewrite, "small"),
        "openai_extract": build_openai_extract_body(rewrite, "small"),
        "openai_escalation": build_openai_escalation_body(escalation, "big"),
        "perplexity_extract": PerplexityRewriter("k", "perplexity/small").build_extract_body(rewrite),
        "perplexity_escalation": PerplexityEscalator("k", "perplexity/big").build_body(escalation),
        "evidence_state": evidence_state(fact, render_snippets(SEARCH_PAYLOAD)),
        "decider_evidence": judge.build_request(fact, render_snippets(SEARCH_PAYLOAD)),
        "jev_evidence": jev.build_request(fact, render_snippets(SEARCH_PAYLOAD)),
        "evidence_questions": build_evidence_questions(),
        "snippets": render_snippets(SEARCH_PAYLOAD),
    }
