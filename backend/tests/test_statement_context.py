"""Statement context: who spoke and when reaches extraction, the evidence judge and escalation.

Without a context every request body is byte-for-byte what it was before the feature
(`http_fixtures/no_context_bodies.json`, captured from the earlier code). No network.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path

import context_cases as cases
import pytest

from live_factcheck.config import Settings
from live_factcheck.fixtures import FixtureUtterance
from live_factcheck.ledger import Ledger
from live_factcheck.pipeline import LaneServices, Pipeline
from live_factcheck.protocol import AlertCard
from live_factcheck.providers.anthropic_text import build_escalation_body, build_extract_body, build_rewrite_body
from live_factcheck.providers.base import (
    ClaimItem,
    ClaimRewriter,
    ContradictionJudge,
    ContradictionRequest,
    ContradictionResult,
    EscalationRequest,
    Escalator,
    FactChecker,
    FactCheckRequest,
    FactCheckResult,
    RewriteRequest,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.decider import DeciderEvidenceJudge
from live_factcheck.providers.embeddings import HashingEmbedder
from live_factcheck.providers.jev import JevEvidenceJudge, build_evidence_questions
from live_factcheck.providers.openai_text import build_openai_escalation_body, build_openai_extract_body
from live_factcheck.providers.perplexity_chat import PerplexityEscalator, PerplexityRewriter
from live_factcheck.providers.perplexity_search import render_snippets
from live_factcheck.providers.prompts import PERIOD_JUDGE_NOTE, PERIOD_NO_DATE_NOTE, PERIOD_RULES
from live_factcheck.statement_context import StatementContext, parse_statement_date

GOLDEN = json.loads((Path(__file__).parent / "http_fixtures" / "no_context_bodies.json").read_text(encoding="utf-8"))

CONTEXT = StatementContext(
    speaker="Javier Milei",
    role="presidente",
    date="2026-03-01",
    event="Apertura de sesiones 2026",
    country="Argentina",
    term_start="diciembre de 2023",
    note="Discurso ante la Asamblea Legislativa.",
)


def _canonical(value: object) -> object:
    return json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True))


# -- no context: nothing changes ------------------------------------------------------


@pytest.mark.parametrize("context", [None, StatementContext(), StatementContext(speaker="  ", note="")])
def test_no_context_leaves_every_request_body_as_it_was(context: StatementContext | None) -> None:
    assert _canonical(cases.bodies(context=context)) == GOLDEN


def test_no_context_default_matches_the_golden_bodies_too() -> None:
    assert _canonical(cases.bodies()) == GOLDEN


def test_snippets_without_a_statement_date_are_unchanged() -> None:
    assert render_snippets(cases.SEARCH_PAYLOAD) == GOLDEN["snippets"]
    assert "POSTERIOR" not in GOLDEN["snippets"]


# -- context reaches the prompts ------------------------------------------------------


def _user(body: dict[str, object]) -> str:
    messages = body["messages"]
    assert isinstance(messages, list)
    return str(messages[-1]["content"])  # type: ignore[index]


def _system(body: dict[str, object]) -> str:
    system = body.get("system")
    if isinstance(system, str):
        return system
    return str(body["messages"][0]["content"])  # type: ignore[index]


def test_extraction_prompt_carries_the_context_verbatim_and_the_resolution_rules() -> None:
    request = cases.rewrite_request(context=CONTEXT)
    for body in (
        build_extract_body(request, "small"),
        build_openai_extract_body(request, "small"),
        PerplexityRewriter("k", "perplexity/small").build_extract_body(request),
    ):
        user, system = _user(body), _system(body)
        for value in ("Javier Milei, presidente", "2026-03-01", "Apertura de sesiones 2026", "Argentina",
                      "diciembre de 2023", "Discurso ante la Asamblea Legislativa."):
            assert value in user
        assert "Durante nuestra gestión" in user  # the turn is still there
        assert "nuestra gestión" in system and "este gobierno" in system  # what to resolve
        assert "No inventes" in system and "iniciada en <inicio del mandato>" in system
        assert "Milei" not in system  # the example uses placeholders, never a real name
        assert "el hablante" in system  # only as something never to write
        assert "quote" in system and "fragmento textual" in system
    # The single-claim rewrite gets the context too.
    rewrite = build_rewrite_body(request, "small")
    assert "Javier Milei" in _user(rewrite) and "No inventes" in _system(rewrite)


def test_extraction_prompt_does_not_invent_a_term_start_the_context_lacks() -> None:
    partial = StatementContext(speaker="Javier Milei", role="presidente", date="2026-03-01")
    user = _user(build_extract_body(cases.rewrite_request(context=partial), "small"))
    assert "Inicio del mandato" not in user and "Ocasión" not in user and "País" not in user
    assert "Fecha de la declaración: 2026-03-01" in user


def test_judge_request_carries_the_statement_date_and_the_period_rule() -> None:
    fact = cases.fact_request(context=CONTEXT)
    snippets = render_snippets(cases.SEARCH_PAYLOAD)
    for judge in (DeciderEvidenceJudge("k", "m"), JevEvidenceJudge("k", "m")):
        body = judge.build_request(fact, snippets)
        state = str(body["state"])
        assert state.startswith("Contexto de la declaración")
        assert "Fecha de la declaración: 2026-03-01" in state and "Javier Milei, presidente" in state
        assert state.endswith(f"Snippets:\n{snippets}")
        question = body["questions"]["verdict"]  # type: ignore[index]
        assert question["instructions"].endswith(PERIOD_JUDGE_NOTE)
        assert "another period or government" in question["criteria"]["uncertain"]
    # The same question set without a context keeps its old text.
    assert _canonical(build_evidence_questions(None)) == GOLDEN["evidence_questions"]


def test_escalation_prompt_carries_the_date_and_the_period_rules() -> None:
    request = cases.escalation_request(context=CONTEXT)
    for body in (
        build_escalation_body(request, "big"),
        build_openai_escalation_body(request, "big"),
        PerplexityEscalator("k", "perplexity/big").build_body(request),
    ):
        system, user = _system(body), _user(body)
        assert PERIOD_RULES in system
        assert "uncertain" in system and "otro gobierno" in system and "contexto posterior" in system
        assert user.startswith("Contexto de la declaración")
        assert "Fecha de la declaración: 2026-03-01" in user
        assert "Claim:\n" in user and "Evidence snippets:" in user
    no_date = build_escalation_body(cases.escalation_request(context=StatementContext(speaker="Ana Pérez")), "big")
    assert PERIOD_NO_DATE_NOTE in _system(no_date)


def test_sources_dated_after_the_statement_are_tagged_and_undated_ones_are_left_alone() -> None:
    payload = {
        "results": [
            {"title": "Antes", "url": "https://a.example/1", "snippet": "x", "date": "2026-02-10"},
            {"title": "Después", "url": "https://a.example/2", "snippet": "y", "date": "2026-04-02T10:00:00Z"},
            {"title": "Sin fecha", "url": "https://a.example/3", "snippet": "z"},
        ]
    }
    text = render_snippets(payload, statement_date=date(2026, 3, 1))
    assert "[2026-02-10]" in text and "POSTERIOR A LA DECLARACIÓN" not in text.split("[2]")[0]
    assert "[2026-04-02T10:00:00Z · POSTERIOR A LA DECLARACIÓN]" in text
    assert text.count("POSTERIOR A LA DECLARACIÓN") == 1
    assert render_snippets(payload) == render_snippets(payload, statement_date=None)


def test_statement_dates_parse_from_iso_day_first_and_long_spanish() -> None:
    assert parse_statement_date("2026-03-01") == date(2026, 3, 1)
    assert parse_statement_date("1/3/2026") == date(2026, 3, 1)
    assert parse_statement_date("1 de marzo de 2026") == date(2026, 3, 1)
    assert parse_statement_date("2026-04-02T10:00:00Z") == date(2026, 4, 2)
    assert parse_statement_date("marzo de 2026") is None
    assert parse_statement_date("2026-13-40") is None
    assert parse_statement_date("") is None and parse_statement_date(None) is None


# -- the pipeline passes it on ---------------------------------------------------------


class _Triage(TriageProvider):
    async def triage(self, request: TriageRequest) -> TriageDecision:
        return TriageDecision(contains_verifiable_claim=True, numerical_or_temporal=True)


class _Recorder(ClaimRewriter, FactChecker, Escalator, ContradictionJudge):
    """One fake for every lane that records the requests it sees."""

    def __init__(self) -> None:
        self.rewrites: list[RewriteRequest] = []
        self.checks: list[FactCheckRequest] = []
        self.escalations: list[EscalationRequest] = []

    async def rewrite(self, request: RewriteRequest) -> str:
        raise AssertionError("the pipeline calls extract")

    async def extract(self, request: RewriteRequest) -> list[ClaimItem]:
        self.rewrites.append(request)
        return [ClaimItem(quote="aumentó la cantidad de personas", standalone_claim=cases.CLAIM)]

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        self.checks.append(request)
        return FactCheckResult(verdict="supported", confidence=0.62, explanation="rápido")

    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        self.escalations.append(request)
        return FactCheckResult(verdict="uncertain", confidence=0.8, explanation="Otro período.", escalated=True)

    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        return ContradictionResult(contradicts=False, confidence=0.0, explanation="")


def _turn() -> FixtureUtterance:
    return FixtureUtterance(
        kind="utterance",
        utterance_id="u1",
        speaker_id="speaker_0",
        speaker_label="Orador",
        start_ms=0,
        end_ms=5000,
        text=cases.TURN + " Sí, aumentó la cantidad de personas.",
    )


def _run(context: StatementContext | None, ledger: Ledger | None = None) -> tuple[_Recorder, list[AlertCard]]:
    recorder = _Recorder()
    services = LaneServices(_Triage(), recorder, recorder, recorder, HashingEmbedder(), recorder)
    pipeline = Pipeline(Settings(duckdb_path=":memory:"), ledger or Ledger(":memory:"), context=context)

    async def scenario() -> list[AlertCard]:
        messages = await pipeline.consume_utterance("s1", _turn(), services)
        return [m for m in messages if isinstance(m, AlertCard) and m.lane == "fact_check"]

    return recorder, asyncio.run(scenario())


def test_pipeline_gives_the_context_to_extraction_the_judge_and_escalation() -> None:
    recorder, cards = _run(CONTEXT)
    assert recorder.rewrites[0].context == CONTEXT
    assert recorder.checks[0].context == CONTEXT
    assert recorder.escalations[0].context == CONTEXT
    assert [c.verdict for c in cards] == ["uncertain"]


def test_pipeline_without_a_context_sends_none_and_treats_an_empty_one_the_same() -> None:
    for context in (None, StatementContext()):
        recorder, _ = _run(context)
        assert recorder.rewrites[0].context is None
        assert recorder.checks[0].context is None
        assert recorder.escalations[0].context is None


def test_cached_verdicts_are_kept_per_statement_date_and_unchanged_without_a_context() -> None:
    ledger = Ledger(":memory:")
    first, _ = _run(CONTEXT, ledger)
    again, _ = _run(CONTEXT, ledger)
    other_day, _ = _run(CONTEXT.model_copy(update={"date": "2027-03-01"}), ledger)
    assert len(first.checks) == 1 and len(again.checks) == 0  # same date: cache hit
    assert len(other_day.checks) == 1  # another date: checked again
    plain_a, _ = _run(None, Ledger(":memory:"))
    assert len(plain_a.checks) == 1
    from live_factcheck.normalize import normalize_claim

    assert ledger.get_cached(normalize_claim(cases.CLAIM)) is None  # the context-free key is untouched
