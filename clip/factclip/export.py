"""`factclip export`: a reviewed final render -> a folder ready to upload to TikTok (and Reels, Shorts).

The folder holds:
  video.mp4      re-encoded: H.264 High, yuv420p, 1080x1920, 30 fps CFR, AAC 48 kHz stereo,
                 +faststart, loudness normalized to -14 LUFS with a -1.5 dBTP true-peak ceiling
  cover.jpg      1080x1920, the designed cover render wrote (<render>.cover.png: the lead
                 finding's neutral still, the question and the verdict), or --cover-at
  caption.txt    post text in Rioplatense Spanish with hashtags, within CAPTION_LIMIT
  hashtags.txt   the hashtags alone
  sources.txt    every source URL, for the description or the first comment
  checklist.md   what a person confirms before posting
  manifest.json  ffprobe of video.mp4, settings, provenance

Captions come from templates only. No model is called.
Export refuses a draft, a render older than its cards.json, any unreviewed or
unsourced card, and a render whose length or end card (the final sourced fact,
`timeline.end_card`) does not match what the reviewed cards produce.
Platform limits are in clip/README.md ("Upload targets"), with where they come from.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from factclip.cards import Card, CardsFile, load_cards
from factclip.media import MediaError, probe, require

# TikTok Content Posting API: title "Maximum: 2,200 UTF-16 runes". Instagram: 2,200 characters.
CAPTION_LIMIT = 2200
MAX_HASHTAGS = 6
# TikTok: "All creators can post 3-minute videos". YouTube Shorts: up to 3 minutes.
SAFE_MAX_DURATION_S = 180
LOUDNESS_I = -14.0
LOUDNESS_TP = -1.5
LOUDNESS_LRA = 11.0
END_CARD_MIN_FRAMES = 90  # the final sourced fact stays at least 3 s
LENGTH_TOLERANCE_MS = 100

VERDICT_EMOJI = {"refuted": "❌", "misleading": "⚠️", "supported": "✅", "uncertain": "❓"}
VERDICT_HASHTAG = {"refuted": "#falso", "misleading": "#engañoso", "supported": "#verdadero", "uncertain": "#chequeo"}
BASE_HASHTAGS = ["#chequeo", "#datos", "#argentina"]


class ExportRefused(RuntimeError):
    pass


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


# --- refusals ----------------------------------------------------------------------


def check_exportable(cards: CardsFile, cards_path: Path, video: Path) -> None:
    included = cards.included()
    if not included:
        raise ExportRefused("no included cards; there is nothing to publish")
    pending = cards.unreviewed()
    if pending:
        raise ExportRefused(f"cards not reviewed: {', '.join(card.id for card in pending)}. Review them, render the final video, then export")
    unsourced = cards.unsourced()
    if unsourced:
        raise ExportRefused(f"cards without a source: {', '.join(card.id for card in unsourced)}; a public verdict names its source")
    if not video.is_file():
        raise ExportRefused(f"{video} does not exist; render the final video first (factclip render, without --draft)")
    if "draft" in video.stem.lower():
        raise ExportRefused(f"{video.name} is a draft; export only a final render")
    if video.stat().st_mtime + 1 < cards_path.stat().st_mtime:
        raise ExportRefused(f"{cards_path.name} changed after {video.name} was rendered; render again so the video matches the reviewed cards")


def check_render(cards: CardsFile, video: Path) -> tuple[int, int]:
    """The render is 1080x1920, as long as the reviewed cards' timeline, and ends on the
    final sourced fact. Returns the end card as (start_ms, end_ms) on the render's clock."""

    from factclip.timeline import build_timeline

    media = probe(video)
    if media.display_size != (1080, 1920):
        raise ExportRefused(f"{video.name} is {media.display_size[0]}x{media.display_size[1]}, not a factclip render (1080x1920)")
    timeline = build_timeline(cards)
    expected_ms = round(timeline.total_frames * 1000 / timeline.fps)
    if abs(media.duration_ms - expected_ms) > LENGTH_TOLERANCE_MS:
        raise ExportRefused(
            f"{video.name} is {media.duration_ms} ms long but the reviewed cards make a {expected_ms} ms video; "
            "render again so the video matches cards.json"
        )
    if timeline.end_card is None:
        raise ExportRefused("the timeline has no end card (no included finding)")
    start, end = timeline.end_card
    if end != timeline.total_frames or end - start < END_CARD_MIN_FRAMES:
        raise ExportRefused(f"the end card ({start}-{end} of {timeline.total_frames} frames) is not a final sourced fact of at least 3 s")
    return round(start * 1000 / timeline.fps), round(end * 1000 / timeline.fps)


