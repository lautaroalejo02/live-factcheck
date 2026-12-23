"""The before/after comparison from the evidence: the variant by rule, the (value, period)
candidates, conflicting periods, the baseline, the model's pick and the primary-domain
follow-up. Fake chat and search clients only: no vendor is called."""

import asyncio
import json

import pytest

from live_factcheck.providers.primary_source import PrimarySourceResolver, periods_in
from live_factcheck.providers.perplexity_search import render_snippets
from live_factcheck.providers.source_priority import SourcePolicy

from factclip.analyze import evidence_snippets, follow_up_missing_values
from factclip.cards import Card, CardsFile, ClipContext
from factclip.datapoints import (
    display_period,
    extract_candidates,
    fact_variant,
    missing_period,
    pairs_in,
    resolve_pair,
)
from factclip.render import RenderRefused, check_ready
from factclip.videocopy import parse_before_after, write_video_copy

MILEI = ("durante nuestra gestión no solo que no aumentó el desempleo, sino que además esto pasó en un contexto "
         "donde aumentó la cantidad de personas que buscan trabajo")
CONTEXT = ClipContext(speaker="Javier Milei", speaker_short="MILEI", date="2026-03-01", term_start="2023-12-10",
                      event="Apertura de sesiones")
INDEC_URL = "https://www.indec.gob.ar/uploads/informesdeprensa/mercado_trabajo_eph_3trim25.pdf"
CHEQUEADO_URL = "https://chequeado.com/ultimas-noticias/desempleo-milei/"
INFOBAE_URL = "https://www.infobae.com/economia/desempleo/"
AMBITO_URL = "https://www.ambito.com/economia/desocupacion/"


def evidence(*snippets: tuple[str, str, str]) -> str:
    """Rendered evidence, as the fact lane gives it: (title, url, snippet)."""

    return render_snippets({"results": [{"title": t, "url": u, "snippet": s} for t, u, s in snippets]}, SourcePolicy())


def milei_card(rendered: str, *, explanation: str = "Según el INDEC, la desocupación subió a 6,6 % en el tercer "
               "trimestre de 2025.", primary: dict | None = None, quote: str = MILEI) -> Card:
    return Card.model_validate({
        "id": "c1", "start_ms": 0, "end_ms": 9000, "quote": quote, "verdict": "refuted",
        "claim": "Durante la gestión de Javier Milei no aumentó el desempleo.", "explanation": explanation,
        "sources": [{"name": "Chequeado", "url": CHEQUEADO_URL}, {"name": "INDEC", "url": INDEC_URL}],
        "primary_source": primary if primary is not None else {"name": "INDEC", "program": "EPH",
                                                               "period": "tercer trimestre de 2025", "figure": "6,6%"},
        "evidence": [s.model_dump() for s in evidence_snippets(rendered)],
    })


def cards_with(card: Card) -> CardsFile:
    return CardsFile.model_validate({
        "video": {"width": 1280, "height": 720, "duration_ms": 20000},
        "cards": [card.model_dump()], "transcript": [], "context": CONTEXT.model_dump(),
    })


class FakeChat:
    name = "fake/model"

    def __init__(self, entry: dict) -> None:
        self.entry = entry
        self.requests: list[dict] = []
        self.system = ""

    async def complete(self, system: str, user: str) -> str:
        self.system = system
        self.requests.append(json.loads(user))
        return json.dumps({"hook_question": "", "headline": "No aumentó el desempleo",
                           "cards": [{"id": "c1", "explanation": "El desempleo subió a 6,6 %.", "topic": "Desempleo",
                                      **self.entry}]}, ensure_ascii=False)


# ---------------------------------------------------------------- periods and the variant


@pytest.mark.parametrize("text", ["3º trimestre de 2025", "tercer trimestre de 2025", "3er trim. 2025", "3T2025",
                                  "T3 2025", "3.er trim. 2025", "III trimestre 2025", "3° trimestre del 2025"])
def test_every_spelling_of_a_quarter_reads_as_the_same_period(text):
    assert periods_in(text)[0] == periods_in("tercer trimestre de 2025")[0]


def test_fourth_and_second_quarters_with_the_ordinal_sign_are_quarters_not_years():
    # The real run rejected "4º trim. 2023" as "less precise": the º folded to "o" and only the year was read.
    assert periods_in("4º trim. 2023")[0].quarter == 4 and periods_in("2.º trimestre 2024")[0].quarter == 2


def test_the_variant_is_decided_by_rule():
    assert fact_variant(milei_card("")) == "before_after"
    assert fact_variant(milei_card("", quote="La inflación de marzo fue del 3,7 por ciento.")) == "said_vs_data"
    assert fact_variant(milei_card("", quote="El desempleo bajó al seis por ciento este año.")) == "said_vs_data"
    assert fact_variant(milei_card("", quote="En 2024 se duplicó la pobreza en todo el país.")) == "before_after"
    card = milei_card("", quote="Somos el país con más energía de toda la región.")
    card.claim = "Argentina es el país con más energía de la región."
    assert fact_variant(card) == "single"


# ---------------------------------------------------------------- candidates


