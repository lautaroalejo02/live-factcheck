"""`factclip discover`: a queue of video candidates from Chequeado's published checks.

Route (see clip/README.md, "Chequeado: what we read and under what terms"):

1. `https://chequeado.com/robots.txt` (cached a day). Obeyed by `PoliteClient`.
2. `https://chequeado.com/wp-json/wp/v2/nota`: the public WordPress REST collection
   of Chequeado's articles ("Notas"), newest ten, full content included. Requested
   without a query string, because robots.txt disallows `/*?*` and `/feed/` for
   generic agents. One request per run (cached 30 minutes).
3. `https://chequeado.com/tipo-de-chequeos/frases/`: the HTML archive of statement
   checks (cached 2 hours). Only its article links are used.
4. A few article pages (default 3 network fetches; cached copies are free), for the
   schema.org `ClaimReview` block (who said it, the claim, Chequeado's rating) and,
   for archive links the REST call did not return, the whole item.

Nothing else is fetched. YouTube, X and TikTok are never requested: the queue
carries links found in the article and ready-made search URLs for a person to open.
No video file is downloaded, ever.
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus, urlsplit

from factclip.polite import FetchError, PoliteClient
from factclip.queue import (
    RATING_LABELS,
    QueueFile,
    QueueItem,
    SearchLink,
    VideoLink,
    load_queue,
    map_rating,
    merge,
    rating_key,
    save_queue,
)

BASE_URL = "https://chequeado.com"
NOTAS_URL = f"{BASE_URL}/wp-json/wp/v2/nota"
NOTAS_TTL_S = 30 * 60
ARCHIVE_TTL_S = 2 * 3600
ARTICLE_TTL_S = 7 * 24 * 3600
ARCHIVES = {"frases": f"{BASE_URL}/tipo-de-chequeos/frases/", "viral": f"{BASE_URL}/tipo-de-chequeos/viral/"}

OPEN_QUOTES = "“«\""
CLOSE_QUOTES = "”»\""
QUOTE_RE = re.compile(r"[“«\"]([^“”«»\"]{8,600})[”»\"]")

MONTHS = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
    "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
DATE_RE = re.compile(r"\b(\d{1,2}) de (" + "|".join(MONTHS) + r")(?: de (\d{4}))?", re.IGNORECASE)

# Accounts that belong to Chequeado itself: a link to them is not the source video.
OWN_ACCOUNTS = ("chequeado",)


def clean_text(fragment: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return re.sub(r"\s+([,.;:!?])", r"\1", text)


def paragraphs(content_html: str) -> list[str]:
    found = [clean_text(match) for match in re.findall(r"<p[^>]*>(.*?)</p>", content_html, flags=re.S | re.I)]
    return [text for text in found if text]


# --- video links -------------------------------------------------------------------


def classify_link(url: str) -> VideoLink | None:
    try:
        parts = urlsplit(html.unescape(url).strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    path = parts.path
    lowered = path.lower()
    clean = f"https://{parts.hostname}{path}"
    if host in {"youtube.com", "youtube-nocookie.com"}:
        video_id = ""
        query = dict(pair.split("=", 1) for pair in parts.query.split("&") if "=" in pair)
        if lowered == "/watch" and query.get("v"):
            video_id = query["v"]
        else:
            match = re.match(r"/(?:embed|shorts|live)/([\w-]{6,})", path)
            video_id = match.group(1) if match else ""
        if not video_id:
            return None
        return VideoLink(url=f"https://www.youtube.com/watch?v={video_id}", platform="youtube", kind="video")
    if host == "youtu.be" and len(path) > 2:
        return VideoLink(url=f"https://www.youtube.com/watch?v={path.strip('/')}", platform="youtube", kind="video")
    if host in {"x.com", "twitter.com", "mobile.twitter.com"}:
        match = re.match(r"/([^/]+)/status/(\d+)", path)
        if not match or match.group(1).lower() in OWN_ACCOUNTS:
            return None
        return VideoLink(url=f"https://x.com/{match.group(1)}/status/{match.group(2)}", platform="x", kind="post")
    if host.endswith("tiktok.com"):
        if "/video/" in lowered or host == "vm.tiktok.com":
            return VideoLink(url=clean, platform="tiktok", kind="video")
        return None
    if host == "instagram.com":
        if re.match(r"/(reel|reels|tv)/", lowered):
            return VideoLink(url=clean, platform="instagram", kind="video")
        if lowered.startswith("/p/"):
            return VideoLink(url=clean, platform="instagram", kind="post")
        return None
    if host in {"facebook.com", "fb.watch"}:
        if host == "fb.watch" or "/videos/" in lowered or lowered.startswith("/watch") or lowered.startswith("/reel"):
            full = clean + (f"?{parts.query}" if lowered.startswith("/watch") and parts.query else "")
            return VideoLink(url=full, platform="facebook", kind="video")
        return None
    if host == "vimeo.com" and re.match(r"/\d+", path):
        return VideoLink(url=clean, platform="vimeo", kind="video")
    if (host.endswith(".gob.ar") or host.endswith(".gov.ar")) and re.search(r"video|discurso|transmision|sesion", lowered):
        return VideoLink(url=clean, platform="official", kind="post")
    return None


def video_links_in(content_html: str, where: str = "article") -> list[VideoLink]:
    urls = re.findall(r"(?:href|src|data-src|cite)=[\"']([^\"']+)[\"']", content_html, flags=re.I)
    urls += re.findall(r"https?://(?:www\.)?(?:youtu\.be|youtube\.com|x\.com|twitter\.com|tiktok\.com)/[^\s<\"']+", content_html)
    links: list[VideoLink] = []
    seen: set[str] = set()
    for url in urls:
        link = classify_link(url)
        if link and link.url not in seen:
            seen.add(link.url)
            links.append(link.model_copy(update={"where": where}))
    return links


# --- ClaimReview -------------------------------------------------------------------


@dataclass
class ClaimReview:
    claim: str = ""
    author: str = ""
    rating: str = ""
    appearances: list[str] | None = None


def _walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def parse_claimreview(page_html: str) -> ClaimReview | None:
    for block in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", page_html, flags=re.S | re.I):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for node in _walk(data):
            kind = node.get("@type")
            if kind == "ClaimReview" or (isinstance(kind, list) and "ClaimReview" in kind):
                item = node.get("itemReviewed") or {}
                author = item.get("author") or {}
                if isinstance(author, list):
                    author = author[0] if author else {}
                appearances = []
                for appearance in _as_list(item.get("appearance")) + _as_list(item.get("firstAppearance")):
                    url = appearance.get("url") if isinstance(appearance, dict) else appearance
                    if isinstance(url, str):
                        appearances.append(url)
                rating = node.get("reviewRating") or {}
                return ClaimReview(
                    claim=strip_quotes(clean_text(str(node.get("claimReviewed") or ""))),
                    author=clean_text(str(author.get("name") or "")) if isinstance(author, dict) else "",
                    rating=clean_text(str(rating.get("alternateName") or "")),
                    appearances=appearances,
                )
    return None


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


# --- article pages and archives ----------------------------------------------------


def archive_links(page_html: str) -> list[str]:
    """Article URLs in an archive page, in page order (newest first)."""

    links: list[str] = []
    for url in re.findall(r'href="(https://chequeado\.com/ultimas-noticias/[a-z0-9-]+/)"', page_html):
        if url not in links:
            links.append(url)
    return links


def post_from_article(url: str, page_html: str, check_type: str = "") -> dict:
    """The fields `item_from_post` reads, taken from an article page instead of the REST API."""

    post_id = re.search(r"postid-(\d+)", page_html) or re.search(r"\?p=(\d+)", page_html)
    title = re.search(r'<h1[^>]*class="[^"]*c-nota__title[^"]*"[^>]*>(.*?)</h1>', page_html, flags=re.S)
    if not title:
        title = re.search(r"<title>(.*?)</title>", page_html, flags=re.S)
    title_text = re.sub(r"\s*-\s*Chequeado\s*$", "", clean_text(title.group(1))) if title else url
    published = re.search(r'<meta[^>]+property="article:published_time"[^>]+content="([^"]+)"', page_html)
    rating = re.search(r"c-nota__featured-image--([a-z-]+)", page_html)
    start = page_html.find("c-nota__content-from-editor")
    end = page_html.find("c-nota__share-footer", start)
    body = page_html[page_html.find(">", start) + 1 : end] if start >= 0 and end > start else ""
    tags = re.findall(r'href="https://chequeado\.com/tag/([a-z0-9-]+)/"', page_html)
    classes = ["tipos-chequeos"]
    if check_type:
        classes.append(f"tipos-de-chequeos-{check_type}")
    if rating:
        classes.append(f"calificaciones-{rating.group(1)}")
    classes += [f"tag-{tag}" for tag in dict.fromkeys(tags)]
    date_gmt = ""
    if published:
        try:
            date_gmt = datetime.fromisoformat(published.group(1)).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
        except ValueError:
            date_gmt = ""
    return {
        "id": post_id.group(1) if post_id else url.rstrip("/").rsplit("/", 1)[-1],
        "link": url,
        "title": {"rendered": title_text},
        "content": {"rendered": body},
        "date_gmt": date_gmt,
        "class_list": classes,
    }


# --- statement, speaker, context -----------------------------------------------------


def strip_quotes(text: str) -> str:
    text = text.strip()
    while text and text[0] in OPEN_QUOTES and text[-1] in CLOSE_QUOTES:
        text = text[1:-1].strip()
    return text


@dataclass
class TitleParts:
    speaker: str = ""
    statement: str = ""
    fabricated: bool = False


def parse_title(title: str) -> TitleParts:
    title = clean_text(title)
    fake = re.match(r"(?i)es falso que (.+?) (?:dijo|haya dicho|afirmó|publicó|escribió)[:,]?\s*(.*)$", title)
    if fake:
        statement = QUOTE_RE.search(fake.group(2))
        return TitleParts(fake.group(1).strip(), statement.group(1).strip() if statement else "", True)
    match = re.match(r"^([^:“«\"]{3,80}):\s*[“«\"](.+?)[”»\"]?\s*$", title)
    if match:
        return TitleParts(match.group(1).strip(), match.group(2).strip().rstrip("”»\"").strip())
    actor = re.match(r"^((?:[A-ZÁÉÍÓÚÑ][\wáéíóúñ]+ ?){1,3}) (?:compartió|publicó|dijo|afirmó|aseguró|sostuvo|difundió|reconoció)\b", title)
    if actor:
        return TitleParts(actor.group(1).strip(), "")
    return TitleParts()


def context_of(first_paragraph: str, statement: str) -> str:
    """The words before the quote in Chequeado's first sentence: who said it, where."""

    text = first_paragraph
    if statement:
        index = text.find(statement[:30])
        if index > 0:
            text = text[:index]
    text = text.rstrip(" “«\"").rstrip(":").strip()
    sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return sentence[:260]