def designed_cover(cards_path: Path, video: Path) -> Path:
    """The cover render wrote next to the video; refused when missing or older than cards.json."""

    cover = video.with_suffix(".cover.png")
    if not cover.is_file():
        raise ExportRefused(f"{cover.name} not found: render without --no-cover (or pass --cover-at to grab a frame)")
    if cover.stat().st_mtime + 1 < cards_path.stat().st_mtime:
        raise ExportRefused(f"{cover.name} is older than {cards_path.name}; render again")
    return cover


# --- text --------------------------------------------------------------------------


def speaker_name(cards: CardsFile, card: Card) -> str:
    name = cards.speakers.get(card.speaker_id, "")
    if not name and cards.reference and cards.reference.matched_card == card.id:
        name = cards.reference.speaker
    return name


def source_names(cards: CardsFile) -> list[str]:
    """Every source name, primary producers first: `INDEC (vía Chequeado)`, then the rest.

    A card whose producer is known lists it with its intermediaries as "vía"; its other
    sources follow. A card the primary-source step did not run on lists its sources as before."""

    names: list[str] = []

    def add(name: str) -> None:
        if name and name not in names:
            names.append(name)

    for card in cards.included():
        primary = card.primary_source
        if primary is not None and primary.name.strip():
            vias = list(dict.fromkeys(s.name for s in card.intermediaries if s.name != primary.name))
            add(primary.name + (f" (vía {', '.join(vias)})" if vias else ""))
    covered: set[str] = set()
    for card in cards.included():
        if card.primary_source is not None and card.primary_source.name.strip():
            covered |= {card.primary_source.name} | {s.name for s in card.intermediaries}
    for card in cards.included():
        for source in card.sources:
            if source.name not in covered:
                add(source.name)
    return names


def _card_block(cards: CardsFile, card: Card, *, explanation: bool, quote_limit: int | None) -> str:
    quote = " ".join(card.quote.split())
    if quote_limit and len(quote) > quote_limit:
        quote = quote[: quote_limit - 1].rsplit(" ", 1)[0] + "…"
    who = speaker_name(cards, card)
    lines = [f"{who} dijo: “{quote}”" if who else f"“{quote}”"]
    verdict = f"{VERDICT_EMOJI[card.verdict]} {card.word.capitalize()}"
    lines.append(f"{verdict}. {' '.join(card.explanation.split())}" if explanation else f"{verdict}.")
    ext = card.external
    if ext is not None:
        lines.append(f"{ext.publisher} lo calificó como «{ext.label}».")
    return "\n".join(lines)


def hashtags(cards: CardsFile, topics: list[str] | None = None) -> list[str]:
    tags: list[str] = []

    def add(tag: str) -> None:
        if tag and tag.lower() not in {existing.lower() for existing in tags} and len(tags) < MAX_HASHTAGS:
            tags.append(tag)

    add(BASE_HASHTAGS[0])
    included = cards.included()
    main = next((card for card in included if cards.reference and card.id == cards.reference.matched_card), None)
    main = main or next((card for card in included if card.verdict in {"refuted", "misleading"}), None)
    if main or included:
        add(VERDICT_HASHTAG[(main or included[0]).verdict])
    names = [speaker_name(cards, card) for card in included] + ([cards.reference.speaker] if cards.reference else [])
    for name in names:
        if name:
            add("#" + _tag_word(name, camel=True))
            break
    for topic in topics or []:
        if len(tags) >= MAX_HASHTAGS - 1:
            break
        word = _tag_word(topic.replace("-", " "))
        if 3 <= len(word) <= 24:
            add("#" + word)
    for tag in BASE_HASHTAGS[1:]:
        add(tag)
    return tags


