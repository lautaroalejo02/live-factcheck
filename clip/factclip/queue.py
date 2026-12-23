"""The content queue (`queue.json`): checks published by Chequeado, ranked as video candidates.

`factclip discover` writes and refreshes it. Later stages move an item's status
forward. A person edits `clip_path`, `video_url`, `start`/`end` and `notes`, or uses
`factclip queue set`. The schema is in clip/README.md ("Queue file").

Ratings: Chequeado's own label is kept verbatim (`rating_label`). `rating_verdict`
maps it onto the tool's verdict enum, and `rating_clean` is false where the two
scales do not line up one to one (for example "Exagerado", "Verdadero, pero...").
The mapping is only for comparison in review. It never sets a card's verdict.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from factclip.jsonfmt import pretty_json

QUEUE_FORMAT = "factclip-queue@1"

Status = Literal["new", "video_found", "clip_saved", "analyzed", "reviewed", "rendered", "posted"]
STATUS_ORDER: list[str] = ["new", "video_found", "clip_saved", "analyzed", "reviewed", "rendered", "posted"]

# Chequeado's rating slug (accents and punctuation stripped) -> (tool verdict, maps cleanly, why not).
# Definitions: https://chequeado.com/metodo/ (read 2026-12-21).
RATING_MAP: dict[str, tuple[str | None, bool, str]] = {
    "falso": ("refuted", True, ""),
    "verdadero": ("supported", True, ""),
    "enganoso": ("misleading", True, ""),
    "exagerado": ("misleading", False, "Exagerado: not strictly true, but the trend it points to is"),
    "verdaderopero": ("supported", False, "Verdadero, pero...: consistent with the data but omits context; could read as misleading"),
    "discutible": ("uncertain", True, ""),
    "apresurado": ("uncertain", False, "Apresurado: a projection, not a measured fact"),
    "insostenible": ("uncertain", False, "Insostenible: no support or serious method errors; close to refuted"),
    "inchequeable": (None, False, "Inchequeable: Chequeado gives no verdict"),
}

# Display form of the label when only the slug is known.
RATING_LABELS: dict[str, str] = {
    "falso": "Falso",
    "verdadero": "Verdadero",
    "enganoso": "Engañoso",
    "exagerado": "Exagerado",
    "verdaderopero": "Verdadero, pero...",
    "discutible": "Discutible",
    "apresurado": "Apresurado",
    "insostenible": "Insostenible",
    "inchequeable": "Inchequeable",
}


def rating_key(label: str) -> str:
    folded = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().lower()
    return "".join(char for char in folded if char.isalnum())


def map_rating(label: str) -> tuple[str | None, bool, str]:
    """(verdict, clean, note) for a Chequeado label or slug. Unknown labels map to nothing."""

    key = rating_key(label)
    if key in RATING_MAP:
        return RATING_MAP[key]
    return None, False, f"unknown Chequeado rating {label!r}; compare by hand"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoLink(_Strict):
    url: str
    platform: str  # youtube, x, tiktok, instagram, facebook, vimeo, official
    kind: Literal["video", "post"]  # "post": may or may not contain the video
    where: str = "article"  # article | claimreview | manual


class SearchLink(_Strict):
    label: str
    url: str


class ScoutRef(_Strict):
    """Where a scouted moment came from (`factclip scout --add`)."""

    candidates: str  # the candidates.json it was chosen from
    candidate_id: str
    claim: str = ""  # the standalone claim, when the API pass wrote one
    score: float = 0
    transcript: str = ""  # the window transcript; analyze uses it instead of speech-to-text
    run_command: str = ""
    context: dict[str, str] = Field(default_factory=dict)  # speaker, role, date, ... as given to scout


class QueueItem(_Strict):
    id: str
    status: Status = "new"
    # chequeado: from `factclip discover`; scout: a moment found by `factclip scout` (no published check).
    origin: Literal["chequeado", "scout"] = "chequeado"
    # From Chequeado (empty for a scouted item).
    article_url: str = ""
    article_title: str = ""
    published_at: str = ""
    check_type: str = ""  # frases (a statement), viral (a post), or ""
    statement: str = ""
    speaker: str = ""
    context: str = ""  # where and when, as Chequeado's first sentence words it
    said_on: str = ""  # a date found in that sentence, ISO if parseable
    rating_label: str = ""
    rating_verdict: str | None = None
    rating_clean: bool = False
    rating_note: str = ""
    topics: list[str] = Field(default_factory=list)
    video_links: list[VideoLink] = Field(default_factory=list)
    search_queries: list[str] = Field(default_factory=list)
    search_links: list[SearchLink] = Field(default_factory=list)
    score: int = 0
    score_reasons: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    # Filled by a person or later stages.
    video_url: str = ""
    clip_path: str = ""
    start: str = ""
    end: str = ""
    workdir: str = ""
    export_dir: str = ""
    post_url: str = ""
    notes: str = ""
    first_seen: str = ""
    updated_at: str = ""
    # Set by `factclip scout --add`, on a scouted item or on the Chequeado item it matched.
    scout: ScoutRef | None = None


class QueueFile(_Strict):
    format: Literal["factclip-queue@1"] = QUEUE_FORMAT
    source: str = "https://chequeado.com"
    updated_at: str = ""
    items: list[QueueItem] = Field(default_factory=list)

    def get(self, item_id: str) -> QueueItem:
        for item in self.items:
            if item.id == item_id:
                return item
        raise KeyError(f"no queue item {item_id!r}; run `factclip queue list` to see the ids")


# Fields a person or a later stage owns. A refresh from Chequeado never overwrites them.
_KEPT = ("status", "video_url", "clip_path", "start", "end", "workdir", "export_dir", "post_url", "notes", "first_seen", "scout")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def merge(queue: QueueFile, fresh: list[QueueItem]) -> tuple[int, int]:
    """Add new items, refresh known ones while keeping the fields people own. Returns (added, refreshed)."""

    known = {item.id: index for index, item in enumerate(queue.items)}
    added = refreshed = 0
    stamp = now_iso()
    for item in fresh:
        if item.id in known:
            old = queue.items[known[item.id]]
            update = {name: getattr(old, name) for name in _KEPT}
            # Manual video links survive a refresh too.
            manual = [link for link in old.video_links if link.where == "manual" and link.url not in {l.url for l in item.video_links}]
            update["video_links"] = item.video_links + manual
            merged = item.model_copy(update=update)
            if merged.status == "new" and merged.video_links:
                merged.status = "video_found"
            merged.updated_at = stamp
            queue.items[known[item.id]] = merged
            refreshed += 1
        else:
            item = item.model_copy(update={"first_seen": stamp, "updated_at": stamp})
            if item.status == "new" and item.video_links:
                item.status = "video_found"
            queue.items.append(item)
            added += 1
    queue.items.sort(key=lambda item: (-item.score, item.id))
    queue.updated_at = stamp
    return added, refreshed


def advance(item: QueueItem, status: str) -> bool:
    """Move the status forward, never back. Returns True when it changed."""

    if STATUS_ORDER.index(status) > STATUS_ORDER.index(item.status):
        item.status = status  # type: ignore[assignment]
        item.updated_at = now_iso()
        return True
    return False


def load_queue(path: str | Path) -> QueueFile:
    path = Path(path)
    if not path.exists():
        return QueueFile()
    return QueueFile.model_validate_json(path.read_text(encoding="utf-8"))


def save_queue(queue: QueueFile, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pretty_json(queue.model_dump(mode="json")) + "\n", encoding="utf-8")


def update_item(path: str | Path, item_id: str, *, status: str | None = None, **fields: str) -> QueueItem | None:
    """Load, change one item, save. Returns None if the queue or item does not exist (later stages stay usable)."""

    path = Path(path)
    if not path.exists():
        return None
    queue = load_queue(path)
    try:
        item = queue.get(item_id)
    except KeyError:
        return None
    for name, value in fields.items():
        setattr(item, name, value)
    if status:
        advance(item, status)
    item.updated_at = now_iso()
    save_queue(queue, path)
    from factclip.discover import write_markdown  # local import: discover imports this module

    write_markdown(queue, path.with_suffix(".md"))
    return item
