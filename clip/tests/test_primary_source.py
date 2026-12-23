"""Primary source in the clip: the source line, the review, export, the copy rules, analyze's step.

Fake search and fake model only; no vendor is called.
"""

import asyncio
import json

from live_factcheck.providers.perplexity_search import render_snippets
from live_factcheck.providers.primary_source import PrimarySourceResolver
from live_factcheck.providers.source_priority import SourcePolicy

from factclip import editorial
from factclip.analyze import attach_primary_sources
from factclip.cards import CardsFile, advisories
from factclip.cli import print_primary_source
from factclip.export import caption, sources_text
from factclip.videocopy import check_explanation, copy_request, write_video_copy

CHEQUEADO_URL = "https://chequeado.com/el-explicador/desempleo-2025/"
INDEC_URL = "https://www.indec.gob.ar/uploads/informesdeprensa/mercado_trabajo_eph_3trim25.pdf"
EXPLANATION = "Según INDEC citado por Chequeado, la desocupación subió de 5,7% a 6,6% en el tercer trimestre de 2025 [1]."

VERIFIED = {
    "name": "INDEC", "document": "Mercado de trabajo. Tasas e indicadores socioeconómicos (EPH)", "program": "EPH",
    "period": "tercer trimestre de 2025", "period_short": "3er trim. 2025", "figure": "6,6%", "url": INDEC_URL,
    "verified": True, "method": "model", "searched": True,
}
VIA_ONLY = {**VERIFIED, "url": "", "verified": False, "document": "Encuesta Permanente de Hogares"}
CHEQUEADO = {"name": "Chequeado", "url": CHEQUEADO_URL, "title": "Desempleo: qué dicen los datos del INDEC"}


def cards_file(primary=None, intermediaries=None, **card) -> CardsFile:
    base = {
        "id": "c1", "reviewed": True, "start_ms": 1000, "end_ms": 4000, "speaker_id": "speaker_0",
        "quote": "Durante nuestra gestión no aumentó el desempleo.",
        "claim": "Durante la presidencia de Javier Milei no aumentó el desempleo.",
        "verdict": "refuted", "explanation": "Subió de 5,7% a 6,6% al 3er trim. 2025.",
        "pipeline_explanation": EXPLANATION,
        "sources": [CHEQUEADO, {"name": "infobae.com", "url": "https://www.infobae.com/economia/x/"}],
    }
    if primary is not None:
        base["primary_source"] = primary
    if intermediaries is not None:
        base["intermediaries"] = intermediaries
    base.update(card)
    return CardsFile.model_validate(
        {"video": {"width": 720, "height": 1280, "duration_ms": 20000}, "cards": [base],
         "transcript": [{"utterance_id": "t1", "start_ms": 1000, "end_ms": 4000, "text": base["quote"]}]}
    )


# ---------------------------------------------------------------- the source line


def test_source_line_names_the_primary_producer_with_program_and_period():
    card = cards_file(VERIFIED, [CHEQUEADO]).cards[0]
    assert editorial.credit(card) == "Fuente: INDEC (EPH, 3er trim. 2025)"
    assert len(editorial.credit(card)) <= editorial.CREDIT_MAX_CHARS


def test_an_unverified_primary_is_still_named_never_the_intermediary():
    card = cards_file(VIA_ONLY, [CHEQUEADO]).cards[0]
    assert editorial.credit(card) == "Fuente: INDEC (EPH, 3er trim. 2025)"
    assert "Chequeado" not in editorial.credit(card)


def test_only_an_intermediary_says_so_honestly():
    card = cards_file({"name": "", "method": "none"}, [CHEQUEADO]).cards[0]
    assert editorial.credit(card) == "Según Chequeado"
    assert editorial.credit(cards_file({"name": ""}, [CHEQUEADO], period="junio 2026").cards[0]) == "Según Chequeado · junio 2026"


