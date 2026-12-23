"""Source priority for the fact-check lane. No network: MockTransport and fixtures only."""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from live_factcheck.config import Settings
from live_factcheck.providers.base import FactCheckRequest, FactCheckResult
from live_factcheck.providers.decider import DeciderEvidenceJudge
from live_factcheck.providers.factory import PerplexityFactChecker
from live_factcheck.providers.perplexity_search import (
    PerplexityFastSearch,
    build_fast_search_request,
    parse_search_results,
    render_snippets,
)
from live_factcheck.providers.prompts import SOURCE_PRIORITY_NOTE
from live_factcheck.providers.source_priority import (
    DEFAULT_PRIORITY_DOMAINS,
    MAX_DOMAIN_FILTER_ENTRIES,
    TIERS,
    PriorityDomain,
    SourcePolicy,
    host_matches,
    host_of,
    normalize_domain,
    parse_blocked_domains,
    parse_priority_domains,
)

FIXTURES = Path(__file__).parent / "http_fixtures"
KEY = "pplx-test-not-a-real-key-0000"
CLAIM = "La inflación anual está en el dos por ciento."


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _result(url: str, title: str = "t") -> dict[str, object]:
    return {"title": title, "url": url, "snippet": f"snippet {url}"}


# ------------------------------------------------------------ domain matching


@pytest.mark.parametrize(
    ("url", "tier"),
    [
        ("https://www.indec.gob.ar/indec/web/Nivel4", "official"),
        ("https://indec.gob.ar", "official"),
        ("HTTPS://WWW.INDEC.GOB.AR:443/X", "official"),
        ("https://datos.indec.gob.ar/x", "official"),
        ("indec.gob.ar/ipc", "official"),
        ("//www.bcra.gob.ar/pdfs", "official"),
        ("https://www.indec.gob.ar./x", "official"),
        ("https://www.argentina.gob.ar/economia/ipc", "official"),
        ("https://www.boletinoficial.gob.ar/detalleAviso/primera/1", "official"),
        ("https://data.worldbank.org/country/argentina", "international"),
        ("https://unstats.un.org/x", "international"),
        ("https://factual.afp.com/doc.afp.x", "fact_checker"),
        ("https://chequeado.com/x", "fact_checker"),
        ("https://www.lanacion.com.ar/economia/x", "media"),
        # The government's own communication is not official evidence.
        ("https://www.argentina.gob.ar/noticias/el-desempleo-bajo", "government_statement"),
        ("https://www.argentina.gob.ar/economia/noticias/x", "government_statement"),
        ("https://www.argentina.gob.ar/capital-humano/prensa/x", "government_statement"),
        ("https://www.casarosada.gob.ar/informacion/discursos/50000", "government_statement"),
        ("https://www.casarosada.gob.ar/", "government_statement"),
        ("https://www.economia.gob.ar/comunicados/x", "government_statement"),
        # Statistics and legal sources stay official, even on a press-like path.
        ("https://www.indec.gob.ar/indec/web/Institucional-Indec-Prensa", "official"),
        ("https://www.indec.gob.ar/prensa/x", "official"),
        ("https://www.bcra.gob.ar/Noticias/x.asp", "official"),
        ("https://www.boletinoficial.gob.ar/noticias/x", "official"),
        ("https://datos.gob.ar/dataset/x", "official"),
        ("https://www.infoleg.gob.ar/x", "official"),
        ("https://www.argentina.gob.ar/trabajo/estadisticas", "official"),
        # A press word in the query or fragment is not a path.
        ("https://www.argentina.gob.ar/economia?seccion=noticias", "official"),
        ("https://www.argentina.gob.ar/economia#noticias", "official"),
        ("https://www.argentina.gob.ar/noticiasfalsas/x", "official"),
        ("https://evil.test/noticias/argentina.gob.ar", None),
        # Look-alikes and tricks that must NOT match.
        ("https://notindec.gob.ar.example.com/x", None),
        ("https://indec.gob.ar.evil.test/x", None),
        ("https://evilindec.gob.ar/x", None),
        ("https://wwwindec.gob.ar/x", None),
        ("https://indec.gob.ar@evil.test/x", None),
        ("https://evil.test/indec.gob.ar", None),
        ("https://evil.test/?u=https://www.indec.gob.ar/", None),
        ("https://evil.test/#indec.gob.ar", None),
        ("https://www.afp.com/es/x", None),
        ("https://en.wikipedia.org/wiki/Argentina", None),
        ("https://gob.ar/x", None),
        ("", None),
        ("not a url at all", None),
        ("https://", None),
    ],
)
def test_tier_lookup_matches_hosts_not_substrings(url: str, tier: str | None) -> None:
    assert SourcePolicy().tier_of(url) == tier