def find_date(text: str, published: date | None) -> str:
    match = DATE_RE.search(text)
    if not match:
        return ""
    day, month = int(match.group(1)), MONTHS[match.group(2).lower()]
    year = int(match.group(3)) if match.group(3) else None
    if year is None and published is not None:
        year = published.year if (month, day) <= (published.month, published.day) else published.year - 1
    if year is None:
        return match.group(0)
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return match.group(0)


# --- search links ------------------------------------------------------------------


def fragment(statement: str, words: int = 9) -> str:
    tokens = statement.replace("“", "").replace("”", "").split()[:words]
    for index, token in enumerate(tokens):
        if index >= 4 and token.endswith((":", ".", ";")):
            tokens = tokens[: index + 1]
            break
    return " ".join(tokens).rstrip(",.;:")


def search_for(speaker: str, statement: str, context: str, title: str) -> tuple[list[str], list[SearchLink]]:
    phrase = fragment(statement) if statement else ""
    queries: list[str] = []
    if phrase:
        queries.append(f"\"{phrase}\" {speaker}".strip())
        queries.append(f"{speaker} {fragment(statement, 14)}".strip())
    else:
        queries.append(f"{speaker} {clean_text(title)}".strip())
    lowered = context.lower()
    interview = re.search(r"entrevista (?:con|en) ([A-ZÁÉÍÓÚÑ][\w&.]*(?: [A-ZÁÉÍÓÚÑ0-9][\w&.]*){0,3})", context)
    if interview:
        queries.append(f"{interview.group(1)} {speaker} entrevista")
    official = ""
    if re.search(r"cadena nacional|casa rosada|discurso|presidente|president[ae]", lowered) or "milei" in speaker.lower():
        official = "Casa Rosada"
    elif re.search(r"diputad|cámara baja|camara baja", lowered):
        official = "Diputados Argentina"
    elif re.search(r"senad", lowered):
        official = "Senado Argentina"
    if official and phrase:
        queries.append(f"{official} {speaker} {fragment(statement, 6)}")
    links = [
        SearchLink(label="YouTube", url="https://www.youtube.com/results?search_query=" + quote_plus(queries[0])),
        SearchLink(label="Google Videos", url="https://www.google.com/search?tbm=vid&q=" + quote_plus(queries[0])),
        SearchLink(label="X (videos)", url="https://x.com/search?f=video&q=" + quote_plus(queries[0])),
        SearchLink(label="TikTok", url="https://www.tiktok.com/search/video?q=" + quote_plus(queries[1] if len(queries) > 1 else queries[0])),
    ]
    if len(queries) > 1:
        links.insert(1, SearchLink(label="YouTube (looser)", url="https://www.youtube.com/results?search_query=" + quote_plus(queries[1])))
    for query in queries[2:]:
        links.append(SearchLink(label=f"YouTube: {query.split(' ')[0]}…", url="https://www.youtube.com/results?search_query=" + quote_plus(query)))
    return queries, links


