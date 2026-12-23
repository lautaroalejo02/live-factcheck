"""Primary-source resolution: identification, validation, the targeted search, the fallback.

Hand-written evidence modeled on a real run ("durante nuestra gestión no aumentó el
desempleo", answered by a Chequeado article quoting INDEC's EPH). Fake search and fake
model only: no vendor is called.
"""

import asyncio
import json
from datetime import date

from live_factcheck.config import Settings
from live_factcheck.protocol import SourceLink
from live_factcheck.providers.perplexity_search import render_snippets
from live_factcheck.providers.primary_source import (
    Period,
    PrimarySourceResolver,
    figure_in,
    identify_by_rules,
    parse_evidence,
    parse_period,
    period_matches,
    period_in,
    validate_identification,
)
from live_factcheck.providers.prompts import PRIMARY_SOURCE_SYSTEM
from live_factcheck.providers.source_priority import SourcePolicy
from live_factcheck.providers.text_completion import ChatCompletionsCompleter, completer_for

CHEQUEADO = {
    "title": "Desempleo: qué dicen los datos del INDEC",
    "url": "https://chequeado.com/el-explicador/desempleo-2025/",
    "snippet": (
        "Según la Encuesta Permanente de Hogares (EPH) del INDEC, la tasa de desocupación pasó de 5,7% en el "
        "tercer trimestre de 2024 a 6,6% en el tercer trimestre de 2025."
    ),
    "date": "2025-12-20",
}
INFOBAE = {
    "title": "Subió el desempleo",
    "url": "https://www.infobae.com/economia/2025/12/19/desempleo/",
    "snippet": "El desempleo llegó a 6,6%, informó el organismo estadístico.",
    "date": "2025-12-19",
}
BLOG = {"title": "Opinión", "url": "https://blog.example.com/x", "snippet": "El gobierno mintió sobre el empleo.", "date": ""}
INDEC_HIT = {
    "title": "Mercado de trabajo. Tasas e indicadores socioeconómicos (EPH). Tercer trimestre de 2025",
    "url": "https://www.indec.gob.ar/uploads/informesdeprensa/mercado_trabajo_eph_3trim25.pdf",
    "snippet": "En el tercer trimestre de 2025 la tasa de desocupación fue de 6,6%.",
    "date": "2025-12-18",
}
INDEC_PERIOD_ONLY = {
    "title": "Mercado de trabajo. Tasas e indicadores socioeconómicos (EPH)",
    "url": "https://www.indec.gob.ar/indec/web/Nivel4-Tema-4-31-58",
    "snippet": "Informe técnico del tercer trimestre de 2025. Ver documento completo.",
    "date": "2025-12-18",
}
EXPLANATION = "Según INDEC citado por Chequeado, la desocupación subió de 5,7% a 6,6% en el tercer trimestre de 2025 [1]."
CLAIM = "Durante la presidencia de Javier Milei no aumentó el desempleo."
POLICY = SourcePolicy()


def evidence(*results: dict) -> str:
    return render_snippets({"results": list(results)}, POLICY)


class FakeSearch:
    def __init__(self, results: list[dict] | None = None, error: Exception | None = None) -> None:
        self.results = results or []
        self.error = error
        self.calls: list[tuple[str, list[str]]] = []

    async def search(self, query, *, domain_filter=None, timeout_s=None):
        self.calls.append((query, list(domain_filter or [])))
        if self.error:
            raise self.error
        return {"results": self.results}


class FakeModel:
    name = "fake/model"

    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.calls: list[tuple[str, str]] = []

    async def complete(self, system, user):
        self.calls.append((system, user))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def resolve(resolver, ev, sources=(), statement=None):
    return asyncio.run(
        resolver.resolve(claim=CLAIM, explanation=EXPLANATION, evidence=ev, sources=sources, statement_date=statement)
    )


MODEL_OK = json.dumps(
    {
        "institution": "INDEC",
        "document": "Encuesta Permanente de Hogares",
        "period": "tercer trimestre de 2025",
        "figure": "6,6%",
    }
)


# ---------------------------------------------------------------- helpers


def test_parse_evidence_reads_back_rendered_snippets():
    items = parse_evidence(evidence(CHEQUEADO, INFOBAE), POLICY)
    assert [item.url for item in items] == [CHEQUEADO["url"], INFOBAE["url"]]
    assert items[0].title == CHEQUEADO["title"] and items[0].tier == "fact_checker"
    assert items[0].date == "2025-12-20" and "6,6%" in items[0].snippet
    assert items[1].tier == "media"


def test_figures_and_periods_compare_by_value_and_precision():
    assert figure_in("pasó a 6.6 %", "6,6%")
    assert not figure_in("pasó a 6,5%", "6,6%")
    assert not figure_in("en 2025", "2025")  # a year is not a figure
    assert parse_period("en el tercer trimestre de 2025") == Period(2025, quarter=3)
    assert parse_period("3er trim. 2025") == Period(2025, quarter=3)
    assert parse_period("T3 2025") == Period(2025, quarter=3)
    assert parse_period("junio de 2026") == Period(2026, month=6)
    assert parse_period("en 2025") == Period(2025)
    assert period_in("III trimestre 2025", Period(2025, quarter=3))
    assert not period_in("en 2025", Period(2025, quarter=3))
    assert Period(2025, quarter=3).short() == "3er trim. 2025"
    assert Period(2026, month=6).short() == "junio 2026"