def test_values_pair_with_the_period_next_to_them_in_the_sentence():
    pairs = pairs_in("La desocupación pasó de 5,7% a 6,6% entre el 4º trimestre de 2023 y el de 2025 [2].")
    assert [(v, display_period(p)) for v, _, p, _, _ in pairs] == [(5.7, "4.º trim. 2023"), (6.6, "4.º trim. 2025")]
    pairs = pairs_in("En el 3T2025 la tasa de desocupación fue de 6,6%, frente a 5,7% un año antes.")
    assert [(v, display_period(p)) for v, _, p, _, _ in pairs] == [(6.6, "3.er trim. 2025")]  # "un año antes" is not a period
    assert pairs_in("La desocupación subió 0,9 puntos porcentuales en el tercer trimestre de 2025.") == []


def test_candidates_merge_across_snippets_and_carry_the_measure():
    rendered = evidence(
        ("Chequeado", CHEQUEADO_URL, "La desocupación fue de 5,7 % en el cuarto trimestre de 2023 y de 6,6 % en el "
                                     "tercer trimestre de 2025, según la EPH."),
        ("INDEC", INDEC_URL, "Tasa de desocupación, 3er trim. 2025: 6,6%. Tasa de actividad: 48,2%."),
    )
    candidates, conflicts = extract_candidates(milei_card(rendered))
    assert conflicts == []
    six = next(c for c in candidates if c.value == 6.6)
    assert six.measure == "desocupacion" and six.primary and set(six.snippets) >= {1, 2}
    assert all(c.value != 48.2 for c in candidates)  # no period next to it


# ---------------------------------------------------------------- conflicting periods


def conflicting(primary_period: str | None) -> str:
    snippets = [
        ("Chequeado", CHEQUEADO_URL, "La desocupación era de 5,7 % en el tercer trimestre de 2023 y llegó a 6,6 % en "
                                     "el tercer trimestre de 2025."),
        ("Infobae", INFOBAE_URL, "Al asumir, la desocupación era de 5,7% en el 4º trim. 2023."),
    ]
    if primary_period:
        snippets.append(("INDEC", INDEC_URL, f"Tasa de desocupación: 5,7% en el {primary_period}; 6,6% en el 3T2025."))
    return evidence(*snippets)


def test_a_value_dated_differently_prefers_the_primary_domain_and_needs_confirmation():
    card = milei_card(conflicting("cuarto trimestre de 2023"))
    candidates, conflicts = extract_candidates(card)
    assert len(conflicts) == 1 and display_period(conflicts[0].chosen) == "4.º trim. 2023"
    assert "primary source" in conflicts[0].reason
    cards = cards_with(card)
    report = asyncio.run(write_video_copy(cards, None))  # no model: the rules pick the pair
    ba = cards.cards[0].before_after
    assert ba is not None and ba.needs_confirmation and ba.method == "rules"
    assert (ba.before.period, ba.before.value, ba.after.period, ba.after.value) == ("4.º trim. 2023", 5.7, "3.er trim. 2025", 6.6)
    assert any("3.er trim. 2023" in alt and "4.º trim. 2023" in alt for alt in ba.alternatives)
    assert any("needs confirmation" in w for w in report.warnings)
    cards.cards[0].reviewed = True
    with pytest.raises(RenderRefused, match="needs confirmation"):
        check_ready(cards, draft=False)
    check_ready(cards, draft=True)  # a draft may show it
    cards.cards[0].before_after.needs_confirmation = False
    check_ready(cards, draft=False)


def test_without_the_primary_domain_the_period_stated_by_most_sources_wins():
    rendered = conflicting(None) + "\n" + evidence(
        ("Ámbito", AMBITO_URL, "La desocupación había sido de 5,7 % en el tercer trimestre de 2023."),
    ).replace("[1]", "[3]")
    card = milei_card(rendered)
    _, conflicts = extract_candidates(card)
    assert len(conflicts) == 1 and display_period(conflicts[0].chosen) == "3.er trim. 2023"
    assert "most sources (2)" in conflicts[0].reason


# ---------------------------------------------------------------- the baseline


BASELINE_EVIDENCE = evidence(
    ("INDEC", INDEC_URL, "Tasa de desocupación: 6,2% en el 2º trimestre de 2023; 5,7% en el cuarto trimestre de 2023; "
                         "7,6% en el primer trimestre de 2024."),
    ("Chequeado", CHEQUEADO_URL, "La desocupación llegó a 6,6 % en el tercer trimestre de 2025 y a 7,2 % en el "
                                 "primer trimestre de 2026."),
)


def test_a_term_claim_starts_at_the_last_period_at_or_before_the_term_start():
    result = resolve_pair(milei_card(BASELINE_EVIDENCE), CONTEXT)
    assert result.problem is None
    assert display_period(result.before.period) == "4.º trim. 2023"  # starts 1 Oct, before 10 Dec 2023
    assert display_period(result.after.period) == "3.er trim. 2025"  # Q1 2026 had not ended on 1 March 2026
    assert "term start (2023-12-10)" in result.baseline