def test_host_helpers() -> None:
    assert host_of("https://User:pw@WWW.Example.COM:8443/a?b#c") == "www.example.com"
    assert host_of("example.com/path//double") == "example.com"
    assert host_of("https://[::1]:80/x") == "::1"
    assert host_matches("a.b.example.com", "example.com")
    assert not host_matches("badexample.com", "example.com")
    assert not host_matches("example.com.evil.test", "example.com")
    assert normalize_domain("https://www.INDEC.gob.ar/x") == "indec.gob.ar"
    assert normalize_domain("indec.gob.ar:8080") == "indec.gob.ar"
    assert normalize_domain("indec") is None
    assert normalize_domain("exa mple.com") is None
    assert normalize_domain("") is None


def test_the_most_specific_listed_domain_wins() -> None:
    policy = SourcePolicy(
        [PriorityDomain("afp.com", "media"), PriorityDomain("factual.afp.com", "fact_checker")],
    )
    assert policy.tier_of("https://factual.afp.com/x") == "fact_checker"
    assert policy.tier_of("https://www.afp.com/x") == "media"


# ------------------------------------------------------------ the default list


def test_default_list_is_clean_and_grouped_by_tier() -> None:
    assert set(DEFAULT_PRIORITY_DOMAINS) <= set(TIERS)
    flat = [domain for domains in DEFAULT_PRIORITY_DOMAINS.values() for domain in domains]
    assert len(flat) == len(set(flat)), "a domain is listed twice"
    for domain in flat:
        assert normalize_domain(domain) == domain, domain
        assert domain.count(".") >= 1
    for required in ("indec.gob.ar", "bcra.gob.ar", "argentina.gob.ar", "boletinoficial.gob.ar", "datos.gob.ar"):
        assert required in DEFAULT_PRIORITY_DOMAINS["official"]
    for required in ("worldbank.org", "imf.org", "cepal.org", "oecd.org", "un.org"):
        assert required in DEFAULT_PRIORITY_DOMAINS["international"]
    assert {"chequeado.com", "factual.afp.com"} <= set(DEFAULT_PRIORITY_DOMAINS["fact_checker"])
    # Not a public suffix: that would make every provincial site "official".
    assert "gob.ar" not in flat


# ------------------------------------------------------------ settings parsing


def test_priority_override_replaces_defaults_and_keeps_known_tiers() -> None:
    entries, rejected = parse_priority_domains(
        "https://www.INDEC.gob.ar/x, mi-ong.org, ejemplo.org:media, otro.org:official ,\nindec.gob.ar, bad domain, x.org:nope"
    )
    assert [(e.domain, e.tier) for e in entries] == [
        ("indec.gob.ar", "official"),
        ("mi-ong.org", "priority"),
        ("ejemplo.org", "media"),
        ("otro.org", "official"),
    ]
    assert rejected == ["bad domain", "x.org:nope"]
    policy = SourcePolicy.from_settings(Settings(source_priority_domains="mi-ong.org"))
    assert policy.tier_of("https://www.mi-ong.org/x") == "priority"
    assert policy.tier_of("https://www.indec.gob.ar/x") is None


def test_empty_settings_use_the_curated_defaults() -> None:
    policy = SourcePolicy.from_settings(Settings())
    assert policy.tier_of("https://www.indec.gob.ar/") == "official"
    assert policy.blocked == ()
    assert Settings().source_priority_second_search is True
    assert Settings().source_priority_second_search_timeout_s == 1.0