# --- scoring -----------------------------------------------------------------------


def score_item(item: QueueItem, today: date) -> tuple[int, list[str]]:
    score, reasons = 0, []
    videos = [link for link in item.video_links if link.kind == "video"]
    if videos:
        score += 40
        reasons.append(f"+40 video link ({videos[0].platform})")
    elif item.video_links:
        score += 22
        reasons.append(f"+22 post link ({item.video_links[0].platform}), may hold the video")
    if item.statement:
        length = len(item.statement)
        if length <= 120:
            score += 20
            reasons.append(f"+20 short statement ({length} chars)")
        elif length <= 200:
            score += 10
            reasons.append(f"+10 statement of {length} chars")
        else:
            reasons.append(f"+0 long statement ({length} chars)")
    key = rating_key(item.rating_label)
    rating_points = {"falso": 20, "enganoso": 18, "exagerado": 12, "insostenible": 10, "verdaderopero": 8, "verdadero": 6}.get(key, 0)
    if rating_points:
        score += rating_points
        reasons.append(f"+{rating_points} rating {item.rating_label}")
    if item.published_at:
        try:
            published = datetime.fromisoformat(item.published_at.replace("Z", "+00:00")).date()
            age = max(0, (today - published).days)
            recency = round(20 * max(0.0, 1 - age / 30))
            if recency:
                score += recency
                reasons.append(f"+{recency} published {age} day(s) ago")
        except ValueError:
            pass
    if item.check_type == "frases" and item.rating_label:
        score += 10
        reasons.append("+10 a statement check (a person on camera is likely)")
    if not item.rating_label:
        score -= 15
        reasons.append("-15 no single rating (roundup)")
    if any(flag.startswith("fabricated") for flag in item.flags):
        score -= 25
        reasons.append("-25 fabricated quote: no source video of the person exists")
    return max(0, score), reasons


