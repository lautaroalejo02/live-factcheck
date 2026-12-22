"""Speaker context and period guards: CLI options -> pipeline requests -> cards.json -> review.

Fake lanes record what the pipeline sends; no vendor is called and no video is read.
"""

import json
from datetime import date
from pathlib import Path

import pytest

from live_factcheck.pipeline import LaneServices
from live_factcheck.providers.base import (
    ClaimItem,
    ClaimRewriter,
    ContradictionJudge,
    ContradictionRequest,
    ContradictionResult,
    EscalationRequest,
    Escalator,
    FactChecker,
    FactCheckRequest,
    FactCheckResult,
    RewriteRequest,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.embeddings import HashingEmbedder
from live_factcheck.protocol import SourceLink
from live_factcheck.statement_context import StatementContext

from factclip import cli
from factclip.cards import Card, ClipContext, advisories, load_cards
from factclip.media import MediaInfo
from factclip.period import evidence_dates, period_flags, periods_after, term_start_date
from factclip.queue import QueueFile, QueueItem, save_queue
from factclip.selection import VIDEO_MIN_CONFIDENCE, context_from_item, rank_cards

TURN = "Durante nuestra gestión aumentó la cantidad de personas que buscan trabajo, según el primer trimestre de 2026."
QUOTE = "aumentó la cantidad de personas que buscan trabajo"
CLAIM = "Durante la presidencia de Javier Milei aumentó la cantidad de personas que buscan trabajo."
EVIDENCE = (
    "[1] FUENTE OFICIAL · EPH (https://www.indec.gob.ar/eph) [2024-05-01]\nDesocupación.\n\n"
    "[2] Informe (https://example.org/2017) [2017-08-02]\nOtra gestión.\n\n"
    "[3] Dato nuevo (https://example.org/n) [2026-04-10 · POSTERIOR A LA DECLARACIÓN]\nTexto.\n\n"
    "[4] Sin fecha (https://example.org/x)\nTexto."
)


class Lanes(TriageProvider, ClaimRewriter, FactChecker, Escalator, ContradictionJudge):
    """Every lane in one fake. Records requests; answers a fixed low-confidence verdict."""

    def __init__(self, confidence: float = 0.62) -> None:
        self.confidence = confidence
        self.rewrites: list[RewriteRequest] = []
        self.checks: list[FactCheckRequest] = []
        self.escalations: list[EscalationRequest] = []

    async def triage(self, request: TriageRequest) -> TriageDecision:
        return TriageDecision(contains_verifiable_claim=True, numerical_or_temporal=True)

    async def rewrite(self, request: RewriteRequest) -> str:
        raise AssertionError("the pipeline calls extract")

    async def extract(self, request: RewriteRequest) -> list[ClaimItem]:
        self.rewrites.append(request)
        return [ClaimItem(quote=QUOTE, standalone_claim=CLAIM)]

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        self.checks.append(request)
        return FactCheckResult(verdict="supported", confidence=0.6, explanation="rápido", evidence=EVIDENCE)

    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        self.escalations.append(request)
        return FactCheckResult(
            verdict="supported",
            confidence=self.confidence,
            explanation="Según el INDEC, la desocupación del primer trimestre de 2026 subió.",
            sources=[SourceLink(title="EPH", url="https://www.indec.gob.ar/eph")],
            escalated=True,
        )

    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        return ContradictionResult(contradicts=False, confidence=0.0, explanation="")

    def services(self) -> LaneServices:
        return LaneServices(self, self, self, self, HashingEmbedder(), self)


@pytest.fixture
def setup(monkeypatch, tmp_path):
    lanes = Lanes()
    monkeypatch.setattr("factclip.analyze.services_for", lambda transcript, settings, providers: lanes.services())
    monkeypatch.setattr(
        "factclip.analyze.probe", lambda path: MediaInfo(width=1280, height=720, duration_ms=20_000, fps=30, has_audio=True)
    )
    video = tmp_path / "speech.mp4"
    video.write_bytes(b"not a video")
    transcript = tmp_path / "transcript.json"
    transcript.write_text(
        json.dumps(
            {
                "format": "factclip-transcript@1",
                "language": "es",
                "source": "test",
                "speakers": {"speaker_0": ""},
                "turns": [{"utterance_id": "t1", "speaker_id": "speaker_0", "start_ms": 500, "end_ms": 6500, "text": TURN}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return lanes, video, transcript, tmp_path / "work" / "cards.json"


def analyze(video, transcript, out, *extra):
    argv = ["analyze", str(video), "--transcript", str(transcript), "--providers", "mock", "-o", str(out), *extra]
    return cli.main(argv)


FULL = [
    "--speaker", "Javier Milei", "--speaker-role", "presidente", "--date", "2026-03-01",
    "--event", "Apertura de sesiones 2026", "--country", "Argentina", "--term-start", "diciembre de 2023",
    "--context", "Discurso ante la Asamblea Legislativa.",
]
EXPECTED = StatementContext(
    speaker="Javier Milei", role="presidente", date="2026-03-01", event="Apertura de sesiones 2026",
    country="Argentina", term_start="diciembre de 2023", note="Discurso ante la Asamblea Legislativa.",
)


# -- CLI options reach the pipeline requests and cards.json --------------------------------


def test_cli_options_reach_extraction_the_judge_and_escalation(setup, capsys):
    lanes, video, transcript, out = setup
    assert analyze(video, transcript, out, *FULL) == 0, capsys.readouterr().err
    assert lanes.rewrites[0].context == EXPECTED
    assert lanes.checks[0].context == EXPECTED
    assert lanes.escalations[0].context == EXPECTED
    cards = load_cards(out)
    assert cards.context == ClipContext(
        speaker="Javier Milei", speaker_role="presidente", date="2026-03-01", event="Apertura de sesiones 2026",
        country="Argentina", term_start="diciembre de 2023", note="Discurso ante la Asamblea Legislativa.",
    )
    assert "Javier Milei" in capsys.readouterr().out  # the operator sees the context the checks used


def test_without_options_the_pipeline_gets_no_context_and_the_run_says_so(setup, capsys):
    lanes, video, transcript, out = setup
    assert analyze(video, transcript, out) == 0
    assert lanes.rewrites[0].context is None and lanes.checks[0].context is None and lanes.escalations[0].context is None
    cards = load_cards(out)
    assert cards.context == ClipContext()
    assert any("no speaker context" in warning for warning in cards.warnings)


def test_parser_knows_the_new_options_for_analyze_and_run(setup):
    lanes, video, transcript, out = setup
    for command in ("analyze", "run"):
        namespace = cli.build_parser().parse_args([command, str(video), "--min-confidence", "0.5", *FULL])
        assert (namespace.country, namespace.term_start, namespace.context, namespace.min_confidence) == (
            "Argentina", "diciembre de 2023", "Discurso ante la Asamblea Legislativa.", 0.5,
        )
    assert cli.build_parser().parse_args(["analyze", str(video)]).min_confidence is None


def test_run_forwards_every_context_option_to_cmd_analyze(setup, monkeypatch):
    lanes, video, transcript, out = setup
    seen = {}

    def fake_analyze(args):
        seen.update(vars(args))
        return 3  # stop `run` right after analyze

    monkeypatch.setattr(cli, "cmd_analyze", fake_analyze)
    code = cli.main(["run", str(video), "--workdir", str(out.parent), "--min-confidence", "0.9", *FULL])
    assert code == 3
    assert (seen["speaker"], seen["speaker_role"], seen["date"], seen["event"]) == (
        "Javier Milei", "presidente", "2026-03-01", "Apertura de sesiones 2026")
    assert (seen["country"], seen["term_start"], seen["context"], seen["min_confidence"]) == (
        "Argentina", "diciembre de 2023", "Discurso ante la Asamblea Legislativa.", 0.9)


def test_item_defaults_fill_the_context_and_cli_values_win(setup, tmp_path):
    lanes, video, transcript, out = setup
    queue = tmp_path / "queue.json"
    item = QueueItem(
        id="chq-1", article_url="https://chequeado.com/x/", article_title="t", statement="s", speaker="Ana Pérez",
        said_on="2026-03-01", clip_path=str(video),
        context="La presidenta habló en la apertura de sesiones ordinarias del Congreso",  # longer than 40: a note
    )
    save_queue(QueueFile(items=[item]), queue)
    args = ["--queue", str(queue), "--item", "chq-1"]
    assert analyze(video, transcript, out, *args) == 0
    got = lanes.rewrites[0].context
    assert got == StatementContext(
        speaker="Ana Pérez", date="2026-03-01", note="La presidenta habló en la apertura de sesiones ordinarias del Congreso"
    )
    lanes.rewrites.clear()
    assert analyze(video, transcript, out, *args, "--force", "--speaker", "Otra Persona", "--date", "2025-12-10",
                   "--context", "Nota propia", "--term-start", "2023") == 0
    got = lanes.rewrites[0].context
    assert (got.speaker, got.date, got.note, got.term_start) == ("Otra Persona", "2025-12-10", "Nota propia", "2023")


def test_context_from_item_splits_the_item_sentence_into_event_or_note():
    short = QueueItem(id="a", article_url="u", article_title="t", context="En la apertura de sesiones")
    long = QueueItem(id="b", article_url="u", article_title="t", context="x" * 41)
    assert context_from_item(short, speaker=None, role=None, date=None, event=None).event == "En la apertura de sesiones"
    assert context_from_item(short, speaker=None, role=None, date=None, event=None).note == ""
    ctx = context_from_item(long, speaker=None, role=None, date=None, event=None)
    assert ctx.event == "" and ctx.note == "x" * 41
    assert context_from_item(long, speaker=None, role=None, date=None, event=None, note="").note == ""
    assert context_from_item(None, speaker=None, role=None, date=None, event=None, country="Argentina").country == "Argentina"


# -- minimum confidence ---------------------------------------------------------------------


def test_low_confidence_cards_are_dropped_by_default_with_the_reason(setup):
    lanes, video, transcript, out = setup
    assert analyze(video, transcript, out, *FULL) == 0
    (card,) = load_cards(out).cards
    assert card.confidence == 0.62 and card.include is False
    assert card.selection.startswith("dropped: confidence 0.62 is below the 0.75 minimum")
    assert "--min-confidence" in card.selection and "include: true" in card.selection


def test_min_confidence_is_configurable(setup):
    lanes, video, transcript, out = setup
    assert analyze(video, transcript, out, *FULL, "--min-confidence", "0.6") == 0
    (card,) = load_cards(out).cards
    assert card.include is True and card.selection.startswith("included:")
    assert analyze(video, transcript, out, *FULL, "--force", "--min-confidence", "0.62") == 0  # equal passes
    assert load_cards(out).cards[0].include is True


@pytest.mark.parametrize("value", ["1.5", "-0.1", "alto"])
def test_min_confidence_must_be_a_fraction(setup, value, capsys):
    lanes, video, transcript, out = setup
    with pytest.raises(SystemExit) as exc:
        analyze(video, transcript, out, "--min-confidence", value)
    assert exc.value.code == 2
    assert "min-confidence" in capsys.readouterr().err


def card(cid="c1", confidence=0.9, start=1000, **extra):
    return Card(id=cid, start_ms=start, end_ms=start + 3000, quote="la pobreza bajó 5 puntos en 2024", verdict="refuted",
                explanation="Según el INDEC, no.", escalated=True, confidence=confidence, **extra)


def cards_file(cards):
    from factclip.cards import CardsFile

    return CardsFile.model_validate({
        "video": {"width": 1280, "height": 720, "duration_ms": 45_000},
        "cards": [c.model_dump() for c in cards], "transcript": [],
    })


def test_default_minimum_is_075_and_a_card_without_confidence_still_passes():
    assert VIDEO_MIN_CONFIDENCE == 0.75
    cards = cards_file([card("c1", 0.74), card("c2", 0.75, start=5000), card("c3", None, start=9000)])
    assert rank_cards(cards) == ["c2", "c3"]
    assert "0.74 is below the 0.75 minimum" in cards.cards[0].selection


def test_a_low_confidence_card_does_not_take_a_slot_or_make_others_generic():
    low = card("c1", 0.5, start=1000)
    generic = Card(id="c2", start_ms=5000, end_ms=8000, quote="abrir la economía permite bienes de mejor calidad",
                   verdict="supported", explanation="Según el INDEC, no.", escalated=True, confidence=0.9)
    cards = cards_file([low, generic])
    # The only specific card is below the minimum, so the generic one is still better than nothing.
    assert rank_cards(cards) == ["c2"]
    assert rank_cards(cards, max_cards=1, min_confidence=0.4) == ["c1"]


# -- period checks -------------------------------------------------------------------------


def test_evidence_dates_are_read_from_the_rendered_snippets():
    assert evidence_dates(EVIDENCE) == ["2024-05-01", "2017-08-02", "2026-04-10", "undated"]
    assert evidence_dates("") == []


def test_cli_run_records_the_evidence_dates_and_flags_the_period(setup, capsys):
    lanes, video, transcript, out = setup
    assert analyze(video, transcript, out, *FULL, "--min-confidence", "0.5") == 0
    (card,) = load_cards(out).cards
    assert card.evidence_dates == ["2024-05-01", "2017-08-02", "2026-04-10", "undated"]
    text = " | ".join(card.period_flags)
    assert "1 source(s) dated after the statement (2026-03-01)" in text
    assert "predates the term start" not in text  # one source (2024) is after December 2023
    assert "1 of 4 source(s) have no date" in text
    assert "primer trimestre de 2026" in text and "after the statement date 2026-03-01" in text
    assert cli.main(["review", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "PERIOD NOT CONFIRMED: 1 source(s) dated after the statement" in printed
    assert "period not confirmed: " in printed and "check before publishing" in printed
    assert "evidence:    dated 2024-05-01, 2017-08-02, 2026-04-10, undated" in printed
    assert advisories(load_cards(out))


def test_a_dropped_card_is_labelled_differently_in_the_printout(setup, capsys):
    lanes, video, transcript, out = setup
    assert analyze(video, transcript, out, *FULL) == 0  # 0.62 < 0.75: dropped
    capsys.readouterr()
    assert cli.main(["review", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "period (dropped card):" in printed and "PERIOD NOT CONFIRMED" not in printed


def test_a_missing_or_unparseable_date_is_reported_once(setup):
    lanes, video, transcript, out = setup
    assert analyze(video, transcript, out, "--speaker", "Javier Milei", "--date", "marzo") == 0
    cards = load_cards(out)
    assert any("no statement date" in w and "'marzo' is not a calendar date" in w for w in cards.warnings)
    assert not any("dated after" in flag for c in cards.cards for flag in c.period_flags)


def test_periods_after_the_statement_date():
    d = date(2026, 3, 1)
    found = periods_after("En el primer trimestre de 2026, T2 2026, el 2º trimestre de 2025, marzo de 2026 y febrero de 2026; en 2027", d)
    assert [item.split(" (")[0] for item in found] == ["primer trimestre de 2026", "T2 2026", "marzo de 2026", "2027"]
    assert periods_after("la inflación de 2026 y de diciembre de 2025", d) == []


def test_term_start_and_unresolved_references():
    assert term_start_date("diciembre de 2023") == date(2023, 12, 1)
    assert term_start_date("2023") == date(2023, 1, 1)
    assert term_start_date("10/12/2023") == date(2023, 12, 10)
    assert term_start_date("a fines de 2023") is None
    old = card(claim="Durante esa gestión aumentó la desocupación.", evidence_dates=["2015-06-01", "2019-02-02"])
    flags = period_flags(old, date(2026, 3, 1), term_start="diciembre de 2023")
    assert any("unresolved reference (esa gestión)" in f for f in flags)
    assert any("predates the term start (diciembre de 2023)" in f for f in flags)
    clean = card(claim="Durante la presidencia de Javier Milei bajó la inflación.", evidence_dates=["2025-12-01"])
    assert period_flags(clean, date(2026, 3, 1)) == []
    assert any("not recorded" in f for f in period_flags(card(claim="x"), date(2026, 3, 1)))
    assert any("no source carries a date" in f for f in period_flags(card(evidence_dates=["undated"]), date(2026, 3, 1)))
    later = card(evidence_dates=["2026-04-01", "2026-05-01"])
    assert any("every dated source is later" in f and "2026-05-01" in f for f in period_flags(later, date(2026, 3, 1)))


# -- the video copy knows the date ---------------------------------------------------------


def test_video_copy_gets_the_date_rule_and_extra_context_only_with_a_date():
    from factclip.videocopy import COPY_DATE_RULE, COPY_SYSTEM, copy_request, copy_system

    plain = cards_file([card()])
    assert copy_system(plain) == COPY_SYSTEM
    dated = cards_file([card()])
    dated.context = ClipContext(speaker="Javier Milei", date="2026-03-01", term_start="diciembre de 2023", country="Argentina")
    assert copy_system(dated) == COPY_SYSTEM + COPY_DATE_RULE
    request = json.loads(copy_request(dated, "c1"))["contexto"]
    assert request == {"orador": "Javier Milei", "fecha": "2026-03-01", "pais": "Argentina", "inicio_del_mandato": "diciembre de 2023"}