def test_the_model_picks_ids_and_the_rules_keep_the_term_baseline():
    card = milei_card(BASELINE_EVIDENCE)
    ids = {display_period(c.period): c.id for c in extract_candidates(card)[0]}
    chat = FakeChat({"compare": {"said": 0, "data": 6.6, "unit": "%", "source": "INDEC"},
                     "before_after": {"before": ids["2.º trim. 2023"], "after": ids["3.er trim. 2025"], "label": "el desempleo"}})
    cards = cards_with(card)
    asyncio.run(write_video_copy(cards, chat))
    request = chat.requests[0]["tarjetas"][0]
    assert request["variante"] == "antes_despues"
    assert {c["periodo"] for c in request["candidatos"]} >= {"4.º trim. 2023", "3.er trim. 2025"}
    assert "solo ids" in chat.system
    card = cards.cards[0]
    assert card.fact_variant == "before_after" and card.compare is None
    assert card.before_after.before.period == "4.º trim. 2023" and card.before_after.method == "model"
    assert "compare ignored" in card.copy_note and "replaced by the term baseline" in card.copy_note
    assert "baseline 4.º trim. 2023" in card.copy_note


def test_a_legacy_value_reply_is_checked_against_the_period_of_that_same_value():
    card = milei_card(BASELINE_EVIDENCE)
    raw = {"before": {"period": "4º trim. 2023", "value": 5.7}, "after": {"period": "3er trim. 2025", "value": 6.6},
           "unit": "%", "label": "el desempleo", "source": "INDEC"}
    parsed, problem = parse_before_after(raw, card, CONTEXT)
    assert problem is None and parsed.before.period == "4.º trim. 2023"
    # The evidence attaches 5,7 to the fourth quarter; another period mentioned elsewhere does not back it.
    wrong = dict(raw, before={"period": "2º trim. 2023", "value": 5.7})
    parsed, problem = parse_before_after(wrong, card, CONTEXT)
    assert parsed is None and "gives 5.7 for 4.º trim. 2023" in problem


def test_without_a_valid_pair_the_single_fact_stays_and_the_note_says_why():
    rendered = evidence(("Chequeado", CHEQUEADO_URL, "La desocupación fue de 6,6 % en el tercer trimestre de 2025."))
    cards = cards_with(milei_card(rendered))
    asyncio.run(write_video_copy(cards, FakeChat({"before_after": None})))
    card = cards.cards[0]
    assert card.before_after is None and card.explanation == "El desempleo subió a 6,6 %."
    assert "before/after not possible" in card.copy_note and "fewer than two periods" in card.copy_note


def test_a_term_claim_without_a_value_by_the_term_start_falls_back():
    rendered = evidence(("Chequeado", CHEQUEADO_URL, "La desocupación fue de 7,6 % en el primer trimestre de 2024 y "
                                                     "de 6,6 % en el tercer trimestre de 2025."))
    result = resolve_pair(milei_card(rendered), CONTEXT)
    assert result.before is None and "term that began 2023-12-10" in result.problem


# ---------------------------------------------------------------- the follow-up search


class FakeSearch:
    def __init__(self, results):
        self.results = results
        self.calls = []

    async def search(self, query, *, domain_filter=None, timeout_s=None):
        self.calls.append((query, domain_filter))
        return {"results": self.results}


def test_a_missing_baseline_is_searched_once_on_the_primary_domain():
    rendered = evidence(("Chequeado", CHEQUEADO_URL, "La desocupación fue de 6,6 % en el tercer trimestre de 2025."))
    cards = cards_with(milei_card(rendered))
    wanted = missing_period(cards.cards[0], cards.context)
    assert wanted is not None and display_period(wanted[0]) == "4.º trim. 2023" and "cuarto trimestre de 2023" in wanted[1]
    search = FakeSearch([
        {"title": "Mercado de trabajo. EPH. Cuarto trimestre de 2023", "url": "https://www.indec.gob.ar/eph_4trim23.pdf",
         "snippet": "En el cuarto trimestre de 2023 la tasa de desocupación fue de 5,7%."},
        {"title": "Nota", "url": "https://www.lanacion.com.ar/x", "snippet": "5,7% en el cuarto trimestre de 2023"},
    ])
    warnings = asyncio.run(follow_up_missing_values(cards, PrimarySourceResolver(search=search)))
    assert warnings == [] and len(search.calls) == 1 and search.calls[0][1] == ["indec.gob.ar"]
    card = cards.cards[0]
    assert [s.origin for s in card.evidence] == ["verdict", "followup"]  # the off-domain result is not kept
    assert any("follow-up search" in note for note in card.primary_source.notes)
    result = resolve_pair(card, cards.context)
    assert display_period(result.before.period) == "4.º trim. 2023" and result.before.primary


def test_no_follow_up_when_both_values_are_there_or_no_producer_is_known():
    assert missing_period(milei_card(BASELINE_EVIDENCE), CONTEXT) is None
    rendered = evidence(("Chequeado", CHEQUEADO_URL, "La desocupación fue de 6,6 % en el tercer trimestre de 2025."))
    assert missing_period(milei_card(rendered, primary={"name": ""}), CONTEXT) is None