# --- REST items --------------------------------------------------------------------


def is_check(post: dict) -> bool:
    classes = post.get("class_list") or []
    if isinstance(classes, dict):
        classes = list(classes.values())
    return "tipos-chequeos" in classes or any(str(name).startswith("calificaciones-") for name in classes)


def item_from_post(post: dict, today: date, review: ClaimReview | None = None) -> QueueItem:
    classes = post.get("class_list") or []
    if isinstance(classes, dict):
        classes = list(classes.values())
    title = clean_text((post.get("title") or {}).get("rendered", ""))
    content = (post.get("content") or {}).get("rendered", "")
    paras = paragraphs(content)
    first = paras[0] if paras else ""
    check_type = next((name.removeprefix("tipos-de-chequeos-") for name in classes if name.startswith("tipos-de-chequeos-")), "")
    rating_slug = next((name.removeprefix("calificaciones-") for name in classes if name.startswith("calificaciones-")), "")
    parts = parse_title(title)
    flags: list[str] = []

    rated = bool(rating_slug or (review and review.rating))
    statement = parts.statement
    if not statement and review and review.claim:
        statement = review.claim
    if not statement and rated:
        quoted = next((m.group(1).strip() for m in QUOTE_RE.finditer(" ".join(paras[:2])) if len(m.group(1).split()) >= 4), "")
        if quoted:
            statement = quoted
            flags.append("statement taken from the article's first quote; check it is the checked phrase")
    if not rated:
        check_type = check_type or "roundup"
        flags.append("no single rating: a roundup of several checks or a promise tracker; pick one statement from the article")
    elif not statement:
        flags.append("no quoted statement found; open the article")
    speaker = parts.speaker or (review.author if review else "")
    if not speaker:
        flags.append("speaker unknown; read it from the article")
    if check_type == "viral" and not parts.fabricated:
        flags.append("a viral post, not a speech: the clip would be the post itself")
    if parts.fabricated:
        flags.append("fabricated quote: Chequeado found no record of the person saying it; there is no source video")

    label = (review.rating if review and review.rating else "") or RATING_LABELS.get(rating_key(rating_slug), rating_slug.replace("-", " ").capitalize())
    verdict, clean, note = map_rating(label) if label else (None, False, "")
    if label and not clean:
        flags.append(f"rating does not map cleanly: {note}")
    if review and review.rating and rating_slug and rating_key(review.rating) != rating_key(rating_slug):
        flags.append(f"ClaimReview says {review.rating!r} but the article is tagged {rating_slug!r}")

    links = video_links_in(content)
    if review:
        for url in review.appearances or []:
            link = classify_link(url)
            if link and link.url not in {existing.url for existing in links}:
                links.append(link.model_copy(update={"where": "claimreview"}))
    published_iso = post.get("date_gmt") or post.get("date") or ""
    if published_iso and not published_iso.endswith(("Z", "+00:00")) and post.get("date_gmt"):
        published_iso += "+00:00"
    try:
        published_date = datetime.fromisoformat(published_iso.replace("Z", "+00:00")).date() if published_iso else None
    except ValueError:
        published_date = None
    context = context_of(first, statement)
    queries, search_links = search_for(speaker, statement, context, title)
    topics = [name.removeprefix("tag-") for name in classes if name.startswith("tag-")]
    item = QueueItem(
        id=f"chq-{post.get('id')}",
        article_url=post.get("link") or "",
        article_title=title,
        published_at=published_iso,
        check_type=check_type,
        statement=statement,
        speaker=speaker,
        context=context,
        said_on=find_date(" ".join(paras[:2]), published_date),
        rating_label=label,
        rating_verdict=verdict,
        rating_clean=clean,
        rating_note=note,
        topics=topics,
        video_links=links,
        search_queries=queries,
        search_links=search_links,
        flags=flags,
    )
    item.score, item.score_reasons = score_item(item, today)
    return item