def test_details_shrink_to_fit_and_a_reviewer_period_wins():
    long_name = {**VERIFIED, "name": "Oficina de Presupuesto Congreso", "program": "Informe de ejecución"}
    line = editorial.credit(cards_file(long_name, [CHEQUEADO]).cards[0])
    assert len(line) <= editorial.CREDIT_MAX_CHARS and line.startswith("Fuente: Oficina de Presupuesto Congreso")
    assert editorial.credit(cards_file(VERIFIED, [CHEQUEADO], period="sep. 2025").cards[0]) == "Fuente: INDEC (EPH, sep. 2025)"
    no_details = {**VERIFIED, "program": "", "period_short": ""}
    assert editorial.credit(cards_file(no_details, [CHEQUEADO]).cards[0]) == "Fuente: INDEC"


def test_a_file_without_the_step_keeps_the_old_line():
    assert editorial.credit(cards_file().cards[0]) == "Fuente: Chequeado"


def test_compare_may_name_the_primary_producer():
    compare = {"said": 5.7, "data": 6.6, "unit": "%", "source": "INDEC"}
    card = cards_file(VERIFIED, [CHEQUEADO], compare=compare).cards[0]
    assert editorial.compare_source_ok(card) and editorial.pair(card) is not None
    assert editorial.credit(card).startswith("Fuente: INDEC")


# ---------------------------------------------------------------- review


def test_review_flags_unverified_attributions(capsys):
    notes = advisories(cards_file(VIA_ONLY, [CHEQUEADO]))
    assert any("UNVERIFIED attribution to INDEC: cited via Chequeado only" in note for note in notes)
    link_only = {**VIA_ONLY, "url": "https://www.indec.gob.ar/eph"}
    assert any("its page matches the period" in note for note in advisories(cards_file(link_only, [CHEQUEADO])))
    assert not any("UNVERIFIED" in note for note in advisories(cards_file(VERIFIED, [CHEQUEADO])))
    late = {**VERIFIED, "date": "2025-12-18", "after_statement": True}
    assert any("after the statement" in note for note in advisories(cards_file(late, [CHEQUEADO])))

    print_primary_source(cards_file(VIA_ONLY, [CHEQUEADO]).cards[0])
    out = capsys.readouterr().out
    assert "primary:     INDEC  UNVERIFIED (cited via the intermediary only)" in out
    assert "document:    Encuesta Permanente de Hogares" in out
    assert "primary url: (none found; never invented)" in out
    assert f"via:         Chequeado  {CHEQUEADO_URL}" in out
    print_primary_source(cards_file(VERIFIED, [CHEQUEADO]).cards[0])
    out = capsys.readouterr().out
    assert "VERIFIED (figure found on the primary domain)" in out and f"primary url: {INDEC_URL}" in out


# ---------------------------------------------------------------- export


def test_sources_txt_lists_the_primary_document_first_then_the_intermediaries():
    text = sources_text(cards_file(VERIFIED, [CHEQUEADO]))
    lines = text.splitlines()
    assert lines[1] == f"• INDEC — Mercado de trabajo. Tasas e indicadores socioeconómicos (EPH) (tercer trimestre de 2025): {INDEC_URL}"
    assert lines[2] == f"  vía Chequeado — Desempleo: qué dicen los datos del INDEC: {CHEQUEADO_URL}"
    assert lines[3].startswith("• infobae.com")
    assert text.count(CHEQUEADO_URL) == 1


def test_sources_txt_says_when_the_primary_document_was_not_found():
    lines = sources_text(cards_file(VIA_ONLY, [CHEQUEADO])).splitlines()
    assert lines[1].startswith("• INDEC — Encuesta Permanente de Hogares (tercer trimestre de 2025) [documento original no encontrado")
    assert lines[2].startswith("  vía Chequeado")


def test_caption_names_the_primary_then_via():
    text = caption(cards_file(VERIFIED, [CHEQUEADO]), [])
    assert "Fuentes: INDEC (vía Chequeado), infobae.com." in text
    assert "Fuentes: Chequeado, infobae.com." in caption(cards_file(), [])


# ---------------------------------------------------------------- the copy rules