def test_ordinal_signs_on_quarters_and_semesters_are_read():
    # "4º" folds to "4o": it used to fall through to the bare year.
    for text in ("4º trim. 2023", "4.º trimestre de 2023", "4° trimestre 2023", "4to trim. 2023", "cuarto trimestre del año 2023"):
        assert parse_period(text) == Period(2023, quarter=4), text
    assert parse_period("3.er trim. 2025") == Period(2025, quarter=3)
    assert parse_period("2.º sem. 2024") == Period(2024, semester=2)
    assert period_matches("pasó de 5,7% en el 4º trim. 2023 a 6,6%")[0][2] == Period(2023, quarter=4)


# ---------------------------------------------------------------- validation


def test_validation_keeps_only_values_written_in_the_evidence():
    items = parse_evidence(evidence(CHEQUEADO), POLICY)
    ident, notes = validate_identification(
        {"institution": "INDEC", "document": "Informe inventado sobre empleo", "period": "2025", "figure": "7,1%"}, items
    )
    assert ident is not None and ident.name == "INDEC"
    assert ident.figure == "" and ident.document == ""
    assert ident.period == Period(2025)  # "2025" is written in the snippet
    assert any("7,1%" in note for note in notes) and any("inventado" in note for note in notes)


def test_validation_rejects_an_intermediary_or_an_unmentioned_institution():
    items = parse_evidence(evidence(CHEQUEADO), POLICY)
    assert validate_identification({"institution": "Chequeado"}, items)[0] is None
    assert validate_identification({"institution": "Casa Rosada"}, items)[0] is None
    assert validate_identification({"institution": "BCRA", "figure": "6,6%"}, items)[0] is None
    assert validate_identification({"institution": ""}, items)[0] is None


def test_rules_find_the_attributed_institution_figure_and_period():
    items = parse_evidence(evidence(CHEQUEADO, INFOBAE), POLICY)
    ident = identify_by_rules(EXPLANATION, items)
    assert ident is not None and ident.name == "INDEC" and ident.method == "rules"
    assert ident.figure == "6,6%"  # "subió de 5,7% a 6,6%": where the change ended
    assert ident.period == Period(2025, quarter=3)


def test_rules_fall_back_to_the_best_official_result():
    items = parse_evidence(evidence(INDEC_HIT, BLOG), POLICY)
    ident = identify_by_rules("La desocupación fue 6,6%.", items)
    assert ident is not None and ident.name == "INDEC"
    assert identify_by_rules("El empleo cayó.", parse_evidence(evidence(BLOG), POLICY)) is None


# ---------------------------------------------------------------- resolution


def test_model_identification_plus_targeted_search_verifies_the_primary_document():
    search = FakeSearch([INDEC_HIT, INFOBAE])  # the filter may be ignored: off-domain results are dropped
    model = FakeModel(MODEL_OK)
    resolver = PrimarySourceResolver(search=search, completer=model, policy=POLICY)
    result = resolve(resolver, evidence(CHEQUEADO, INFOBAE, BLOG))
    assert model.calls and model.calls[0][0] == PRIMARY_SOURCE_SYSTEM
    assert search.calls == [("INDEC Encuesta Permanente de Hogares tercer trimestre de 2025 6,6%", ["indec.gob.ar"])]
    assert result.name == "INDEC" and result.method == "model" and result.searched
    assert result.verified and result.status == "verified"
    assert result.url == INDEC_HIT["url"] and result.document == INDEC_HIT["title"]
    assert result.period == "tercer trimestre de 2025" and result.period_short == "3er trim. 2025"
    assert result.figure == "6,6%" and result.program == "EPH"
    assert [link.url for link in result.cited_via] == [CHEQUEADO["url"], INFOBAE["url"]]


def test_a_primary_result_already_in_the_evidence_needs_no_search():
    search = FakeSearch([])
    resolver = PrimarySourceResolver(search=search, completer=FakeModel(MODEL_OK), policy=POLICY)
    result = resolve(resolver, evidence(INDEC_HIT, CHEQUEADO))
    assert result.verified and result.url == INDEC_HIT["url"]
    assert search.calls == []


def test_a_period_only_match_keeps_the_link_but_is_not_verified():
    resolver = PrimarySourceResolver(search=FakeSearch([INDEC_PERIOD_ONLY]), completer=FakeModel(MODEL_OK), policy=POLICY)
    result = resolve(resolver, evidence(CHEQUEADO))
    assert result.url == INDEC_PERIOD_ONLY["url"] and not result.verified
    assert result.status == "primary_link_unverified"
    assert any("does not show the figure" in note for note in result.notes)


