"""discover over saved Chequeado shapes: robots, budget, parsing, queue merge. No network."""

import json
from datetime import date
from pathlib import Path

import pytest

from factclip.discover import (
    ARCHIVES,
    NOTAS_URL,
    archive_links,
    classify_link,
    discover,
    item_from_post,
    parse_claimreview,
    parse_title,
    post_from_article,
)
from factclip.polite import USER_AGENT, BudgetExceeded, Disallowed, FetchError, PoliteClient, parse_robots, robots_allows
from factclip.queue import load_queue, map_rating, update_item

FIX = Path(__file__).parent / "fixtures" / "chequeado"
TODAY = date(2026, 12, 21)
ANA = "https://chequeado.com/ultimas-noticias/ana-perez-la-exportacion-de-trigo-crecio-40-en-2026/"
ARCHIVE_ONLY = "https://chequeado.com/ultimas-noticias/ana-perez-otra-frase-de-ejemplo/"


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


class FakeSite:
    """Serves the fixtures and records every request."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.pages = {
            "https://chequeado.com/robots.txt": fixture("robots.txt"),
            NOTAS_URL: fixture("nota.json"),
            ARCHIVES["frases"]: fixture("archive.html"),
            ANA: fixture("article.html"),
            ARCHIVE_ONLY: fixture("article.html").replace("900101", "900199"),
        }

    def __call__(self, url: str, headers: dict[str, str]) -> tuple[int, str]:
        self.requests.append((url, headers["User-Agent"]))
        if url in self.pages:
            return 200, self.pages[url]
        return 404, ""


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def client(tmp_path: Path, site: FakeSite, clock: Clock | None = None, **kwargs) -> PoliteClient:
    clock = clock or Clock()
    return PoliteClient("https://chequeado.com", tmp_path / "cache", transport=site, clock=clock.time, sleep=clock.sleep, **kwargs)


# --- robots and the polite client ----------------------------------------------------


def test_robots_rules_match_chequeado_file():
    groups = parse_robots(fixture("robots.txt"))
    assert robots_allows(groups, USER_AGENT, "/wp-json/wp/v2/nota")
    assert robots_allows(groups, USER_AGENT, "/ultimas-noticias/algo/")
    assert robots_allows(groups, USER_AGENT, "/tipo-de-chequeos/frases/")
    assert not robots_allows(groups, USER_AGENT, "/feed/")
    assert not robots_allows(groups, USER_AGENT, "/wp-json/wp/v2/nota?page=2")
    assert not robots_allows(groups, USER_AGENT, "/wp-admin/x")
    assert not robots_allows(groups, USER_AGENT, "/index.php")
    # A named group replaces the * group for that agent.
    assert robots_allows(groups, "UniversalFeedParser/6", "/feed/")
    assert not robots_allows(groups, "ChatGPT-User", "/wp-json/wp/v2/nota")


def test_client_refuses_query_strings_feed_and_other_hosts(tmp_path):
    site = FakeSite()
    c = client(tmp_path, site)
    for url in (NOTAS_URL + "?per_page=100", "https://chequeado.com/feed/", "https://example.com/x", "http://chequeado.com/x/"):
        with pytest.raises(Disallowed):
            c.get(url, ttl_s=60)
    assert [url for url, _ in site.requests] == ["https://chequeado.com/robots.txt"]


def test_client_waits_between_requests_caps_budget_and_uses_cache(tmp_path):
    site, clock = FakeSite(), Clock()
    c = client(tmp_path, site, clock, max_requests=3, min_interval_s=1.5)
    c.get(NOTAS_URL, ttl_s=60)
    c.get(ANA, ttl_s=60)
    assert clock.slept == [1.5, 1.5]
    assert all(agent == USER_AGENT for _, agent in site.requests)
    c.get(NOTAS_URL, ttl_s=60)  # cache hit: no request, no budget
    assert len(site.requests) == 3 and c.cache_hits == 1
    with pytest.raises(BudgetExceeded):
        c.get(ARCHIVES["frases"], ttl_s=60)
    assert len(site.requests) == 3


def test_interval_is_at_least_one_second(tmp_path):
    clock = Clock()
    c = client(tmp_path, FakeSite(), clock, min_interval_s=0.1)
    c.get(NOTAS_URL, ttl_s=60)
    assert clock.slept == [1.0]


def test_offline_uses_only_the_cache(tmp_path):
    site = FakeSite()
    client(tmp_path, site).get(NOTAS_URL, ttl_s=60)
    offline = client(tmp_path, FakeSite(), offline=True)
    assert offline.get(NOTAS_URL, ttl_s=0) == fixture("nota.json")
    with pytest.raises(FetchError):
        offline.get(ANA, ttl_s=60)


# --- parsing ------------------------------------------------------------------------


def test_titles():
    assert parse_title("Ana P&eacute;rez: &#8220;La exportaci&oacute;n creci&oacute; 40%&#8221;").speaker == "Ana Pérez"
    fake = parse_title("Es falso que Gómez dijo: “Me voy del país si pierdo”")
    assert (fake.speaker, fake.statement, fake.fabricated) == ("Gómez", "Me voy del país si pierdo", True)
    assert parse_title("Milei compartió un video en un supermercado: qué pasó").speaker == "Milei"
    assert parse_title("Cómo se calcula el índice").speaker == ""


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.youtube.com/embed/AbCdEfGhIjk?feature=oembed", ("https://www.youtube.com/watch?v=AbCdEfGhIjk", "video")),
        ("https://youtu.be/AbCdEfGhIjk", ("https://www.youtube.com/watch?v=AbCdEfGhIjk", "video")),
        ("https://www.youtube.com/watch?v=AbCdEfGhIjk&amp;t=30", ("https://www.youtube.com/watch?v=AbCdEfGhIjk", "video")),
        ("https://www.youtube.com/shorts/AbCdEfGhIjk", ("https://www.youtube.com/watch?v=AbCdEfGhIjk", "video")),
        ("https://twitter.com/AnaPerezOk/status/123?s=20", ("https://x.com/AnaPerezOk/status/123", "post")),
        ("https://www.tiktok.com/@alguien/video/7300000000000000000", ("https://www.tiktok.com/@alguien/video/7300000000000000000", "video")),
        ("https://www.instagram.com/reel/DfpWlsKox9k/", ("https://www.instagram.com/reel/DfpWlsKox9k/", "video")),
        ("https://www.instagram.com/p/Abc123/", ("https://www.instagram.com/p/Abc123/", "post")),
    ],
)
def test_classify_video_links(url, expected):
    link = classify_link(url)
    assert link is not None and (link.url, link.kind) == expected


@pytest.mark.parametrize(
    "url",
    ["https://www.youtube.com/c/Chequeado", "https://x.com/chequeado/status/1", "https://www.tiktok.com/@chequeado",
     "https://www.instagram.com/chequeado", "https://example.com/video.mp4"],
)
def test_own_accounts_and_non_video_links_are_ignored(url):
    assert classify_link(url) is None


def test_claimreview():
    review = parse_claimreview(fixture("article.html"))
    assert review.claim == "La exportación de trigo creció 40% en 2026"
    assert review.author == "Ana Pérez"
    assert review.rating == "Exagerado"
    assert review.appearances == ["https://www.youtube.com/watch?v=ZyXwVuTsRqP"]
    assert parse_claimreview("<html></html>") is None


def test_statement_check_item():
    post = json.loads(fixture("nota.json"))[0]
    item = item_from_post(post, TODAY, parse_claimreview(fixture("article.html")))
    assert item.id == "chq-900101"
    assert item.speaker == "Ana Pérez"
    assert item.statement == "La exportación de trigo creció 40% en 2026"
    assert item.check_type == "frases"
    assert item.context == "La diputada Ana Pérez afirmó en una entrevista con Radio Ejemplo el 15 de diciembre"
    assert item.said_on == "2026-12-15"
    assert (item.rating_label, item.rating_verdict, item.rating_clean) == ("Exagerado", "misleading", False)
    assert any("does not map cleanly" in flag for flag in item.flags)
    assert [link.url for link in item.video_links] == [
        "https://x.com/AnaPerezOk/status/1999000000000000001",
        "https://www.youtube.com/watch?v=AbCdEfGhIjk",
        "https://www.youtube.com/watch?v=ZyXwVuTsRqP",
    ]
    assert item.video_links[-1].where == "claimreview"
    assert item.published_at == "2026-12-18T19:42:32+00:00"
    assert item.topics == ["ana-perez", "exportaciones"]
    assert any("Radio Ejemplo" in query for query in item.search_queries)
    assert item.search_links[0].url.startswith("https://www.youtube.com/results?search_query=")
    assert item.score >= 80


def test_fabricated_quote_is_flagged_and_ranked_low():
    post = json.loads(fixture("nota.json"))[1]
    item = item_from_post(post, TODAY)
    assert item.speaker == "Gómez" and item.statement == "Me voy del país si pierdo"
    assert item.rating_verdict == "refuted" and item.rating_clean
    assert any(flag.startswith("fabricated") for flag in item.flags)
    assert not item.video_links and item.search_links
    assert item.score < 50


def test_article_page_becomes_a_post():
    post = post_from_article(ANA, fixture("article.html"), "frases")
    assert post["id"] == "900101"
    assert post["title"]["rendered"] == "Ana Pérez: “La exportación de trigo creció 40% en 2026”"
    assert "calificaciones-exagerado" in post["class_list"] and "tipos-de-chequeos-frases" in post["class_list"]
    assert post["date_gmt"] == "2026-12-18T19:42:32"
    assert "chequeado" not in post["content"]["rendered"].lower()  # header and share footer are cut
    assert archive_links(fixture("archive.html")) == [ANA, ARCHIVE_ONLY]


@pytest.mark.parametrize(
    "label, verdict, clean",
    [("Falso", "refuted", True), ("Verdadero", "supported", True), ("Engañoso", "misleading", True),
     ("Exagerado", "misleading", False), ("Verdadero, pero...", "supported", False), ("Discutible", "uncertain", True),
     ("Apresurado", "uncertain", False), ("Insostenible", "uncertain", False), ("Inchequeable", None, False),
     ("verdadero-pero", "supported", False), ("Algo nuevo", None, False)],
)
def test_rating_map(label, verdict, clean):
    assert map_rating(label)[:2] == (verdict, clean)


# --- the command --------------------------------------------------------------------


def test_discover_writes_queue_within_budget_and_merges(tmp_path):
    site = FakeSite()
    queue_path = tmp_path / "q" / "queue.json"
    result = discover(queue_path, client(tmp_path, site), article_fetches=3, today=TODAY)
    urls = [url for url, _ in site.requests]
    assert urls[:3] == ["https://chequeado.com/robots.txt", NOTAS_URL, ARCHIVES["frases"]]
    assert len(urls) <= 6 and not any("?" in url for url in urls)
    assert set(urls[3:]) <= {ANA, ARCHIVE_ONLY, "https://chequeado.com/ultimas-noticias/es-falso-que-gomez-dijo-me-voy-del-pais/"}
    ids = [item.id for item in result.queue.items]
    assert "chq-900103" not in ids  # an explainer, not a check
    assert {"chq-900101", "chq-900102", "chq-900199"} <= set(ids)
    assert len(ids) == len(set(ids))
    assert result.queue.items[0].id == "chq-900101"  # best candidate first
    assert result.queue.items[0].status == "video_found"
    markdown = queue_path.with_suffix(".md").read_text(encoding="utf-8")
    assert "Ana Pérez" in markdown and "Exagerado (→ misleading ⚠ not a clean mapping)" in markdown

    # A person records the clip; a refresh keeps it.
    update_item(queue_path, "chq-900102", clip_path="/clips/gomez.mp4", status="clip_saved", notes="ok")
    again = discover(queue_path, client(tmp_path, FakeSite()), today=TODAY)
    item = again.queue.get("chq-900102")
    assert (item.clip_path, item.status, item.notes) == ("/clips/gomez.mp4", "clip_saved", "ok")
    assert again.added == 0
    reloaded = load_queue(queue_path)
    assert reloaded.get("chq-900102").clip_path == "/clips/gomez.mp4"


def test_discover_respects_a_tiny_budget(tmp_path):
    site = FakeSite()
    result = discover(tmp_path / "queue.json", client(tmp_path, site, max_requests=2), article_fetches=3, today=TODAY)
    assert len(site.requests) == 2
    assert any("archive" in note for note in result.notes)
    assert {item.id for item in result.queue.items} == {"chq-900101", "chq-900102"}


def test_unrated_roundup_does_not_guess_a_statement():
    post = {
        "id": 1, "link": "https://chequeado.com/ultimas-noticias/ronda/", "date_gmt": "2026-12-20T10:00:00",
        "title": {"rendered": "Chequeos a lo que dijeron dos ministros"},
        "content": {"rendered": "<p>Repasamos frases: “cumplidas” y otras.</p>"},
        "class_list": ["tipos-chequeos", "tipos-de-chequeos-frases"],
    }
    item = item_from_post(post, TODAY)
    assert item.statement == "" and item.rating_label == "" and item.rating_verdict is None
    assert any("roundup" in flag for flag in item.flags)
    assert any("no single rating" in reason for reason in item.score_reasons)