def test_copy_rejects_an_intermediary_as_the_origin_and_a_vaguer_period():
    card = cards_file(VERIFIED, [CHEQUEADO]).cards[0]
    assert "intermediary (Chequeado)" in check_explanation("Chequeado: subió a 6,6%.", card)
    assert "citado por" in check_explanation("Subió a 6,6%, citado por medios.", card)
    assert "less precise" in check_explanation("Subió de 5,7% a 6,6% en 2025.", card)
    assert check_explanation("Subió de 5,7% a 6,6% al 3er trim. 2025.", card) is None
    assert check_explanation("El INDEC midió 6,6%.", card) is None
    # Without a known producer nothing about attribution is enforced.
    assert check_explanation("Subió a 6,6% según Chequeado.", cards_file().cards[0]) is None


def test_copy_request_carries_the_producer_and_the_intermediaries():
    cards = cards_file(VERIFIED, [CHEQUEADO])
    payload = json.loads(copy_request(cards, "c1"))
    item = payload["tarjetas"][0]
    assert item["fuente_primaria"] == {
        "productor": "INDEC", "documento": VERIFIED["document"], "periodo": "tercer trimestre de 2025"
    }
    assert item["intermediarios"] == ["Chequeado"]


class FakeChat:
    name = "fake/model"

    def __init__(self, explanation: str) -> None:
        self.explanation = explanation

    async def complete(self, system, user):
        assert "fuente_primaria.productor" in system and "nunca solo" in system
        return json.dumps({"hook_question": "", "cards": [{"id": "c1", "explanation": self.explanation, "topic": "Desempleo"}]})


def test_the_year_alone_for_a_quarter_falls_back_with_a_note():
    cards = cards_file(VERIFIED, [CHEQUEADO])
    asyncio.run(write_video_copy(cards, FakeChat("Subió de 5,7% a 6,6% en 2025.")))
    assert "less precise" in cards.cards[0].copy_note
    cards = cards_file(VERIFIED, [CHEQUEADO])
    asyncio.run(write_video_copy(cards, FakeChat("Subió de 5,7% a 6,6% al 3er trim. 2025.")))
    assert cards.cards[0].explanation == "Subió de 5,7% a 6,6% al 3er trim. 2025."


# ---------------------------------------------------------------- analyze's step


class FakeSearch:
    def __init__(self, results):
        self.results = results
        self.calls = []

    async def search(self, query, *, domain_filter=None, timeout_s=None):
        self.calls.append((query, domain_filter))
        return {"results": self.results}


def test_attach_primary_sources_fills_both_fields_from_the_recorded_evidence():
    cards = cards_file(explanation=EXPLANATION)
    claim = cards.cards[0].claim
    evidence = render_snippets(
        {"results": [{"title": CHEQUEADO["title"], "url": CHEQUEADO_URL,
                      "snippet": "Según la EPH del INDEC, la desocupación fue de 6,6% en el tercer trimestre de 2025."}]},
        SourcePolicy(),
    )
    search = FakeSearch([{"title": VERIFIED["document"], "url": INDEC_URL,
                          "snippet": "Tercer trimestre de 2025: la tasa de desocupación fue de 6,6%."}])
    resolver = PrimarySourceResolver(search=search)  # no model: the rules
    warnings = asyncio.run(attach_primary_sources(cards, resolver, {claim: evidence}))
    card = cards.cards[0]
    assert warnings == []
    assert card.primary_source.name == "INDEC" and card.primary_source.verified and card.primary_source.url == INDEC_URL
    assert card.primary_source.method == "rules" and card.primary_source.program == "EPH"
    assert [s.name for s in card.intermediaries] == ["Chequeado"]
    assert search.calls[0][1] == ["indec.gob.ar"]
    assert editorial.credit(card) == "Fuente: INDEC (EPH, 3er trim. 2025)"


def test_a_failing_resolver_never_loses_the_card():
    class Broken:
        async def resolve(self, **kwargs):
            raise RuntimeError("boom")

    cards = cards_file()
    warnings = asyncio.run(attach_primary_sources(cards, Broken(), {}))
    assert cards.cards[0].primary_source is None and "primary-source step failed" in warnings[0]