def _tag_word(text: str, camel: bool = False) -> str:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    words = re.findall(r"[A-Za-z0-9]+", folded)
    if camel:
        return "".join(word[:1].upper() + word[1:] for word in words)
    return "".join(word.lower() for word in words)


def caption(cards: CardsFile, tags: list[str], limit: int = CAPTION_LIMIT) -> str:
    """Template caption. Shrinks (fewer explanations, shorter quotes) until it fits `limit` UTF-16 units."""

    included = cards.included()
    names = source_names(cards)
    footer = []
    if names:
        footer.append(f"Fuentes: {', '.join(names)}. Los links están en el primer comentario.")
    if cards.reference:
        footer.append(f"Basado en un chequeo de {cards.reference.publisher} (chequeado.com).")
    footer.append("Chequeo automático con revisión humana.")
    tag_line = " ".join(tags)
    attempts = [(True, None), (True, 140), (False, 140), (False, 80), (False, 40)]
    text = ""
    for explanation_on, quote_limit in attempts:
        blocks = [
            _card_block(cards, card, explanation=explanation_on or index == 0, quote_limit=quote_limit)
            for index, card in enumerate(included)
        ]
        text = "\n\n".join(blocks + ["\n".join(footer), tag_line]).strip()
        if utf16_len(text) <= limit:
            return text
    # Last resort: first card only.
    text = "\n\n".join([_card_block(cards, included[0], explanation=False, quote_limit=40), "\n".join(footer), tag_line])
    while utf16_len(text) > limit:
        text = text[:-2] + "…"
    return text


def _primary_lines(card: Card, seen: set[str]) -> list[str]:
    """The producer's document first, then who reported it ("vía Chequeado")."""

    primary = card.primary_source
    if primary is None or not primary.name.strip():
        return []
    label = primary.name
    if primary.document and primary.document != primary.name:
        label += f" — {primary.document}"
    if primary.period and not fold_in(primary.period, primary.document):
        label += f" ({primary.period})"
    lines: list[str] = []
    if primary.url:
        seen.add(primary.url)
        state = "" if primary.verified else " [documento original; la cifra no se pudo confirmar en el fragmento]"
        lines.append(f"• {label}: {primary.url}{state}")
    else:
        lines.append(f"• {label} [documento original no encontrado; dato citado por los intermediarios]")
    for via in card.intermediaries:
        if not via.url or via.url in seen:
            continue
        seen.add(via.url)
        title = f" — {via.title}" if via.title and via.title != via.name else ""
        lines.append(f"  vía {via.name}{title}: {via.url}")
    return lines


def fold_in(needle: str, haystack: str) -> bool:
    return bool(needle) and " ".join(needle.lower().split()) in " ".join(haystack.lower().split())


def sources_text(cards: CardsFile) -> str:
    lines = ["Fuentes del chequeo:"]
    seen: set[str] = set()
    for card in cards.included():
        lines.extend(_primary_lines(card, seen))
    for card in cards.included():
        for source in card.sources:
            if not source.url or source.url in seen:
                continue
            seen.add(source.url)
            title = f" — {source.title}" if source.title and source.title != source.name else ""
            lines.append(f"• {source.name}{title}: {source.url}")
    if cards.reference and cards.reference.url not in seen:
        lines.append(f"• Chequeado — {cards.reference.title}: {cards.reference.url}")
    if len(lines) == 1:
        lines.append("(sin fuentes con link)")
    return "\n".join(lines) + "\n"


