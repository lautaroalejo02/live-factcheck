"""Link a queue item (a Chequeado check) to the cards analyze produced, and cut a clip.

The tool's own pipeline still decides every card. This module only:
- records the Chequeado article on `cards.json` (`reference`),
- finds the card whose quote is Chequeado's checked statement, adds Chequeado as a
  source on that card and stores Chequeado's rating next to the tool's (`external`),
  so `factclip review` can flag a disagreement for the person reviewing.
"""

from __future__ import annotations

import re
import subprocess
import unicodedata
from pathlib import Path

from factclip.cards import CardsFile, ExternalRating, Reference, Source
from factclip.media import MediaError, require
from factclip.queue import QueueItem

MATCH_THRESHOLD = 0.45
_STOP = {
    "el", "la", "los", "las", "un", "una", "de", "del", "en", "y", "a", "que", "por", "con", "para", "es", "se",
    "lo", "al", "su", "sus", "no", "mas", "como", "le", "o", "ya", "muy", "fue", "esta", "este", "eso",
}


def tokens(text: str) -> set[str]:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return {word for word in re.findall(r"[a-z0-9]+", folded) if word not in _STOP and len(word) > 1}


def overlap(statement: str, text: str) -> float:
    """Share of the statement's content words that appear in `text`."""

    wanted = tokens(statement)
    if not wanted:
        return 0.0
    return len(wanted & tokens(text)) / len(wanted)


def attach_reference(
    cards: CardsFile,
    item: QueueItem,
    *,
    queue_path: str = "",
    trim: dict[str, int] | None = None,
) -> str:
    """Mutates `cards`. Returns the matched card id, or "" when no card matches the statement."""

    best_id, best = "", 0.0
    if item.statement:
        for card in cards.cards:
            score = max(overlap(item.statement, card.quote), overlap(item.statement, f"{card.quote} {card.claim}"))
            if score > best:
                best_id, best = card.id, score
    matched = best_id if best >= MATCH_THRESHOLD else ""
    verdict = item.rating_verdict if item.rating_verdict in {"refuted", "misleading", "supported", "uncertain"} else None
    if matched:
        card = next(card for card in cards.cards if card.id == matched)
        card.external = ExternalRating(
            publisher="Chequeado", label=item.rating_label or "sin calificación", verdict=verdict, clean=item.rating_clean, url=item.article_url
        )
        article = Source(name="Chequeado", url=item.article_url, title=item.article_title)
        existing = [index for index, source in enumerate(card.sources) if source.name.lower() == "chequeado"]
        if not any(source.url == item.article_url for source in card.sources):
            if existing:
                # One "Chequeado" per card on screen: the checked article replaces the pipeline's link,
                # which is kept in the note so nothing is lost.
                old = card.sources[existing[0]]
                card.note = (card.note + " " if card.note else "") + f"pipeline also cited Chequeado: {old.url}"
                card.sources[existing[0]] = article
            else:
                card.sources.append(article)
    cards.reference = Reference(
        item_id=item.id,
        queue_path=queue_path,
        url=item.article_url,
        title=item.article_title,
        statement=item.statement,
        speaker=item.speaker,
        rating_label=item.rating_label,
        rating_verdict=verdict,
        rating_clean=item.rating_clean,
        published_at=item.published_at,
        matched_card=matched,
        trim=trim or {},
    )
    if not matched:
        cards.warnings.append(
            f"no card matched Chequeado's statement (best overlap {best:.0%}); the clip may not contain it, "
            "or the pipeline did not flag it"
        )
    # Name the speaker when diarization left the matched speaker unnamed.
    if matched and item.speaker:
        speaker_id = next(card.speaker_id for card in cards.cards if card.id == matched)
        if not cards.speakers.get(speaker_id):
            cards.speakers[speaker_id] = item.speaker
    return matched


# --- time ranges and trimming ------------------------------------------------------


def parse_time(value: str) -> int:
    """'75', '75.5', '1:15', '0:01:15.5' -> milliseconds."""

    value = value.strip()
    if not value:
        raise ValueError("empty time")
    parts = value.split(":")
    if len(parts) > 3:
        raise ValueError(f"bad time {value!r}")
    seconds = 0.0
    for part in parts:
        if not re.fullmatch(r"\d+(?:\.\d+)?", part):
            raise ValueError(f"bad time {value!r}; use seconds or m:ss")
        seconds = seconds * 60 + float(part)
    return round(seconds * 1000)


def trim_command(source: Path, out: Path, start_ms: int, end_ms: int | None) -> list[str]:
    """Frame-accurate cut: re-encodes (CRF 16) so the clip starts exactly at `start_ms`."""

    command = [require("ffmpeg"), "-y", "-nostdin", "-v", "error", "-ss", f"{start_ms / 1000:.3f}", "-i", str(source)]
    if end_ms is not None:
        command += ["-t", f"{(end_ms - start_ms) / 1000:.3f}"]
    command += [
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
        # Stereo 48 kHz: ffmpeg 9.1's native AAC encoder stalls at 192k on mono input.
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        str(out),
    ]
    return command


def trim(source: Path, out: Path, start_ms: int, end_ms: int | None) -> Path:
    if end_ms is not None and end_ms - start_ms < 1000:
        raise MediaError("the trimmed range must be at least one second long")
    out.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(trim_command(source, out, start_ms, end_ms), capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        raise MediaError(f"ffmpeg could not trim {source}: {result.stderr.strip()[-400:]}")
    return out