# --- the command -------------------------------------------------------------------


@dataclass
class DiscoverResult:
    queue: QueueFile
    added: int
    refreshed: int
    checks_seen: int
    skipped_non_checks: int
    requests: int
    cache_hits: int
    notes: list[str]


def discover(
    queue_path: Path,
    client: PoliteClient,
    *,
    article_fetches: int = 3,
    archives: tuple[str, ...] = ("frases",),
    today: date | None = None,
) -> DiscoverResult:
    today = today or datetime.now(timezone.utc).date()
    notes: list[str] = []
    queue = load_queue(queue_path)
    known = {item.article_url for item in queue.items if item.statement and item.speaker}

    posts = json.loads(client.get(NOTAS_URL, ttl_s=NOTAS_TTL_S))
    if not isinstance(posts, list):
        raise FetchError(f"{NOTAS_URL} did not return a list")
    checks = [post for post in posts if is_check(post)]
    drafts = {post["link"]: item_from_post(post, today) for post in checks}

    archive_new: dict[str, str] = {}  # url -> check type
    for name in archives:
        try:
            page = client.get(ARCHIVES[name], ttl_s=ARCHIVE_TTL_S)
        except FetchError as exc:
            notes.append(f"archive {name} not read: {exc}")
            continue
        for url in archive_links(page):
            if url not in drafts and url not in known and url not in archive_new:
                archive_new[url] = name

    # Article pages. REST items that lack a speaker or statement, then archive links
    # nobody has read yet (newest first), then the best REST candidates for ClaimReview.
    incomplete = [url for url, item in drafts.items() if not (item.speaker and item.statement)]
    complete = sorted((url for url in drafts if url not in incomplete), key=lambda url: -drafts[url].score)
    plan = incomplete + list(archive_new) + complete
    pages: dict[str, str] = {}
    network = 0
    for url in plan:
        cached = client.cached(url, ARTICLE_TTL_S)
        if cached is not None:
            client.cache_hits += 1
            pages[url] = cached
            continue
        if network >= article_fetches or client.budget_left() <= 0 or client.offline:
            continue
        try:
            pages[url] = client.get(url, ttl_s=ARTICLE_TTL_S)
            network += 1
        except FetchError as exc:
            notes.append(f"article not read: {exc}")
    unread = [url for url in archive_new if url not in pages]
    if unread:
        notes.append(f"{len(unread)} archive article(s) left for the next run (request budget); run discover again later")

    fresh: list[QueueItem] = []
    for post in checks:
        page = pages.get(post["link"])
        fresh.append(item_from_post(post, today, parse_claimreview(page) if page else None))
    for url, check_type in archive_new.items():
        page = pages.get(url)
        if page:
            item = item_from_post(post_from_article(url, page, check_type), today, parse_claimreview(page))
            if item.id not in {existing.id for existing in fresh}:
                fresh.append(item)

    added, refreshed = merge(queue, fresh)
    save_queue(queue, queue_path)
    write_markdown(queue, queue_path.with_suffix(".md"))
    return DiscoverResult(
        queue=queue,
        added=added,
        refreshed=refreshed,
        checks_seen=len(fresh),
        skipped_non_checks=len(posts) - len(checks),
        requests=client.requests_made,
        cache_hits=client.cache_hits,
        notes=notes,
    )


