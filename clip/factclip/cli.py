"""Command line: `factclip analyze | review | render | run`. See clip/README.md."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from pydantic import ValidationError

from factclip.cards import VERDICT_LABELS, CardsFile, advisories, load_cards, save_cards
from factclip.transcript import load_transcript, save_transcript


def _ms(value: int) -> str:
    return f"{value // 60000}:{value % 60000 / 1000:04.1f}"


def default_workdir(video: Path) -> Path:
    return video.with_name(f"{video.stem}-factclip")


def cmd_analyze(args: argparse.Namespace) -> int:
    from live_factcheck.config import Settings

    from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable

    from factclip.analyze import analyze
    from factclip.media import MediaError

    video = Path(args.video)
    out = Path(args.out) if args.out else default_workdir(video) / "cards.json"
    if out.exists() and not args.force:
        print(f"{out} exists; pass --force to overwrite it (your review edits would be lost)", file=sys.stderr)
        return 2
    transcript = load_transcript(args.transcript) if args.transcript else None
    settings = Settings()
    try:
        result = asyncio.run(
            analyze(video, settings=settings, transcript=transcript, providers=args.providers, ledger_path=args.ledger)
        )
    except (ProviderNotConfigured, ProviderUnavailable, MediaError) as exc:
        print(f"analyze failed: {exc}", file=sys.stderr)
        if isinstance(exc, ProviderNotConfigured):
            print("set the key in the environment or .env, or pass --transcript FILE", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    save_cards(result.cards, out)
    save_transcript(result.transcript, out.with_name("transcript.json"))
    print(f"wrote {out} ({len(result.cards.cards)} cards) and {out.with_name('transcript.json')}")
    for warning in result.warnings:
        print(f"warning: {warning}")
    return 0


def print_review(cards: CardsFile) -> None:
    print(f"video: {cards.video.path or '(unknown)'}  {cards.video.width}x{cards.video.height}  {_ms(cards.video.duration_ms)}")
    if cards.providers:
        print("made with: " + ", ".join(f"{key}={value}" for key, value in cards.providers.items()))
    for warning in cards.warnings:
        print(f"analyze warning: {warning}")
    print()
    for card in sorted(cards.cards, key=lambda card: card.start_ms):
        state = "reviewed" if card.reviewed else "NOT REVIEWED"
        if not card.include:
            state = "dropped (include: false)"
        speaker = cards.speakers.get(card.speaker_id) or card.speaker_id
        print(f"[{card.id}] {_ms(card.start_ms)}-{_ms(card.end_ms)}  {VERDICT_LABELS[card.verdict].upper()}  ({state})")
        print(f"  speaker:     {speaker}")
        print(f"  quote:       \"{card.quote}\"")
        if card.claim:
            print(f"  claim:       {card.claim}")
        print(f"  explanation: {card.explanation}")
        for source in card.sources:
            print(f"  source:      {source.name}  {source.url}")
        if card.topic:
            print(f"  topic:       {card.topic}")
        if card.compare is not None:
            c = card.compare
            print(f"  compare:     said {c.said} / data {c.data} {c.unit} ({c.period or 'no period'}; {c.source or 'no source'})")
        if card.confidence is not None:
            print(f"  pipeline:    confidence {card.confidence:.2f}, escalated {card.escalated}")
        print()
    print_copy(cards)
    notes = advisories(cards)
    if notes:
        print("check before publishing:")
        for note in notes:
            print(f"  - {note}")
    pending = cards.unreviewed()
    print(f"\n{len(cards.included())} card(s) will be rendered, {len(pending)} not reviewed yet.")


def print_copy(cards: CardsFile) -> None:
    """The on-screen copy render will use (editorial fields, or the template when empty)."""

    from factclip import editorial

    hook = editorial.hook_question(cards) if cards.editorial.hook and cards.included() else "(no hook)"
    print("on-screen copy (edit `editorial` in cards.json; empty fields use these templates):")
    print(f"  series:      {editorial.series(cards)}")
    print(f"  hook:        {editorial.hook_kicker(cards) or '(no kicker)'} / {hook}")
    print(f"  recap:       {editorial.recap_heading(len(cards.included()))} / {editorial.cta(cards)}")
    print()


def cmd_review(args: argparse.Namespace) -> int:
    path = Path(args.cards)
    try:
        cards = load_cards(path)
    except ValidationError as exc:
        print(f"{path} is not valid:\n{exc}", file=sys.stderr)
        return 1
    print_review(cards)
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
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    from factclip.render import RenderRefused, render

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
            **motion_kwargs(args),
        )
    except RenderRefused as exc:
        print(f"render refused: {exc}", file=sys.stderr)
        return 3
    except ValidationError as exc:
        print(f"{cards_path} is not valid:\n{exc}", file=sys.stderr)
        return 1
    print(
        f"wrote {stats.output}  ({stats.frames_captured}/{stats.frames_total} frames captured in "
        f"{stats.capture_s:.1f}s with {stats.workers} browser(s), encoded in {stats.encode_s:.1f}s)"
    )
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


def cmd_run(args: argparse.Namespace) -> int:
    video = Path(args.video)
    workdir = Path(args.workdir) if args.workdir else default_workdir(video)
    cards_path = workdir / "cards.json"
    if not cards_path.exists() or args.reanalyze:
        code = cmd_analyze(
            argparse.Namespace(
                video=str(video),
                transcript=args.transcript,
                out=str(cards_path),
                force=True,
                providers=args.providers,
                ledger=args.ledger,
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
    draft = bool(cards.unreviewed())
    if draft:
        print("\nrendering a watermarked DRAFT: edit cards.json, set \"reviewed\": true on each card you checked")
        print(f"(or run: factclip review {cards_path} --approve), then run this command again for the final video.")
    out = workdir / ("draft.mp4" if draft else "final.mp4")
    return cmd_render(
        argparse.Namespace(
            video=str(video), cards=str(cards_path), out=str(out), draft=draft, keep_frames=None, crf=args.crf, preset=args.preset,
            **{key: getattr(args, key) for key in ("style", "no_sfx", "no_cover", "low_motion", "workers")},
        )
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="factclip", description="Fact-check a local video clip and render a vertical debunk video.")
    sub = parser.add_subparsers(dest="command", required=True)

    def pipeline_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--transcript", help="use this transcript JSON instead of calling speech-to-text")
        p.add_argument("--providers", choices=["auto", "mock", "live"], default="auto",
                       help="auto: live lanes when TRIAGE_PROVIDER is not mock (default)")
        p.add_argument("--ledger", default=":memory:", help="DuckDB file for the claim cache (default: in memory)")

    def encode_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--crf", type=int, default=20, help="x264 quality, lower is better (default 20)")
        p.add_argument("--preset", default="medium", help="x264 preset (default medium)")
        motion_options(p)

    def motion_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--style", choices=["pulso", "indice", "noche"], default="pulso",
                       help="series look: pulso (blue, default), indice (mint, right stamp), noche (violet)")
        p.add_argument("--no-sfx", action="store_true", help="do not mix the synthesized sound cues")
        p.add_argument("--no-cover", action="store_true", help="do not export the cover PNG")
        p.add_argument("--low-motion", action="store_true", help="no hold, scale, rotation or slide; short dissolves")
        p.add_argument("--workers", type=int, help="browsers capturing in parallel (default: half the cores, up to 6)")

    p = sub.add_parser("analyze", help="video -> cards.json (+ transcript.json)")
    p.add_argument("video")
    p.add_argument("-o", "--out", help="cards.json path (default: <video>-factclip/cards.json)")
    p.add_argument("--force", action="store_true", help="overwrite an existing cards.json")
    pipeline_options(p)
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("review", help="validate and print cards.json; --approve marks cards reviewed")
    p.add_argument("cards")
    p.add_argument("--approve", action="store_true", help="mark every included card as reviewed after printing")
    p.add_argument("--yes", action="store_true", help="with --approve: do not ask")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("render", help="video + cards.json -> vertical mp4 (no API calls)")
    p.add_argument("video")
    p.add_argument("cards")
    p.add_argument("-o", "--out", help="output mp4 (default: final.mp4 or draft.mp4 next to cards.json)")
    p.add_argument("--draft", action="store_true", help="allow unreviewed cards; burns a BORRADOR watermark")
    p.add_argument("--keep-frames", help="keep the overlay PNGs in this directory")
    encode_options(p)
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("run", help="analyze (once), review summary, then render a draft or the final video")
    p.add_argument("video")
    p.add_argument("--workdir", help="where cards.json and videos go (default: <video>-factclip/)")
    p.add_argument("--reanalyze", action="store_true", help="redo analyze even if cards.json exists (drops edits)")
    pipeline_options(p)
    encode_options(p)
    p.set_defaults(func=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)