def test_blocked_list_parsing_and_precedence() -> None:
    blocked, rejected = parse_blocked_domains("Spam.example.com, https://www.blog.example.org/x,spam.example.com, ???")
    assert blocked == ["spam.example.com", "blog.example.org"]
    assert rejected == ["???"]
    policy = SourcePolicy.from_settings(
        Settings(source_blocked_domains="indec.gob.ar, clarin.com"),
    )
    assert policy.is_blocked("https://www.indec.gob.ar/x")
    assert policy.is_blocked("https://tienda.clarin.com/x")
    assert not policy.is_blocked("https://notclarin.com/x")
    # Blocked wins over a priority entry.
    assert policy.tier_of("https://www.indec.gob.ar/x") is None
    assert "indec.gob.ar" not in policy.allowlist()
    assert "bcra.gob.ar" in policy.allowlist()


# ------------------------------------------------------------ ranking


def test_ranking_orders_by_tier_keeps_vendor_order_inside_a_tier() -> None:
    policy = SourcePolicy()
    ranked = policy.rank_results(
        [
            _result("https://blog-uno.example.com/a"),
            _result("https://www.infobae.com/a"),
            _result("https://chequeado.com/a"),
            _result("https://blog-dos.example.com/a"),
            _result("https://www.worldbank.org/a"),
            _result("https://www.bcra.gob.ar/a"),
            _result("https://www.indec.gob.ar/a"),
        ]
    )
    assert [item["url"] for item in ranked] == [
        "https://www.bcra.gob.ar/a",
        "https://www.indec.gob.ar/a",
        "https://www.worldbank.org/a",
        "https://chequeado.com/a",
        "https://www.infobae.com/a",
        "https://blog-uno.example.com/a",
        "https://blog-dos.example.com/a",
    ]


def test_ranking_drops_blocked_duplicate_and_malformed_results() -> None:
    policy = SourcePolicy(blocked=["spam.example.com"])
    ranked = policy.rank_results(
        [
            _result("https://spam.example.com/a"),
            _result("https://www.spam.example.com/b"),
            _result("https://www.indec.gob.ar/a"),
            _result("https://www.indec.gob.ar/a"),
            "not a dict",
            {"title": "no url"},
            _result("https://ok.example.com/a"),
        ]
    )
    # The item without a URL is kept (unlisted tier, vendor order); parse_search_results skips it later.
    assert [item.get("url") for item in ranked] == [
        "https://www.indec.gob.ar/a",
        None,
        "https://ok.example.com/a",
    ]
    assert policy.rank_results([_result("https://a.com/1"), _result("https://b.com/1")], limit=1) == [
        _result("https://a.com/1")
    ]


def test_authoritative_check_ignores_media_and_blocked() -> None:
    policy = SourcePolicy(blocked=["indec.gob.ar"])
    assert not policy.has_authoritative([_result("https://www.infobae.com/a"), _result("https://x.example.com/")])
    assert not policy.has_authoritative([_result("https://www.indec.gob.ar/a")])
    assert policy.has_authoritative([_result("https://chequeado.com/a")])
    assert not policy.has_authoritative([])


def test_allowlist_is_authoritative_tiers_best_first_and_capped() -> None:
    allow = SourcePolicy().allowlist()
    assert allow[0] == "indec.gob.ar"
    assert "chequeado.com" in allow and "lanacion.com.ar" not in allow
    assert allow.index("worldbank.org") > allow.index("csjn.gov.ar")
    many = SourcePolicy([PriorityDomain(f"d{i}.example.org", "official") for i in range(300)])
    assert len(many.allowlist()) == MAX_DOMAIN_FILTER_ENTRIES
    assert SourcePolicy(blocked=["a.org", "b.org"]).denylist() == ["-a.org", "-b.org"]


# ------------------------------------------------------------ request body


def test_search_request_body_has_the_domain_filter_only_when_given() -> None:
    plain = build_fast_search_request("q", country="ar")
    assert plain == {"query": "q", "search_type": "fast", "max_results": 5, "country": "AR", "max_tokens_per_page": 512}
    allow = build_fast_search_request("q", domain_filter=["indec.gob.ar", "bcra.gob.ar"])
    assert allow["search_domain_filter"] == ["indec.gob.ar", "bcra.gob.ar"]
    deny = build_fast_search_request("q", domain_filter=["-spam.example.com"])
    assert deny["search_domain_filter"] == ["-spam.example.com"]
    assert "search_domain_filter" not in build_fast_search_request("q", domain_filter=[])
    huge = build_fast_search_request("q", domain_filter=[f"d{i}.org" for i in range(250)])
    assert len(huge["search_domain_filter"]) == 200  # type: ignore[arg-type]