def checklist(cards: CardsFile, *, caption_len: int, duration_s: float, warnings: list[str]) -> str:
    included = cards.included()
    all_sourced = all(any(source.url for source in card.sources) for card in included)
    ref = cards.reference
    disagreements = [card for card in included if card.external and card.external.verdict != card.verdict]

    def box(done: bool) -> str:
        return "[x]" if done else "[ ]"

    lines = [
        "# Before posting",
        "",
        "Checked by factclip export:",
        "",
        f"- {box(True)} Every included card is marked reviewed ({len(included)} card(s)); export refuses otherwise.",
        f"- {box(True)} The video is a final render (no BORRADOR watermark) newer than cards.json.",
        f"- {box(all_sourced)} Every card has at least one source URL (sources.txt)." + ("" if all_sourced else " **A card has no linked source.**"),
        f"- {box(caption_len <= CAPTION_LIMIT)} Caption is {caption_len} UTF-16 units (limit {CAPTION_LIMIT}).",
        f"- {box(duration_s <= SAFE_MAX_DURATION_S)} Duration {duration_s:.1f} s (3-minute limit every TikTok creator has, and YouTube Shorts).",
    ]
    if ref:
        lines.append(f"- {box(True)} Attribution to Chequeado in the caption and in sources.txt ({ref.url}).")
    lines += [
        "",
        "A person confirms:",
        "",
        "- [ ] I watched the whole video.mp4 with sound, start to end.",
        "- [ ] Each quote on screen is what the person says in the clip, at that moment.",
        "- [ ] The disclosure label \"Chequeo automático · con revisión humana\" is visible, and the caption says so.",
        "- [ ] The cover (cover.jpg) does not misrepresent the verdict or the person: check the expression and the crop.",
        "- [ ] Watched on a phone with sound off, in mono, and with the right rail and caption overlays visible.",
        "- [ ] I have the right to use this clip (my own recording, or a use the source allows).",
        "- [ ] I picked the privacy level by hand in the TikTok app.",
        "- [ ] sources.txt is pasted as the first comment or in the description.",
    ]
    if ref:
        lines.append("- [ ] I read Chequeado's article; the video credits Chequeado and does not copy its text.")
        if ref.rating_label:
            lines.append(f"- [ ] Chequeado's rating («{ref.rating_label}») is reported accurately.")
        if not ref.matched_card:
            lines.append("- [ ] **No card matched Chequeado's statement.** Confirm the clip is the right one.")
    for card in disagreements:
        lines.append(
            f"- [ ] **{card.id}: the tool says {card.word.capitalize()}, Chequeado says «{card.external.label}».** "
            "Resolve this before posting."
        )
    if warnings:
        lines += ["", "Warnings:", ""] + [f"- {warning}" for warning in warnings]
    return "\n".join(lines) + "\n"


# --- media -------------------------------------------------------------------------