def write_markdown(queue: QueueFile, path: Path) -> None:
    lines = [
        "# Video queue",
        "",
        f"Updated {queue.updated_at}. Source: {queue.source}. Sorted by video-candidate score.",
        "Chequeado's rating is shown as published, with the tool's verdict it maps to. The tool's own pipeline decides the card.",
        "",
    ]
    for rank, item in enumerate(sorted(queue.items, key=lambda item: (-item.score, item.id)), start=1):
        mapped = item.rating_verdict or "no mapping"
        clean = "" if item.rating_clean else " ⚠ not a clean mapping"
        if item.origin == "scout":
            lines.append(f"## {rank}. {item.speaker or 'Speaker unknown'} · scouted · score {item.score}")
        else:
            lines.append(f"## {rank}. {item.speaker or 'Speaker unknown'} · {item.rating_label or 'no rating'} (→ {mapped}{clean}) · score {item.score}")
        lines.append("")
        if item.statement:
            lines.append(f"> “{item.statement}”")
            lines.append("")
        if item.context:
            lines.append(f"- **Where/when:** {item.context}" + (f" ({item.said_on})" if item.said_on else ""))
        if item.origin == "scout":
            lines.append("- **Scouted** in a local file (no published check: the tool's own pipeline is the only check)")
            if item.scout and item.scout.claim:
                lines.append(f"- **Claim:** {item.scout.claim}")
        else:
            lines.append(f"- **Chequeado:** [{item.article_title}]({item.article_url}), published {item.published_at[:10]}")
        if item.scout and item.scout.run_command:
            lines.append(f"- **Make the video:** `{item.scout.run_command}`")
        if item.origin == "chequeado":
            if item.video_links:
                rendered = ", ".join(f"[{link.platform} {link.kind}]({link.url})" for link in item.video_links)
                lines.append(f"- **Video in the article:** {rendered}")
            else:
                lines.append("- **Find the video:** " + " · ".join(f"[{link.label}]({link.url})" for link in item.search_links))
                for query in item.search_queries:
                    lines.append(f"  - query: `{query}`")
        lines.append(f"- **Status:** {item.status}" + (f" · clip: `{item.clip_path}`" if item.clip_path else "")
                     + (f" {item.start}-{item.end} s" if item.clip_path and (item.start or item.end) else ""))
        for flag in item.flags:
            lines.append(f"- ⚠ {flag}")
        lines.append(f"- id `{item.id}` · score: {'; '.join(item.score_reasons) or 'n/a'}")
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