# ------------------------------------------------------------ judge input


def test_snippets_tag_official_sources_and_add_the_note_once() -> None:
    policy = SourcePolicy()
    payload = {
        "results": [
            _result("https://www.indec.gob.ar/a", "INDEC"),
            _result("https://www.worldbank.org/a", "BM"),
            _result("https://chequeado.com/a", "Chequeado"),
            _result("https://www.infobae.com/a", "Infobae"),
        ]
    }
    text = render_snippets(payload, policy)
    assert text.startswith(SOURCE_PRIORITY_NOTE)
    assert text.count(SOURCE_PRIORITY_NOTE) == 1
    assert "[1] FUENTE OFICIAL · INDEC (https://www.indec.gob.ar/a)" in text
    assert "[2] ORGANISMO INTERNACIONAL · BM" in text
    assert "[3] VERIFICADOR · Chequeado" in text
    assert "[4] Infobae (https://www.infobae.com/a)" in text
    assert "COMUNICACIÓN DEL GOBIERNO" in SOURCE_PRIORITY_NOTE and "no es evidencia independiente" in SOURCE_PRIORITY_NOTE
    untagged = render_snippets({"results": [_result("https://www.infobae.com/a", "Infobae")]}, policy)
    assert SOURCE_PRIORITY_NOTE not in untagged and "FUENTE OFICIAL" not in untagged
    assert render_snippets(payload) == render_snippets(payload, None)
    assert "FUENTE OFICIAL" not in render_snippets(payload)


# ------------------------------------------------------------ fact checker flows


Responder = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


class Wire:
    """Records requests; answers /search from a queue and /v1/decisions from the fixture."""

    def __init__(self, *searches: Responder) -> None:
        self.searches = list(searches)
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/search":
            responder = self.searches.pop(0)
            result = responder(request)
            return await result if asyncio.iscoroutine(result) else result  # type: ignore[return-value]
        return httpx.Response(200, json=_fixture("decider_evidence.json"))

    def body(self, index: int) -> dict[str, Any]:
        return json.loads(self.requests[index].content)

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


def _json(name: str) -> Responder:
    return lambda request: httpx.Response(200, json=_fixture(name))


def _check(wire: Wire, settings: Settings | None = None) -> FactCheckResult:
    settings = settings or Settings(perplexity_api_key=KEY)

    async def run() -> FactCheckResult:
        async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as client:
            checker = PerplexityFactChecker(
                settings,
                search=PerplexityFastSearch(KEY, client=client),
                judge=DeciderEvidenceJudge(KEY, client=client),
            )
            return await checker.check(FactCheckRequest(utterance_id="u", claim=CLAIM, numerical_or_temporal=True))

    return asyncio.run(run())


def test_no_second_search_when_the_first_has_an_official_source() -> None:
    wire = Wire(_json("perplexity_search_fast.json"))
    result = _check(wire)
    assert wire.paths == ["/search", "/v1/decisions"]
    assert "search_domain_filter" not in wire.body(0)
    judge_body = wire.body(1)
    assert set(judge_body) == {"model", "state", "questions"}
    assert set(judge_body["questions"]) == {"verdict"}
    assert "FUENTE OFICIAL · Índice de precios" in judge_body["state"]
    assert SOURCE_PRIORITY_NOTE in judge_body["state"]
    assert result.sources[0].url == "https://www.indec.gob.ar/indec/web/Nivel4-Tema-3-5-31"


def test_official_source_is_listed_first_even_when_the_vendor_ranked_it_last() -> None:
    payload = _fixture("perplexity_search_fast.json")
    payload["results"] = [payload["results"][1], payload["results"][0]]
    result = _check(Wire(lambda request: httpx.Response(200, json=payload)))
    assert [source.url for source in result.sources] == [
        "https://www.indec.gob.ar/indec/web/Nivel4-Tema-3-5-31",
        "https://www.example-news.com.ar/economia/inflacion-noviembre-2026",
    ]
    assert result.evidence.index("FUENTE OFICIAL") < result.evidence.index("example-news")