def test_not_found_names_the_institution_via_the_intermediary_and_never_invents_a_url():
    unrelated = {**INDEC_HIT, "snippet": "Índice de precios al consumidor de mayo de 2024: 4,2%.", "title": "IPC mayo 2024"}
    for search in (FakeSearch([unrelated]), FakeSearch(error=TimeoutError()), None):
        resolver = PrimarySourceResolver(search=search, completer=FakeModel(MODEL_OK), policy=POLICY)
        result = resolve(resolver, evidence(CHEQUEADO, INFOBAE))
        assert result.name == "INDEC" and not result.verified and result.url == ""
        assert result.status == "cited_via_intermediary"
        assert result.document == "Encuesta Permanente de Hogares"  # copied from the snippet, not a found title
        assert result.cited_via[0].url == CHEQUEADO["url"]
        every_url = {link.url for link in result.cited_via} | ({result.url} if result.url else set())
        assert every_url <= {CHEQUEADO["url"], INFOBAE["url"]}


def test_a_search_result_off_the_primary_domain_or_a_press_page_is_never_the_primary():
    spoof = {**INDEC_HIT, "url": "https://indec.gob.ar.evil.test/eph.pdf"}
    press = {**INDEC_HIT, "url": "https://www.argentina.gob.ar/noticias/desempleo-66"}
    resolver = PrimarySourceResolver(search=FakeSearch([spoof, press]), completer=FakeModel(MODEL_OK), policy=POLICY)
    result = resolve(resolver, evidence(CHEQUEADO))
    assert result.url == "" and not result.verified


def test_a_bad_model_reply_falls_back_to_the_rules():
    for reply in ("no sé", json.dumps({"institution": "Chequeado"}), RuntimeError("HTTP 500")):
        resolver = PrimarySourceResolver(search=FakeSearch([INDEC_HIT]), completer=FakeModel(reply), policy=POLICY)
        result = resolve(resolver, evidence(CHEQUEADO))
        assert result.name == "INDEC" and result.method == "rules"
        assert result.notes and "rules used" in " ".join(result.notes)


def test_no_model_uses_rules_and_still_verifies():
    resolver = PrimarySourceResolver(search=FakeSearch([INDEC_HIT]), completer=None, policy=POLICY)
    result = resolve(resolver, evidence(CHEQUEADO))
    assert result.method == "rules" and result.name == "INDEC"
    assert result.url == INDEC_HIT["url"] and result.verified and result.searched


def test_rules_with_a_figure_the_primary_snippet_lacks_keep_the_link_unverified():
    resolver = PrimarySourceResolver(search=FakeSearch([INDEC_HIT]), completer=None, policy=POLICY)
    result = asyncio.run(
        resolver.resolve(claim=CLAIM, explanation="Según el INDEC, la desocupación fue de 5,7% en el tercer trimestre de 2025.", evidence=evidence(CHEQUEADO))
    )
    assert result.figure == "5,7%" and result.url == INDEC_HIT["url"] and not result.verified


def test_no_identifiable_producer_keeps_the_intermediary():
    resolver = PrimarySourceResolver(search=FakeSearch([INDEC_HIT]), completer=None, policy=POLICY)
    result = asyncio.run(resolver.resolve(claim=CLAIM, explanation="El empleo cayó según un blog.", evidence=evidence(BLOG)))
    assert result.name == "" and result.status == "none" and result.cited_via[0].url == BLOG["url"]


def test_titles_alone_are_enough_evidence_for_a_cached_or_mock_card():
    resolver = PrimarySourceResolver(policy=POLICY)
    sources = [SourceLink(title="INDEC: la desocupación fue 6,6% en el tercer trimestre de 2025", url=CHEQUEADO["url"])]
    result = asyncio.run(resolver.resolve(claim=CLAIM, explanation=EXPLANATION, sources=sources))
    assert result.name == "INDEC" and result.cited_via[0].url == CHEQUEADO["url"] and not result.url


def test_a_primary_page_newer_than_the_statement_is_flagged():
    resolver = PrimarySourceResolver(search=FakeSearch([INDEC_HIT]), completer=FakeModel(MODEL_OK), policy=POLICY)
    result = resolve(resolver, evidence(CHEQUEADO), statement=date(2025, 10, 1))
    assert result.verified and result.after_statement


def test_completer_turns_reasoning_off_on_perplexity_and_is_none_without_keys():
    assert completer_for(Settings()) is None
    completer = completer_for(Settings(chat_provider="perplexity", perplexity_api_key="k", escalation_model="m"), "small")
    assert isinstance(completer, ChatCompletionsCompleter) and completer.model == "small"
    body = completer.body("s", "u")
    assert body["reasoning_effort"] == "none" and body["max_tokens"] == 4096


def test_resolver_from_settings_without_keys_has_no_search_and_no_model():
    resolver = PrimarySourceResolver.from_settings(Settings())
    assert resolver.search is None and resolver.completer is None
    assert Settings().primary_source_resolution is False
