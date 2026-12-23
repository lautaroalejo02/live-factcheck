"""Command line: `factclip analyze | review | render | run | discover | queue | scout | sources | export`. See clip/README.md."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from pydantic import ValidationError

from factclip.cards import ALLOWED_LABELS, CardsFile, advisories, label_suggestion, load_cards, save_cards
from factclip.selection import VIDEO_MIN_CONFIDENCE
from factclip.transcript import load_transcript, save_transcript


def _ms(value: int) -> str:
    return f"{value // 60000}:{value % 60000 / 1000:04.1f}"


def default_workdir(video: Path) -> Path:
    return video.with_name(f"{video.stem}-factclip")


DEFAULT_QUEUE = "factclip-queue/queue.json"


def _queue_item(args: argparse.Namespace):
    """The queue item named by --item, or None. Raises SystemExit with a message on a bad id."""

    if not getattr(args, "item", None):
        return None
    from factclip.queue import load_queue

    queue_path = Path(args.queue)
    if not queue_path.exists():
        raise SystemExit(f"queue not found: {queue_path} (run factclip discover, or pass --queue)")
    try:
        return load_queue(queue_path).get(args.item)
    except KeyError as exc:
        raise SystemExit(str(exc.args[0])) from None


def resolve_clip(args: argparse.Namespace):
    """(video to analyze, original video, queue item, trim dict). Cuts the clip when --start/--end is given."""

    from factclip.reference import parse_time, trim

    item = _queue_item(args)
    original = args.video or (item.clip_path if item else "")
    if not original:
        raise SystemExit("give a video path, or set clip_path on the queue item (factclip queue set ID --clip PATH)")
    original_path = Path(original).expanduser()
    start = args.start if args.start is not None else (item.start if item else "")
    end = args.end if args.end is not None else (item.end if item else "")
    if not start and not end:
        return original_path, original_path, item, {}
    try:
        start_ms = parse_time(start) if start else 0
        end_ms = parse_time(end) if end else None
    except ValueError as exc:
        raise SystemExit(f"bad --start/--end: {exc}") from None
    if end_ms is not None and end_ms <= start_ms:
        raise SystemExit("--end must be after --start")
    workdir = Path(args.workdir) if getattr(args, "workdir", None) else (
        Path(args.out).parent if getattr(args, "out", None) else default_workdir(original_path)
    )
    label = f"{start_ms // 1000}s-{end_ms // 1000}s" if end_ms is not None else f"{start_ms // 1000}s-end"
    out = (workdir / f"{original_path.stem}-{label}.mp4").resolve()
    print(f"trimming {original_path} to {start or '0'}..{end or 'end'} -> {out}")
    trim(original_path, out, start_ms, end_ms)
    trim_info = {"start_ms": start_ms} | ({"end_ms": end_ms} if end_ms is not None else {})
    return out, original_path, item, trim_info


def cmd_analyze(args: argparse.Namespace) -> int:
    from live_factcheck.config import Settings

    from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable

    from factclip.analyze import analyze, prepare_for_video
    from factclip.media import MediaError
    from factclip.selection import VIDEO_MIN_CONFIDENCE, context_from_item

    try:
        video, original, item, trim_info = resolve_clip(args)
    except MediaError as exc:
        print(f"analyze failed: {exc}", file=sys.stderr)
        return 1
    out = Path(args.out) if args.out else default_workdir(original) / "cards.json"
    if out.exists() and not args.force:
        print(f"{out} exists; pass --force to overwrite it (your review edits would be lost)", file=sys.stderr)
        return 2
    transcript = load_transcript(args.transcript) if args.transcript else None
    scouted = item.scout.transcript if item is not None and item.scout is not None else ""
    if transcript is None and scouted and Path(scouted).is_file() and args.start is None and args.end is None:
        # The scout window's transcript: same words, times already shifted to the trimmed clip.
        print(f"using the scout window transcript {scouted} (no speech-to-text)")
        transcript = load_transcript(scouted)
    settings = Settings()
    # Built before analyze: the context shapes claim extraction and the evidence check, so it
    # cannot wait until the cards exist. With --item the empty fields default from the item.
    context = context_from_item(
        item, speaker=getattr(args, "speaker", None), speaker_short=getattr(args, "speaker_short", None),
        role=getattr(args, "speaker_role", None),
        date=getattr(args, "date", None), event=getattr(args, "event", None),
        country=getattr(args, "country", None), term_start=getattr(args, "term_start", None),
        note=getattr(args, "context", None),
    )
    min_confidence = getattr(args, "min_confidence", None)
    min_confidence = VIDEO_MIN_CONFIDENCE if min_confidence is None else min_confidence
    print(f"context for the checks: {describe_context(context)}")
    try:
        result = asyncio.run(
            analyze(video, settings=settings, transcript=transcript, providers=args.providers,
                    ledger_path=args.ledger, context=context,
                    primary_source=getattr(args, "primary_source", True), asr=getattr(args, "asr", None))
        )
    except (ProviderNotConfigured, ProviderUnavailable, MediaError) as exc:
        print(f"analyze failed: {exc}", file=sys.stderr)
        if isinstance(exc, ProviderNotConfigured):
            print("set the key in the environment or .env, or pass --transcript FILE", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    if item is not None and item.origin == "scout":
        from factclip.queue import update_item

        print(f"queue item {item.id} is a scouted moment: no published check to link")
        update_item(args.queue, item.id, status="analyzed", clip_path=str(original), workdir=str(out.parent.resolve()),
                    start=args.start if args.start is not None else item.start,
                    end=args.end if args.end is not None else item.end)
    elif item is not None:
        from factclip.queue import update_item
        from factclip.reference import attach_reference

        matched = attach_reference(result.cards, item, queue_path=str(Path(args.queue).resolve()), trim=trim_info)
        result.warnings[:] = result.cards.warnings
        print(f"linked to Chequeado check {item.id} ({item.rating_label or 'no rating'}); "
              + (f"matching card: {matched}" if matched else "no card matched the checked statement"))
        update_item(args.queue, item.id, status="analyzed", clip_path=str(original), workdir=str(out.parent.resolve()),
                    start=args.start if args.start is not None else item.start,
                    end=args.end if args.end is not None else item.end)
    result.warnings.extend(
        asyncio.run(
            prepare_for_video(
                result.cards, settings=settings, context=context,
                max_cards=getattr(args, "max_cards", None), min_confidence=min_confidence,
            )
        )
    )
    save_cards(result.cards, out)
    save_transcript(result.transcript, out.with_name("transcript.json"))
    print(f"wrote {out} ({len(result.cards.cards)} cards) and {out.with_name('transcript.json')}")
    for warning in result.warnings:
        print(f"warning: {warning}")
    return 0


def describe_context(context) -> str:
    """One line for the operator: what the checks will know about who said it and when."""

    parts = [
        ("speaker", context.speaker), ("short name", context.speaker_short), ("role", context.speaker_role), ("date", context.date), ("event", context.event),
        ("country", context.country), ("term start", context.term_start), ("note", context.note),
    ]
    given = [f"{label}: {value}" for label, value in parts if value.strip()]
    return "; ".join(given) if given else "none (pass --speaker, --date, ... so claims name whose term and which period)"


def _queue_status(cards: CardsFile, status: str, **fields: str) -> None:
    ref = cards.reference
    if ref is None or not ref.queue_path:
        return
    from factclip.queue import update_item

    if update_item(ref.queue_path, ref.item_id, status=status, **fields) is not None:
        print(f"queue: {ref.item_id} -> {status}")


def picture_notes_for(cards: CardsFile, video: Path | None) -> list[str]:
    from factclip.picture import picture_notes

    if video is None and cards.video.path:
        video = Path(cards.video.path)
    return picture_notes(cards, video)


def print_cut(cards: CardsFile) -> None:
    """Where the video starts and ends in the source, what is cut and why (A1)."""

    from factclip.cut import outside_cut

    cut = cards.cut
    print("cut (edit `cut` in cards.json: in_ms, out_ms; \"enabled\": false plays the whole clip):")
    if cut is None:
        print("  none: the whole clip plays (no words or no included card to build it from)\n")
        return
    state = "" if cut.enabled else "  (DISABLED: the whole clip plays)"
    print(f"  source {_ms(cut.in_ms)}-{_ms(cut.out_ms)} ({(cut.out_ms - cut.in_ms) / 1000:.1f} s of speech), "
          f"built around {cut.card or 'the lead card'}, {cut.method}{state}")
    for reason in cut.reasons:
        print(f"  - {reason}")
    if cut.kept_clause:
        print("  KEPT CLAUSE: the out point keeps a clause that qualifies the claim; the export caption carries the full quote")
    for card in outside_cut(cards):
        print(f"  {card.id} is outside the cut and will not be in the video")
    print()


def print_review(cards: CardsFile, video: Path | None = None) -> None:
    print(f"video: {cards.video.path or '(unknown)'}  {cards.video.width}x{cards.video.height}  {_ms(cards.video.duration_ms)}")
    if cards.reference:
        ref = cards.reference
        print(f"chequeado:  {ref.rating_label or 'no rating'}  \"{ref.statement}\"  ({ref.speaker or 'speaker unknown'})")
        print(f"            {ref.url}  [{ref.item_id}]" + (f"  trimmed {ref.trim}" if ref.trim else ""))
    if cards.providers:
        print("made with: " + ", ".join(f"{key}={value}" for key, value in cards.providers.items()))
    print(f"context:    {describe_context(cards.context)}")
    for warning in cards.warnings:
        print(f"analyze warning: {warning}")
    print()
    for card in sorted(cards.cards, key=lambda card: card.start_ms):
        state = "reviewed" if card.reviewed else "NOT REVIEWED"
        if not card.include:
            state = "dropped (include: false)"
        speaker = cards.speakers.get(card.speaker_id) or card.speaker_id
        print(f"[{card.id}] {_ms(card.start_ms)}-{_ms(card.end_ms)}  {card.word} ({card.verdict})  ({state})")
        print(f"  speaker:     {speaker}")
        print(f"  quote:       \"{card.quote}\"")
        if card.claim:
            print(f"  claim:       {card.claim}")
        print(f"  on screen:   {card.explanation}  ({len(card.explanation)} chars)")
        if len(ALLOWED_LABELS[card.verdict]) > 1:
            print(f"  label:       {card.word}  (allowed for {card.verdict}: {', '.join(ALLOWED_LABELS[card.verdict])})")
        suggestion = label_suggestion(card)
        if suggestion:
            print(f"  SUGGESTION:  {suggestion.split(': ', 1)[1]}")
        if card.pipeline_explanation and card.pipeline_explanation != card.explanation:
            print(f"  full check:  {card.pipeline_explanation}")
        if card.copy_note:
            print(f"  copy:        {card.copy_note}")
        if card.selection:
            print(f"  selection:   {card.selection}")
        print_primary_source(card)
        for source in card.sources:
            print(f"  source:      {source.name}  {source.url}")
        if card.external is not None:
            ext = card.external
            mapped = ext.verdict or "no equivalent"
            if ext.verdict is None:
                agreement = "COMPARE BY HAND"
            elif ext.verdict != card.verdict:
                agreement = "DISAGREES with the tool"
            elif not ext.clean:
                agreement = "roughly agrees (not a one-to-one label)"
            else:
                agreement = "agrees"
            print(f"  {ext.publisher.lower()}:   {ext.label} (~{mapped})  tool: {card.verdict}  -> {agreement}")
        if card.topic:
            print(f"  topic:       {card.topic}")
        if card.excerpt:
            print(f"  excerpt:     {card.excerpt}")
        if card.compare is not None:
            c = card.compare
            print(f"  compare:     said {c.said} / data {c.data} {c.unit} ({c.period or 'no period'}; {c.source or 'no source'})")
        if card.include:
            from factclip import editorial

            ba = editorial.before_after(card)
            shown = editorial.pair(card)
            if ba:
                print(f"  video fact:  {ba['before']['period']}: {ba['before']['value']} / "
                      f"{ba['after']['period']}: {ba['after']['value']}  (before/after)")
            elif shown:
                print(f"  video fact:  {shown['unit']} / Dijo {shown['said']} / El dato {shown['data']}")
            else:
                print(f"  video fact:  {' / '.join(editorial.fact_lines(card.explanation))}")
            problem = editorial.before_after_problem(card)
            if problem:
                print(f"  before/after: {problem}")
            if card.fact_variant:
                print(f"  variant:     {card.fact_variant} (by rule: a spoken figure -> said_vs_data; a change without one -> before_after)")
            if card.before_after is not None and card.before_after.baseline:
                print(f"  baseline:    {card.before_after.baseline}")
            if card.before_after is not None and card.before_after.needs_confirmation:
                print("  CONFIRM:     the evidence dates a value differently: " + " | ".join(card.before_after.alternatives))
            context = editorial.context_line(card)
            if context:
                print(f"  context:     {context}  (later data, never the basis of the verdict; empty `context_beat.text` turns it off)")
            print(f"  source line: {editorial.credit_line(card) or 'MISSING (final render refused; a draft shows Falta la fuente)'}")
        if card.confidence is not None:
            print(f"  pipeline:    confidence {card.confidence:.2f}, escalated {card.escalated}")
        if card.evidence_dates:
            print(f"  evidence:    dated {', '.join(card.evidence_dates)}")
        for flag in card.period_flags:
            label = "PERIOD NOT CONFIRMED" if card.include else "period (dropped card)"
            print(f"  {label}: {flag}")
        print()
    print_cut(cards)
    print_copy(cards)
    print_framing(cards)
    print_length(cards)
    notes = advisories(cards)
    notes += picture_notes_for(cards, video)
    if notes:
        print("check before publishing:")
        for note in notes:
            print(f"  - {note}")
    pending = cards.unreviewed()
    print(f"\n{len(cards.included())} card(s) will be rendered, {len(pending)} not reviewed yet.")


def print_primary_source(card) -> None:
    """Who produced the fact, the document, whether its figure was confirmed, and who reported it."""

    primary = card.primary_source
    if primary is None:
        return
    if not primary.name.strip():
        print("  primary:     none identified (the source line credits the intermediary)")
    else:
        status = "VERIFIED (figure found on the primary domain)" if primary.verified else "UNVERIFIED"
        if not primary.verified:
            status += " (primary page found, figure not in its snippet)" if primary.url else " (cited via the intermediary only)"
        print(f"  primary:     {primary.name}  {status}")
        if primary.document:
            print(f"  document:    {primary.document}")
        details = [f"period {primary.period}" if primary.period else "", f"figure {primary.figure}" if primary.figure else "",
                   f"dated {primary.date}" + (" (AFTER the statement)" if primary.after_statement else "") if primary.date else ""]
        if any(details):
            print(f"  data:        {'; '.join(d for d in details if d)}")
        print(f"  primary url: {primary.url or '(none found; never invented)'}")
        print(f"  found by:    {primary.method or 'unknown'}" + (", primary-domain search ran" if primary.searched else ""))
        for note in primary.notes:
            print(f"  primary note: {note}")
    for via in card.intermediaries:
        print(f"  via:         {via.name}  {via.url}")


def print_copy(cards: CardsFile) -> None:
    """The on-screen copy render will use (editorial fields, or the template when empty)."""

    from factclip import editorial

    included = cards.included()
    print("on-screen copy (edit `editorial` and `context` in cards.json; empty fields use these templates):")
    mark = " ".join(cards.editorial.series_mark.split()).upper()
    strip = " ".join(part for part in (f"[{mark}]" if mark else "", editorial.identity_line(cards)) if part)
    print(f"  identity:    {strip or '(empty: pass --speaker and --date)'}"
          + (f" / {editorial.event_line(cards)}" if editorial.event_line(cards) else "")
          + (f" / {editorial.flag_text(cards)}" if editorial.flag_text(cards) else ""))
    if included:
        shown = editorial.opening(cards)
        print(f"  opening:     {shown['style']} (editorial.hook_style){'' if cards.editorial.hook else ' (hook: false, no large opening)'}")
        print(f"  claim:       {editorial.claim_kicker(cards)} {editorial.OPEN_QUOTE}{editorial.headline(cards)}{editorial.CLOSE_QUOTE}"
              + ("  (editorial.headline)" if cards.editorial.headline.strip() else "  (template)"))
        print(f"  question:    {editorial.hook_question(cards) if cards.editorial.hook_question.strip() else editorial.default_question(cards)}"
              "  (for hook_style: question)")
        cover_at = f"{cards.editorial.cover_ms / 1000:.2f} s (editorial.cover_ms)" if cards.editorial.cover_ms is not None else "near the end of the lead quote"
        print(f"  cover:       frame at {cover_at}; strip, claim and verdict")
    print()


def print_framing(cards: CardsFile) -> None:
    """Where the crop lands: the tool cannot see faces, so the reviewer checks this."""

    from factclip.timeline import CANVAS_H, CANVAS_W, EYE_TARGET, FACE_SAFE, placement_for

    framing = cards.framing
    w, h = cards.video.width, cards.video.height
    p = placement_for(w, h, framing)
    x0, y0, x1, y1 = p.visible_source(w, h)
    fx0, fy0 = p.canvas_to_source(FACE_SAFE.x, FACE_SAFE.y)
    fx1, fy1 = p.canvas_to_source(FACE_SAFE.right, FACE_SAFE.bottom)
    print("framing (edit `framing` in cards.json; the tool cannot detect faces):")
    print(f"  mode {framing.mode}, eye point at x {framing.focus_x:.2f}, y {framing.focus_y:.2f} of the source "
          f"({framing.focus_x * w:.0f}, {framing.focus_y * h:.0f} px)")
    print(f"  {w}x{h} scaled x{p.scale:.3f} to {p.w}x{p.h}; on screen: source x {x0:.0f}-{x1:.0f}, y {y0:.0f}-{y1:.0f}"
          + ("  (over a blurred fill)" if p.blur else ""))
    ex, ey = p.eye
    notes = []
    if p.mode != "contain":
        if abs(ex - EYE_TARGET[0]) > 2:
            notes.append(f"x is held by the {'left' if ex < EYE_TARGET[0] else 'right'} edge of the source")
        if abs(ey - EYE_TARGET[1]) > 2:
            notes.append("y follows the source: it already fills the frame height" if p.h <= CANVAS_H + 1 and p.y == 0
                         else f"y is held by the {'top' if ey < EYE_TARGET[1] else 'bottom'} edge of the source")
    target = "; ".join(notes) or "on target"
    print(f"  the eye point lands at ({ex:.0f}, {ey:.0f}) on the 1080x1920 frame; the target is {EYE_TARGET} ({target})")
    print(f"  keep the whole head inside source x {max(0, fx0):.0f}-{min(w, fx1):.0f}, y {max(0, fy0):.0f}-{min(h, fy1):.0f} "
          f"(frame x {FACE_SAFE.x}-{FACE_SAFE.right}, y {FACE_SAFE.y}-{FACE_SAFE.bottom}); "
          "`factclip review --preview` writes a still with that box")
    if p.mode == "fill" and (x1 - x0) < w * 0.6:
        print("  a second person, a sign or an on-screen caption outside that window is cut: "
              "use \"mode\": \"fit\" or \"contain\" if it matters")
    print()


def print_length(cards: CardsFile) -> None:
    """The video second by second, before rendering (A12): strip, claim, verdict, fact, context,
    final card, total length and silent time."""

    from factclip.timeline import build_timeline, describe_structure

    print("structure (output seconds):")
    timeline = build_timeline(cards, draft=bool(cards.unreviewed()))
    for line in describe_structure(timeline):
        print(f"  {line}")
    print()


def write_preview(cards: CardsFile, cards_path: Path, video: Path) -> Path:
    """A PNG of the lead finding's neutral still as framed, with the face box and the platform zones."""

    import subprocess

    from factclip.media import require
    from factclip.render import place_filter
    from factclip.timeline import FACE_SAFE, build_timeline

    timeline = build_timeline(cards, draft=True)
    out = cards_path.with_name("framing.png")
    zones = "".join(
        f",drawbox=x={x}:y={y}:w={bw}:h={bh}:color=red@0.25:t=fill"
        for x, y, bw, bh in ((0, 0, 1080, 180), (0, 1500, 1080, 420), (0, 180, 60, 1320), (900, 180, 180, 1320))
    )
    face = f",drawbox=x={FACE_SAFE.x}:y={FACE_SAFE.y}:w={FACE_SAFE.w}:h={FACE_SAFE.h}:color=lime@0.9:t=6"
    eye = f",drawbox=x={round(timeline.placement.eye[0]) - 9}:y={round(timeline.placement.eye[1]) - 9}:w=18:h=18:color=yellow:t=fill"
    frame = timeline.cover_source_frame
    chain = (
        f"[0:v]fps={timeline.fps},trim=start_frame={frame}:end_frame={frame + 1},setpts=PTS-STARTPTS[src];"
        + place_filter(timeline.placement) + f";[placed]format=rgb24{zones}{face}{eye}[v]"
    )
    result = subprocess.run(
        [require("ffmpeg"), "-y", "-v", "error", "-i", str(video), "-filter_complex", chain, "-map", "[v]",
         "-frames:v", "1", "-update", "1", str(out)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise SystemExit(f"could not write the framing preview: {result.stderr.strip()[-300:]}")
    return out


def write_narration(cards: CardsFile, cards_path: Path) -> None:
    """narration.txt next to cards.json: a script for an optional recorded voice (A10)."""

    from factclip import narration
    from factclip.timeline import build_timeline

    if not cards.included():
        return
    timeline = build_timeline(cards, draft=True)
    first = next((beat for beat in timeline.beats if not beat.final), None)
    room = (timeline.total_frames - first.d) / timeline.fps if first else None
    out = narration.write(cards, cards_path.with_name("narration.txt"), room)
    print(f"narration script (optional voice track, record it yourself): {out}")
    print(f"  {narration.script(cards)}")


def cmd_review(args: argparse.Namespace) -> int:
    path = Path(args.cards)
    try:
        cards = load_cards(path)
    except ValidationError as exc:
        print(f"{path} is not valid:\n{exc}", file=sys.stderr)
        return 1
    video_arg = Path(args.video) if getattr(args, "video", None) else None
    print_review(cards, video_arg)
    write_narration(cards, path)
    if getattr(args, "preview", False):
        video = Path(args.video) if getattr(args, "video", None) else Path(cards.video.path)
        if not video.is_file():
            print(f"video not found for the preview: {video} (pass --video)", file=sys.stderr)
            return 1
        print(f"wrote {write_preview(cards, path, video)} (green: keep the head inside; red: platform UI)")
    if not args.approve:
        return 0
    pending = cards.unreviewed()
    if not pending:
        print("nothing to approve")
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print("refusing to approve without a terminal; pass --yes after reading the cards", file=sys.stderr)
            return 2
        answer = input(f"Mark {len(pending)} card(s) as reviewed? You checked quotes, verdicts and sources. Type 'yes': ")
        if answer.strip().lower() != "yes":
            print("not approved")
            return 1
    for card in pending:
        card.reviewed = True
    save_cards(cards, path)
    print(f"marked {len(pending)} card(s) reviewed in {path}")
    _queue_status(cards, "reviewed")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    from factclip.media import MediaError
    from factclip.render import NothingToRender, RenderRefused, render

    video = Path(args.video)
    cards_path = Path(args.cards)
    out = Path(args.out) if args.out else cards_path.with_name("draft.mp4" if args.draft else "final.mp4")
    try:
        stats = render(
            video,
            cards_path,
            out,
            draft=args.draft,
            keep_frames=Path(args.keep_frames) if args.keep_frames else None,
            crf=args.crf,
            preset=args.preset,
            voice=Path(args.voice) if getattr(args, "voice", None) else None,
            **motion_kwargs(args),
        )
    except NothingToRender as exc:
        print(f"nothing rendered: {exc}", file=sys.stderr)
        return 3
    except RenderRefused as exc:
        print(f"render refused: {exc}", file=sys.stderr)
        return 3
    except ValidationError as exc:
        print(f"{cards_path} is not valid:\n{exc}", file=sys.stderr)
        return 1
    except MediaError as exc:
        print(f"render failed: {exc}", file=sys.stderr)
        return 1
    if not stats.output.is_file():
        print(f"render failed: {stats.output} was not written", file=sys.stderr)
        return 1
    print(
        f"wrote {stats.output}  ({stats.frames_captured}/{stats.frames_total} frames captured in "
        f"{stats.capture_s:.1f}s with {stats.workers} browser(s), encoded in {stats.encode_s:.1f}s)"
    )
    if not args.draft:
        cards = load_cards(cards_path)
        if not cards.unreviewed():
            _queue_status(cards, "rendered")
    if stats.cover:
        print(f"wrote {stats.cover}")
    return 0


def motion_kwargs(args: argparse.Namespace) -> dict:
    return {
        "style": getattr(args, "style", "pulso"),
        "sfx": not getattr(args, "no_sfx", False),
        "cover": not getattr(args, "no_cover", False),
        "low_motion": getattr(args, "low_motion", False),
        "workers": getattr(args, "workers", None),
    }


ANALYZE_CONTEXT_KEYS = (
    "speaker", "speaker_short", "speaker_role", "date", "event", "country", "term_start", "context", "max_cards", "min_confidence",
    "asr",
)


def analyzed_video(cards: CardsFile, original: Path) -> Path:
    """The video the cards were timed against: the trimmed clip when analyze cut one.

    analyze records that file in `video.path`. Rendering the untrimmed original
    against cards made for a cut fails render's duration check.
    """

    if cards.video.path and Path(cards.video.path).is_file():
        return Path(cards.video.path)
    return original


def cmd_run(args: argparse.Namespace) -> int:
    item = _queue_item(args)
    original = Path(args.video or (item.clip_path if item else ""))
    if not str(original) or str(original) == ".":
        print("give a video path, or set clip_path on the queue item", file=sys.stderr)
        return 2
    workdir = Path(args.workdir) if args.workdir else default_workdir(original)
    cards_path = workdir / "cards.json"
    if not cards_path.exists() or args.reanalyze:
        code = cmd_analyze(
            argparse.Namespace(
                video=str(original),
                transcript=args.transcript,
                out=str(cards_path),
                force=True,
                providers=args.providers,
                ledger=args.ledger,
                queue=args.queue,
                item=args.item,
                start=args.start,
                end=args.end,
                workdir=str(workdir),
                **{key: getattr(args, key, None) for key in ANALYZE_CONTEXT_KEYS},
            )
        )
        if code:
            return code
    else:
        print(f"using existing {cards_path} (pass --reanalyze to redo it)")
    print()
    code = cmd_review(argparse.Namespace(cards=str(cards_path), approve=False, yes=False))
    if code:
        return code
    cards = load_cards(cards_path)
    if not cards.included():
        from factclip.render import NOTHING_TO_RENDER

        print(f"\nnothing rendered: {NOTHING_TO_RENDER}")
        return 0
    video = analyzed_video(cards, original)
    draft = bool(cards.unreviewed())
    if draft:
        print("\nrendering a watermarked DRAFT: edit cards.json, set \"reviewed\": true on each card you checked")
        print(f"(or run: factclip review {cards_path} --approve), then run this command again for the final video.")
    out = workdir / ("draft.mp4" if draft else "final.mp4")
    print(f"rendering {video} -> {out}")
    return cmd_render(
        argparse.Namespace(
            video=str(video), cards=str(cards_path), out=str(out), draft=draft, keep_frames=None, crf=args.crf, preset=args.preset,
            voice=None,
            **{key: getattr(args, key) for key in ("style", "no_sfx", "no_cover", "low_motion", "workers")},
        )
    )


def cmd_discover(args: argparse.Namespace) -> int:
    from factclip.discover import BASE_URL, discover
    from factclip.polite import FetchError, PoliteClient

    queue_path = Path(args.queue)
    client = PoliteClient(
        BASE_URL,
        Path(args.cache) if args.cache else queue_path.parent / ".cache",
        max_requests=args.max_requests,
        min_interval_s=args.interval,
        offline=args.offline,
        log=lambda message: print(f"  {message}"),
    )
    try:
        result = discover(queue_path, client, article_fetches=args.articles, archives=tuple(args.archive if args.archive is not None else ['frases']))
    except FetchError as exc:
        print(f"discover stopped: {exc}", file=sys.stderr)
        return 1
    print(
        f"{result.checks_seen} check(s) read ({result.skipped_non_checks} non-check notes skipped); "
        f"{result.added} new, {result.refreshed} refreshed. {result.requests} request(s), {result.cache_hits} from cache."
    )
    for note in result.notes:
        print(f"note: {note}")
    print(f"wrote {queue_path} and {queue_path.with_suffix('.md')}\n")
    _print_queue(result.queue.items[: args.show])
    return 0


def _print_queue(items) -> None:
    for item in items:
        if item.origin == "scout":
            print(f"[{item.id}] score {item.score}  {item.status}  scouted (no published check)")
        else:
            print(f"[{item.id}] score {item.score}  {item.status}  {item.rating_label or 'no rating'} (~{item.rating_verdict or 'none'})"
                  + ("" if item.rating_clean else "  !mapping"))
        print(f"  {item.speaker or 'speaker unknown'}: \"{item.statement or item.article_title}\"")
        if item.video_links:
            print(f"  video: {item.video_links[0].url} ({item.video_links[0].platform} {item.video_links[0].kind})")
        elif item.search_links:
            print(f"  search: {item.search_links[0].url}")
        if item.clip_path:
            print(f"  clip: {item.clip_path}" + (f"  {item.start}-{item.end} s" if item.start or item.end else ""))
        for flag in item.flags:
            print(f"  ! {flag}")
        if item.scout and item.scout.run_command:
            print(f"  make it: {item.scout.run_command}")
        if item.article_url:
            print(f"  {item.article_url}")


def cmd_queue(args: argparse.Namespace) -> int:
    from factclip.queue import STATUS_ORDER, load_queue, save_queue, now_iso, VideoLink
    from factclip.discover import classify_link, write_markdown

    queue_path = Path(args.queue)
    if not queue_path.exists():
        print(f"queue not found: {queue_path} (run factclip discover)", file=sys.stderr)
        return 1
    queue = load_queue(queue_path)
    if args.queue_command == "list":
        items = [item for item in queue.items if not args.status or item.status == args.status]
        _print_queue(items)
        return 0
    try:
        item = queue.get(args.id)
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 1
    if args.clip is not None:
        clip = Path(args.clip).expanduser()
        if args.clip and not clip.is_file():
            print(f"clip not found: {clip}", file=sys.stderr)
            return 1
        item.clip_path = str(clip.resolve()) if args.clip else ""
        if args.clip and STATUS_ORDER.index(item.status) < STATUS_ORDER.index("clip_saved"):
            item.status = "clip_saved"
    if args.video_url is not None:
        item.video_url = args.video_url
        link = classify_link(args.video_url) if args.video_url else None
        if link and link.url not in {existing.url for existing in item.video_links}:
            item.video_links.append(link.model_copy(update={"where": "manual"}))
        elif args.video_url and not link:
            item.video_links.append(VideoLink(url=args.video_url, platform="other", kind="video", where="manual"))
        if STATUS_ORDER.index(item.status) < STATUS_ORDER.index("video_found"):
            item.status = "video_found"
    for name in ("start", "end", "notes", "post_url"):
        value = getattr(args, name)
        if value is not None:
            setattr(item, name, value)
    if args.post_url:
        item.status = "posted"
    if args.status:
        item.status = args.status  # explicit: may move backwards
    item.updated_at = now_iso()
    save_queue(queue, queue_path)
    write_markdown(queue, queue_path.with_suffix(".md"))
    _print_queue([item])
    return 0


def _scout_context(args: argparse.Namespace):
    from factclip.selection import context_from_item

    return context_from_item(
        None, speaker=args.speaker, speaker_short=args.speaker_short, role=args.speaker_role, date=args.date,
        event=args.event, country=args.country, term_start=args.term_start, note=args.context,
    )


def cmd_scout(args: argparse.Namespace) -> int:
    from live_factcheck.config import Settings
    from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable

    from factclip.media import MediaError
    from factclip.scout import ScoutOptions, ScoutStopped, add_to_queue, load_scout, ms_label, run_scout, scout_dir

    video = Path(args.video).expanduser()
    if not video.is_file():
        print(f"file not found: {video}", file=sys.stderr)
        return 1
    workdir = Path(args.workdir) if args.workdir else scout_dir(video)
    if args.check and args.no_api:
        print("--check needs the API pass; drop --no-api", file=sys.stderr)
        return 2
    if args.check > 5:
        print("--check is capped at 5 (each check is a search, a judgment and an escalation)", file=sys.stderr)
        return 2
    context = _scout_context(args)
    print(f"context: {describe_context(context)}")
    transcript = load_transcript(args.transcript) if args.transcript else None
    options = ScoutOptions(cap=args.cap, check=args.check, api=not args.no_api, dry_run=args.dry_run,
                           min_score=args.min_score, queue_path=args.queue, program=args.program)
    try:
        scout = asyncio.run(run_scout(
            video, settings=Settings(), context=context, options=options, asr=args.asr, workdir=workdir,
            transcript=transcript, transcript_label=str(Path(args.transcript).resolve()) if args.transcript else "",
            refresh=args.retranscribe,
        ))
    except ScoutStopped as exc:
        print(str(exc))
        return 0
    except (ProviderNotConfigured, ProviderUnavailable, MediaError) as exc:
        print(f"scout failed: {exc}", file=sys.stderr)
        return 1
    print()
    shown = scout.candidates[: args.show]
    for c in shown:
        tag = f"  [Chequeado {c.queue_match.id}: {c.queue_match.rating_label or 'checked'}]" if c.queue_match else ""
        print(f"{c.rank:>2}. [{c.id}] {ms_label(c.start_ms)}  score {c.score:g}  {c.status}{tag}")
        print(f"    «{c.text}»")
        if c.language_warning:
            print(f"    ! LANGUAGE: {c.language_warning}")
        if c.standalone_claim and c.standalone_claim != c.text:
            print(f"    claim: {c.standalone_claim}")
        print(f"    why: {'; '.join(c.reasons)}")
        if c.check:
            print(f"    preliminary check: {c.check.verdict} ({c.check.confidence:.2f})")
        if c.duplicates:
            print(f"    also said at: {', '.join(ms_label(d.start_ms) for d in c.duplicates)}")
        w = c.window
        print(f"    window {ms_label(w.start_ms)}-{ms_label(w.end_ms)} ({(w.end_ms - w.start_ms) / 1000:.1f} s)"
              + (f"  ! {w.note}" if w.note else ""))
        print(f"    {c.run_command}")
    if len(scout.candidates) > len(shown):
        print(f"... {len(scout.candidates) - len(shown)} more in the files")
    mixed = [c.id for c in scout.candidates if c.language_warning]
    if mixed:
        print(f"\n{len(mixed)} candidate(s) look language-mixed (listen before running them): {', '.join(mixed)}")
    if args.dry_run:
        print("\ndry run: nothing written, no API call made")
        return 0
    print(f"\nwrote {workdir / 'candidates.json'} and {workdir / 'candidates.md'} ({len(scout.candidates)} candidates)")
    if args.add:
        ids = [part.strip() for value in args.add for part in value.split(",") if part.strip()]
        try:
            for line in add_to_queue(load_scout(workdir / "candidates.json"), ids, args.queue, status=args.add_status):
                print(f"queue: {line}")
        except KeyError as exc:
            print(exc.args[0], file=sys.stderr)
            return 1
        print(f"queue: wrote {args.queue} and {Path(args.queue).with_suffix('.md')}")
    return 0


def cmd_sources(args: argparse.Namespace) -> int:
    from factclip.sources import load_sources, print_sources

    try:
        sources = load_sources(args.file)
    except (OSError, ValueError) as exc:
        print(f"could not read the sources file: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(sources.model_dump_json(indent=2))
        return 0
    print_sources(sources, only=args.id)
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    from factclip.export import ExportRefused, export
    from factclip.media import MediaError

    target = Path(args.target)
    cards_path = target / "cards.json" if target.is_dir() else target
    if not cards_path.is_file():
        print(f"cards.json not found at {cards_path}", file=sys.stderr)
        return 1
    video = Path(args.video) if args.video else cards_path.with_name("final.mp4")
    try:
        cards = load_cards(cards_path)
    except ValidationError as exc:
        print(f"{cards_path} is not valid:\n{exc}", file=sys.stderr)
        return 1
    topics: list[str] = []
    if cards.reference and cards.reference.queue_path and Path(cards.reference.queue_path).exists():
        from factclip.queue import load_queue

        try:
            topics = load_queue(cards.reference.queue_path).get(cards.reference.item_id).topics
        except KeyError:
            pass
    cover_at = None
    if args.cover_at:
        from factclip.reference import parse_time

        cover_at = parse_time(args.cover_at)
    try:
        result = export(cards_path, video, Path(args.out), name=args.name or "", cover_at_ms=cover_at, topics=topics, force=args.force)
    except ExportRefused as exc:
        print(f"export refused: {exc}", file=sys.stderr)
        return 3
    except MediaError as exc:
        print(f"export failed: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {result.folder}/")
    for key, path in result.files.items():
        print(f"  {key:9} {path.name}")
    if result.loudness:
        print(f"  loudness before: {result.loudness.get('input_i')} LUFS, true peak {result.loudness.get('input_tp')} dBTP")
    print(f"  caption: {result.caption_len} UTF-16 units")
    for warning in result.warnings:
        print(f"warning: {warning}")
    print("read checklist.md before posting.")
    _queue_status(cards, "rendered", export_dir=str(result.folder.resolve()))
    return 0


def _confidence(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number") from None
    if not 0 <= number <= 1:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="factclip", description="Fact-check a local video clip and render a vertical debunk video.")
    sub = parser.add_subparsers(dest="command", required=True)

    def pipeline_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--transcript", help="use this transcript JSON instead of calling speech-to-text")
        p.add_argument("--asr", choices=["local", "whisper", "parakeet", "elevenlabs"], default=None,
                       help="speech-to-text for the clip: local (LOCAL_ASR_ENGINE, default whisper), whisper "
                            "(Spanish forced, free), parakeet (faster, free, can drift into English) or elevenlabs "
                            "(paid, diarized); default FILE_ASR_PROVIDER, else elevenlabs")
        p.add_argument("--providers", choices=["auto", "mock", "live"], default="auto",
                       help="auto: live lanes when TRIAGE_PROVIDER is not mock (default)")
        p.add_argument("--ledger", default=":memory:", help="DuckDB file for the claim cache (default: in memory)")
        p.add_argument("--speaker", help="display name of the main speaker (with --item: the item's speaker)")
        p.add_argument("--speaker-short", dest="speaker_short",
                       help="the name on the identity strip, e.g. \"MILEI\" (default: the last word of --speaker)")
        p.add_argument("--speaker-role", help="role of the speaker, e.g. \"presidente\" (for the checks)")
        p.add_argument("--date", help="when it was said (YYYY-MM-DD or free text; with --item: the item's date)")
        p.add_argument("--event", help="where it was said, e.g. \"cadena nacional\"")
        p.add_argument("--country", help="where the speaker holds office, e.g. \"Argentina\"")
        p.add_argument("--term-start", dest="term_start",
                       help="when the speaker's term or government began, as you want it written (e.g. \"diciembre de 2023\"); "
                            "never guessed: without it, claims name the person and role but no start date")
        p.add_argument("--context", help="free-text note about the statement (who, when, which term), sent to the "
                       "claim extraction, the evidence judge and the escalation step as written (with --item: the "
                       "item's own context sentence when it is longer than 40 characters)")
        p.add_argument("--min-confidence", dest="min_confidence", type=_confidence, default=None,
                       help=f"cards below this confidence are not included by default (default {VIDEO_MIN_CONFIDENCE}); "
                            "the reason goes to the card's `selection`")
        p.add_argument("--no-primary-source", dest="primary_source", action="store_false",
                       help="skip the primary-source step (who produced each fact, and the link to their document); "
                            "the source line then names the first source")
        p.add_argument("--max-cards", type=int,
                       help="findings included by default (default: about 3 per 45 s); the rest stay in cards.json")

    def queue_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--queue", default=DEFAULT_QUEUE, help=f"queue file (default: {DEFAULT_QUEUE})")
        p.add_argument("--item", help="queue item id (chq-...): links the Chequeado check; the video defaults to its clip_path")
        p.add_argument("--start", help="use the clip from this time (seconds or m:ss); trims with ffmpeg")
        p.add_argument("--end", help="use the clip up to this time (seconds or m:ss)")

    def encode_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--crf", type=int, default=20, help="x264 quality, lower is better (default 20)")
        p.add_argument("--preset", default="medium", help="x264 preset (default medium)")
        motion_options(p)

    def motion_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--style", choices=["pulso", "indice", "noche"], default="pulso",
                       help="series look: pulso (lime accent, default), indice (paper accents, lime underline), "
                            "noche (peach accents, darker middle)")
        p.add_argument("--no-sfx", action="store_true", help="do not mix the synthesized sound cues")
        p.add_argument("--no-cover", action="store_true", help="do not export the cover PNG")
        p.add_argument("--low-motion", action="store_true",
                       help="reduced motion: fixed sizes, no word pop, rise or impact scale; the evidence appears settled")
        p.add_argument("--workers", type=int, help="browsers capturing in parallel (default: half the cores, up to 6)")

    p = sub.add_parser("analyze", help="video -> cards.json (+ transcript.json)")
    p.add_argument("video", nargs="?", help="local video file (optional with --item when the item has clip_path)")
    p.add_argument("-o", "--out", help="cards.json path (default: <video>-factclip/cards.json)")
    p.add_argument("--force", action="store_true", help="overwrite an existing cards.json")
    pipeline_options(p)
    queue_options(p)
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("review", help="validate and print cards.json; --approve marks cards reviewed")
    p.add_argument("cards")
    p.add_argument("--approve", action="store_true", help="mark every included card as reviewed after printing")
    p.add_argument("--yes", action="store_true", help="with --approve: do not ask")
    p.add_argument("--preview", action="store_true",
                   help="write framing.png next to cards.json: the lead still as cropped, with the face box and platform zones")
    p.add_argument("--video", help="the clip, for --preview and the picture checks (default: video.path in cards.json)")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("render", help="video + cards.json -> vertical mp4 (no API calls)")
    p.add_argument("video")
    p.add_argument("cards")
    p.add_argument("-o", "--out", help="output mp4 (default: final.mp4 or draft.mp4 next to cards.json)")
    p.add_argument("--draft", action="store_true", help="allow unreviewed cards; burns a BORRADOR watermark")
    p.add_argument("--keep-frames", help="keep the overlay PNGs in this directory")
    p.add_argument("--voice", help="a recorded narration (e.g. of narration.txt) mixed over the fact and context beats, "
                   "with the source ducked there; no synthetic voice is made")
    encode_options(p)
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("run", help="analyze (once), review summary, then render a draft or the final video")
    p.add_argument("video", nargs="?", help="local video file (optional with --item when the item has clip_path)")
    p.add_argument("--workdir", help="where cards.json and videos go (default: <video>-factclip/)")
    p.add_argument("--reanalyze", action="store_true", help="redo analyze even if cards.json exists (drops edits)")
    pipeline_options(p)
    queue_options(p)
    encode_options(p)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("discover", help="queue of video candidates from Chequeado's latest checks (few, cached requests)")
    p.add_argument("--queue", default=DEFAULT_QUEUE, help=f"queue file to create or refresh (default: {DEFAULT_QUEUE})")
    p.add_argument("--cache", help="HTTP cache directory (default: .cache next to the queue)")
    p.add_argument("--articles", type=int, default=3, help="article pages to read for ClaimReview data (default 3)")
    p.add_argument("--archive", action="append", choices=["frases", "viral"], default=None,
                   help="Chequeado archive pages to read for more checks (default: frases; repeat for both)")
    p.add_argument("--no-archive", dest="archive", action="store_const", const=[], help="read only the REST collection")
    p.add_argument("--max-requests", type=int, default=6, help="hard cap on network requests this run (default 6)")
    p.add_argument("--interval", type=float, default=1.5, help="seconds between requests, at least 1 (default 1.5)")
    p.add_argument("--offline", action="store_true", help="use only cached responses; no network")
    p.add_argument("--show", type=int, default=5, help="items to print (default 5)")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("queue", help="list the queue, or update an item (clip path, video URL, status)")
    p.add_argument("--queue", default=DEFAULT_QUEUE, help=f"queue file (default: {DEFAULT_QUEUE})")
    qsub = p.add_subparsers(dest="queue_command", required=True)
    q = qsub.add_parser("list", help="print the queue, best candidates first")
    q.add_argument("--status", choices=["new", "video_found", "clip_saved", "analyzed", "reviewed", "rendered", "posted"])
    q = qsub.add_parser("set", help="update one item")
    q.add_argument("id")
    q.add_argument("--clip", help="local path of the clip you downloaded (sets status clip_saved)")
    q.add_argument("--video-url", help="where you found the source video (sets status video_found)")
    q.add_argument("--start", help="statement start in the clip (seconds or m:ss)")
    q.add_argument("--end", help="statement end in the clip")
    q.add_argument("--notes")
    q.add_argument("--post-url", help="the published post (sets status posted)")
    q.add_argument("--status", choices=["new", "video_found", "clip_saved", "analyzed", "reviewed", "rendered", "posted"],
                   help="set the status explicitly (may move it back)")
    p.set_defaults(func=cmd_queue)

    p = sub.add_parser("export", help="reviewed final render -> TikTok-ready folder (video, cover, caption, sources, checklist)")
    p.add_argument("target", help="the workdir (with cards.json and final.mp4) or a cards.json path")
    p.add_argument("--video", help="the final render (default: final.mp4 next to cards.json)")
    p.add_argument("-o", "--out", default="exports", help="folder that receives one subfolder per video (default: exports/)")
    p.add_argument("--name", help="subfolder name (default: the queue item id, else the workdir name)")
    p.add_argument("--cover-at", help="grab the cover from the render at this time instead of the designed cover "
                   "(seconds or m:ss; default: the render's .cover.png)")
    p.add_argument("--force", action="store_true", help="replace an existing export folder")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("scout", help="find the checkable moments in a long local video (rules first, capped API)")
    p.add_argument("video", help="local video or audio file of any length")
    p.add_argument("--asr", choices=["local", "whisper", "parakeet", "elevenlabs"], default="local",
                   help="speech-to-text for the whole file: local (free, default; LOCAL_ASR_ENGINE, default whisper), "
                        "whisper, parakeet or elevenlabs (paid)")
    p.add_argument("--transcript", help="use this transcript JSON instead of transcribing")
    p.add_argument("--retranscribe", action="store_true", help="ignore the cached transcript")
    p.add_argument("--workdir", help="where the transcript and candidates go (default: <video>-scout/)")
    p.add_argument("--no-api", action="store_true", help="rules only: no API call at all")
    p.add_argument("--dry-run", action="store_true", help="print the candidates and the API plan; call nothing, write nothing")
    p.add_argument("--cap", type=int, default=25, help="candidates sent to triage and claim extraction (default 25)")
    p.add_argument("--check", type=int, default=0,
                   help="also fact-check the top N confirmed claims (at most 5; about 4 calls each; default 0)")
    p.add_argument("--min-score", dest="min_score", type=float, default=3.0, help="rule score floor (default 3)")
    p.add_argument("--show", type=int, default=10, help="candidates to print (default 10)")
    p.add_argument("--queue", default=DEFAULT_QUEUE, help=f"queue to match against and add to (default: {DEFAULT_QUEUE})")
    p.add_argument("--add", action="append", metavar="IDS",
                   help="add these candidate ids (comma-separated, or repeat) to the queue after the run")
    p.add_argument("--add-status", dest="add_status", default="clip_saved",
                   choices=["new", "video_found", "clip_saved", "analyzed", "reviewed", "rendered", "posted"],
                   help="status of the added items (default clip_saved: the file is on disk)")
    p.add_argument("--program", default="factclip", help="command name used in the printed run commands (default factclip)")
    p.add_argument("--speaker", help="who speaks (goes into the claims and the run commands)")
    p.add_argument("--speaker-short", dest="speaker_short", help="name on the identity strip")
    p.add_argument("--speaker-role", help="role, e.g. \"presidente\"")
    p.add_argument("--date", help="when it was said (YYYY-MM-DD)")
    p.add_argument("--event", help="where it was said")
    p.add_argument("--country", help="where the speaker holds office")
    p.add_argument("--term-start", dest="term_start", help="when the speaker's term began, as you want it written")
    p.add_argument("--context", help="free-text note for the prompts")
    p.set_defaults(func=cmd_scout)

    p = sub.add_parser("sources", help="official and archive places to get footage, with what their reuse terms say")
    p.add_argument("id", nargs="?", help="show one source")
    p.add_argument("--file", help="another sources JSON (default: factclip/footage_sources.json)")
    p.add_argument("--json", action="store_true", help="print the file as JSON")
    p.set_defaults(func=cmd_sources)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)