def measure_loudness(video: Path) -> dict | None:
    """First loudnorm pass. None if the file has no audio."""

    command = [
        require("ffmpeg"), "-hide_banner", "-nostdin", "-nostats", "-i", str(video), "-vn",
        "-af", f"loudnorm=I={LOUDNESS_I}:TP={LOUDNESS_TP}:LRA={LOUDNESS_LRA}:print_format=json", "-f", "null", "-",
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", result.stderr, flags=re.S)
    if result.returncode != 0 or not match:
        return None
    return json.loads(match.group(0))


def loudnorm_filter(measured: dict | None) -> str:
    base = f"loudnorm=I={LOUDNESS_I}:TP={LOUDNESS_TP}:LRA={LOUDNESS_LRA}"
    if not measured or measured.get("input_i") in {"-inf", None}:
        return base
    return (
        f"{base}:measured_I={measured['input_i']}:measured_TP={measured['input_tp']}:measured_LRA={measured['input_lra']}"
        f":measured_thresh={measured['input_thresh']}:offset={measured['target_offset']}:linear=true"
    )


def encode_command(source: Path, out: Path, audio_filter: str | None, *, crf: int = 18) -> list[str]:
    video_filter = (
        "scale=1080:1920:force_original_aspect_ratio=decrease:flags=lanczos,"
        "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=30,format=yuv420p"
    )
    command = [require("ffmpeg"), "-y", "-nostdin", "-v", "error", "-i", str(source), "-map", "0:v:0"]
    if audio_filter is not None:
        command += ["-map", "0:a:0"]
    command += [
        "-vf", video_filter,
        "-c:v", "libx264", "-profile:v", "high", "-level:v", "4.1", "-preset", "slow", "-crf", str(crf),
        "-maxrate", "12M", "-bufsize", "24M", "-g", "60", "-pix_fmt", "yuv420p", "-r", "30",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
    ]
    if audio_filter is not None:
        command += ["-af", f"{audio_filter},aresample=48000", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    command += ["-movflags", "+faststart", "-metadata", "comment=factclip export", str(out)]
    return command


def cover_command(video: Path, out: Path, at_ms: int) -> list[str]:
    """A frame of the export at `at_ms` (only with --cover-at)."""

    return [
        require("ffmpeg"), "-y", "-nostdin", "-v", "error", "-ss", f"{at_ms / 1000:.3f}", "-i", str(video),
        "-frames:v", "1", "-vf", "scale=1080:1920", "-q:v", "2", str(out),
    ]


def cover_from_png(png: Path, out: Path) -> list[str]:
    return [require("ffmpeg"), "-y", "-nostdin", "-v", "error", "-i", str(png), "-frames:v", "1",
            "-vf", "scale=1080:1920,format=yuvj420p", "-q:v", "2", str(out)]


def ffprobe_json(path: Path) -> dict:
    result = subprocess.run(
        [require("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True,
    )
    return json.loads(result.stdout or "{}")


def _run(command: list[str], what: str) -> None:
    result = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        raise MediaError(f"ffmpeg failed ({what}): {result.stderr.strip()[-600:]}")


@dataclass
class ExportResult:
    folder: Path
    files: dict[str, Path]
    caption_len: int
    loudness: dict | None
    warnings: list[str] = field(default_factory=list)


def export(
    cards_path: Path,
    video: Path,
    out_root: Path,
    *,
    name: str = "",
    cover_at_ms: int | None = None,
    topics: list[str] | None = None,
    force: bool = False,
) -> ExportResult:
    cards = load_cards(cards_path)
    check_exportable(cards, cards_path, video)
    end_card = check_render(cards, video)
    designed = designed_cover(cards_path, video) if cover_at_ms is None else None
    folder = out_root / (name or (cards.reference.item_id if cards.reference else video.parent.name or video.stem))
    if folder.exists() and any(folder.iterdir()):
        if not force:
            raise ExportRefused(f"{folder} already has files; pass --force to replace them")
        shutil.rmtree(folder)
    folder.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    media = probe(video)
    measured = measure_loudness(video) if media.has_audio else None
    if not media.has_audio:
        warnings.append("the render has no audio track")
    out_video = folder / "video.mp4"
    _run(encode_command(video, out_video, loudnorm_filter(measured) if media.has_audio else None), "encode")

    cover = folder / "cover.jpg"
    if designed is not None:
        _run(cover_from_png(designed, cover), "cover")
    else:
        assert cover_at_ms is not None
        _run(cover_command(out_video, cover, cover_at_ms), "cover")

    tags = hashtags(cards, topics)
    text = caption(cards, tags)
    final = probe(out_video)
    duration_s = final.duration_ms / 1000
    if duration_s > SAFE_MAX_DURATION_S:
        warnings.append(f"{duration_s:.0f} s is over 3 minutes: not every TikTok account can post it, and it will not be a YouTube Short")
    files = {
        "video": out_video,
        "cover": cover,
        "caption": folder / "caption.txt",
        "hashtags": folder / "hashtags.txt",
        "sources": folder / "sources.txt",
        "checklist": folder / "checklist.md",
        "manifest": folder / "manifest.json",
    }
    files["caption"].write_text(text + "\n", encoding="utf-8")
    files["hashtags"].write_text(" ".join(tags) + "\n", encoding="utf-8")
    files["sources"].write_text(sources_text(cards), encoding="utf-8")
    files["checklist"].write_text(checklist(cards, caption_len=utf16_len(text), duration_s=duration_s, warnings=warnings), encoding="utf-8")
    manifest = {
        "format": "factclip-export@1",
        "exported_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "cards": str(cards_path),
        "render": str(video),
        "reference": cards.reference.model_dump(mode="json") if cards.reference else None,
        "cover": str(designed) if designed is not None else {"at_ms": cover_at_ms},
        "end_card_ms": {"start": end_card[0], "end": end_card[1]},
        "caption_utf16_len": utf16_len(text),
        "loudness_target": {"I": LOUDNESS_I, "TP": LOUDNESS_TP, "LRA": LOUDNESS_LRA},
        "loudness_measured_before": measured,
        "ffprobe": ffprobe_json(out_video),
        "warnings": warnings,
    }
    files["manifest"].write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ExportResult(folder=folder, files=files, caption_len=utf16_len(text), loudness=measured, warnings=warnings)