def test_second_search_runs_when_no_authoritative_source_and_merges_ranked() -> None:
    wire = Wire(_json("perplexity_search_news_only.json"), _json("perplexity_search_priority_only.json"))
    result = _check(wire)
    assert wire.paths == ["/search", "/search", "/v1/decisions"]
    assert "search_domain_filter" not in wire.body(0)
    second = wire.body(1)
    assert second["query"] == CLAIM
    allow = second["search_domain_filter"]
    assert allow[0] == "indec.gob.ar" and "chequeado.com" in allow
    assert not any(entry.startswith("-") for entry in allow)
    assert "lanacion.com.ar" not in allow
    urls = [source.url for source in result.sources]
    assert urls[:2] == [
        "https://www.indec.gob.ar/indec/web/Nivel4-Tema-3-5-31",
        "https://chequeado.com/el-explicador/inflacion-interanual/",
    ]
    assert urls[2] == "https://www.infobae.com/economia/2026/12/12/inflacion-noviembre/"
    assert len(urls) == 5
    assert "FUENTE OFICIAL" in wire.body(2)["state"]


def test_the_merged_list_is_capped_at_max_results() -> None:
    wire = Wire(_json("perplexity_search_news_only.json"), _json("perplexity_search_priority_only.json"))

    async def run() -> FactCheckResult:
        async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as client:
            checker = PerplexityFactChecker(
                Settings(perplexity_api_key=KEY),
                search=PerplexityFastSearch(KEY, client=client, max_results=3),
                judge=DeciderEvidenceJudge(KEY, client=client),
            )
            return await checker.check(FactCheckRequest(utterance_id="u", claim=CLAIM, numerical_or_temporal=True))

    result = asyncio.run(run())
    assert len(result.sources) == 3
    assert result.sources[0].url.startswith("https://www.indec.gob.ar")


def test_second_search_is_off_when_the_setting_is_off() -> None:
    wire = Wire(_json("perplexity_search_news_only.json"))
    result = _check(wire, Settings(perplexity_api_key=KEY, source_priority_second_search=False))
    assert wire.paths == ["/search", "/v1/decisions"]
    assert len(result.sources) == 3


def test_media_only_results_still_trigger_the_second_search() -> None:
    payload = {"results": [_result("https://www.infobae.com/a"), _result("https://www.clarin.com/b")]}
    wire = Wire(lambda request: httpx.Response(200, json=payload), _json("perplexity_search_priority_only.json"))
    _check(wire)
    assert wire.paths == ["/search", "/search", "/v1/decisions"]


def test_an_empty_first_search_triggers_the_second_one() -> None:
    wire = Wire(lambda request: httpx.Response(200, json={"results": []}), _json("perplexity_search_priority_only.json"))
    result = _check(wire)
    assert wire.paths == ["/search", "/search", "/v1/decisions"]
    assert len(result.sources) == 2


def test_a_slow_second_search_is_cut_off_and_the_first_results_stand() -> None:
    async def hang(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200, json=_fixture("perplexity_search_priority_only.json"))

    wire = Wire(_json("perplexity_search_news_only.json"), hang)
    settings = Settings(perplexity_api_key=KEY, source_priority_second_search_timeout_s=0.2)
    started = time.perf_counter()
    result = _check(wire, settings)
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0
    assert wire.paths == ["/search", "/search", "/v1/decisions"]
    assert [source.url for source in result.sources][0] == "https://www.infobae.com/economia/2026/12/12/inflacion-noviembre/"
    assert len(result.sources) == 3
    assert "FUENTE OFICIAL" not in wire.body(2)["state"]


def test_a_failing_second_search_does_not_fail_the_check() -> None:
    wire = Wire(_json("perplexity_search_news_only.json"), lambda request: httpx.Response(400, json={"error": "bad filter"}))
    result = _check(wire)
    assert wire.paths == ["/search", "/search", "/v1/decisions"]
    assert result.verdict == "refuted"
    assert len(result.sources) == 3


def test_a_second_search_that_finds_nothing_keeps_the_first_results() -> None:
    wire = Wire(_json("perplexity_search_news_only.json"), lambda request: httpx.Response(200, json={"results": []}))
    result = _check(wire)
    assert len(result.sources) == 3


def test_the_first_search_failing_still_raises() -> None:
    from live_factcheck.providers.base import ProviderUnavailable

    wire = Wire(lambda request: httpx.Response(500, json={"error": "down"}))
    with pytest.raises(ProviderUnavailable):
        _check(wire)


def test_blocked_domains_are_denied_in_the_request_and_dropped_from_the_results() -> None:
    payload = _fixture("perplexity_search_fast.json")
    wire = Wire(lambda request: httpx.Response(200, json=payload))
    settings = Settings(perplexity_api_key=KEY, source_blocked_domains="example-news.com.ar")
    result = _check(wire, settings)
    assert wire.body(0)["search_domain_filter"] == ["-example-news.com.ar"]
    assert [source.url for source in result.sources] == ["https://www.indec.gob.ar/indec/web/Nivel4-Tema-3-5-31"]
    assert "example-news" not in wire.body(1)["state"]
    assert "example-news" not in result.evidence


def test_a_blocked_official_domain_leaves_no_authoritative_result_and_searches_again() -> None:
    wire = Wire(_json("perplexity_search_fast.json"), _json("perplexity_search_priority_only.json"))
    settings = Settings(perplexity_api_key=KEY, source_blocked_domains="indec.gob.ar")
    result = _check(wire, settings)
    assert wire.paths == ["/search", "/search", "/v1/decisions"]
    assert "indec.gob.ar" not in wire.body(1)["search_domain_filter"]
    assert all("indec.gob.ar" not in source.url for source in result.sources)
    assert result.sources[0].url.startswith("https://chequeado.com")


def test_custom_priority_list_drives_ranking_and_the_second_search() -> None:
    wire = Wire(_json("perplexity_search_news_only.json"), _json("perplexity_search_priority_only.json"))
    settings = Settings(perplexity_api_key=KEY, source_priority_domains="chequeado.com")
    result = _check(wire, settings)
    assert wire.body(1)["search_domain_filter"] == ["chequeado.com"]
    assert result.sources[0].url.startswith("https://chequeado.com")
    state = wire.body(2)["state"]
    assert "FUENTE OFICIAL ·" not in state  # indec.gob.ar is no longer in the list
    assert "VERIFICADOR · Chequeado" in state


def test_parse_search_results_still_dedupes() -> None:
    sources = parse_search_results({"results": [_result("https://a.com/1"), _result("https://a.com/1")]})
    assert len(sources) == 1


# ------------------------------------------------------------ government statements


def test_government_press_ranks_below_fact_checkers_and_is_labelled_as_the_claimants_own() -> None:
    policy = SourcePolicy()
    press = "https://www.argentina.gob.ar/noticias/el-gobierno-celebra-la-baja-del-desempleo"
    results = [
        _result(press, "Argentina.gob.ar noticia"),
        _result("https://www.lanacion.com.ar/x", "La Nación"),
        _result("https://chequeado.com/x", "Chequeado"),
        _result("https://www.indec.gob.ar/eph", "INDEC"),
    ]
    ranked = [item["url"] for item in policy.rank_results(results)]
    assert ranked == [
        "https://www.indec.gob.ar/eph",
        "https://chequeado.com/x",
        press,
        "https://www.lanacion.com.ar/x",
    ]
    text = render_snippets({"results": [_result(press, "Noticia")]}, policy)
    assert text.startswith(SOURCE_PRIORITY_NOTE)
    assert "[1] COMUNICACIÓN DEL GOBIERNO · Noticia" in text
    assert "FUENTE OFICIAL ·" not in text


def test_a_press_release_alone_is_not_authoritative_and_is_not_in_the_allowlist() -> None:
    policy = SourcePolicy()
    assert not policy.has_authoritative([_result("https://www.casarosada.gob.ar/informacion/discursos/1")])
    assert not policy.has_authoritative([_result("https://www.argentina.gob.ar/noticias/x")])
    assert policy.has_authoritative([_result("https://www.argentina.gob.ar/economia/ipc")])
    assert "casarosada.gob.ar" not in policy.allowlist()
    assert "argentina.gob.ar" in policy.allowlist()


def test_operator_list_can_name_the_government_statement_tier() -> None:
    entries, rejected = parse_priority_domains("prensa.example.gob.ar:government_statement, casarosada.gob.ar")
    assert rejected == []
    assert [(e.domain, e.tier) for e in entries] == [
        ("prensa.example.gob.ar", "government_statement"),
        ("casarosada.gob.ar", "government_statement"),
    ]
