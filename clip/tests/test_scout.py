"""`factclip scout`: rules, sentences, windows, groups, queue matching, the capped API pass, caching,
adding to the queue, and `run --item` on a scouted item. No vendor, no model, no ffmpeg."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from live_factcheck.config import Settings
from live_factcheck.providers.base import (
    ClaimItem, ClaimRewriter, Escalator, FactChecker, FactCheckResult, ProviderUnavailable, TriageDecision, TriageProvider,
)
from live_factcheck.providers.elevenlabs_batch import BatchTranscript, BatchWord
from live_factcheck.protocol import SourceLink

from factclip import cli, scout
from factclip.cards import ClipContext, load_cards
from factclip.media import MediaInfo
from factclip.queue import QueueFile, QueueItem, load_queue, save_queue
from factclip.scout import (
    Candidate, ScoutOptions, Window, add_to_queue, figures_in, group_duplicates, load_scout, match_queue, run_scout,
    score_sentence, sentences_from_transcript, suggest_window, window_transcript,
)
from factclip.selection import context_from_item
from factclip.sources import DEFAULT_SOURCES, load_sources
from factclip.transcript import Transcript, Turn, Word

# A short invented speech: (text, seconds it lasts). Gaps of 0.7 s between sentences.
SPEECH = [
    ("Buenas tardes a todos y a todas.", 2.0),
    ("Muchas gracias por estar acá, en esta plaza.", 3.0),
    ("Cuando asumimos, en diciembre de 2023, la inflación anual era del 211%.", 5.0),
    ("Eso no es magia, es trabajo.", 2.0),
    ("El desempleo bajó al 5,7%, el nivel más bajo en 10 años.", 5.0),
    ("Detrás de cada número hay una familia.", 2.5),
    ("Si me preguntan qué haría si fuera presidenta, les diría que primero hay que terminar el trabajo.", 5.0),
    ("¿Ustedes creen que la pobreza bajó?", 2.0),
    ("Las exportaciones alcanzaron un récord histórico de 3.400 millones de dólares.", 5.0),
    ("Viva la provincia, y muchas gracias.", 2.5),
    ("Repito: el desempleo bajó al 5,7%, el nivel más bajo en diez años.", 5.0),
]
CHECKABLE = {2, 4, 8, 10}


def speech_transcript() -> Transcript:
    turns, cursor = [], 1000
    for index, (text, seconds) in enumerate(SPEECH, start=1):
        start, end = cursor, cursor + int(seconds * 1000)
        turns.append(Turn(utterance_id=f"t{index}", start_ms=start, end_ms=end, text=text))
        cursor = end + 700
    return Transcript(language="es", source="test", turns=turns, duration_ms=cursor + 1000)


@pytest.fixture
def video(tmp_path, monkeypatch):
    path = tmp_path / "discurso.mp4"
    path.write_bytes(b"not a real video")
    duration = speech_transcript().duration_ms
    monkeypatch.setattr("factclip.media.probe", lambda p: MediaInfo(width=1280, height=720, duration_ms=duration, fps=25, has_audio=True))
    return path


# --- rules ------------------------------------------------------------------------------


def test_rules_rank_claims_over_filler():
    scores = [score_sentence(text) for text, _ in SPEECH]
    flagged = {i for i, rule in enumerate(scores) if rule.substantive and rule.score >= scout.MIN_RULE_SCORE}
    assert flagged == CHECKABLE
    assert scores[4].topics == ["desempleo"] and "5,7%" in scores[4].figures
    assert any(reason.startswith("superlative") for reason in scores[8].reasons)
    assert scores[6].score < 0 and any(r.startswith("hypothetical") for r in scores[6].reasons)
    assert any(r == "question" for r in scores[7].reasons) and scores[7].score < scout.MIN_RULE_SCORE


# Sentences from a real 102-minute speech (Whisper transcript, 1 Mar 2026). The first one is a
# known false claim with no figure (INDEC: unemployment 5.7% -> 6.6%) that rules v1 scored 3.5.
UNEMPLOYMENT_CLAIM = ("En el caso argentino, pese a lo que repiten los profesionales de la mentira, durante nuestra "
                      "gestión, no sólo que no aumentó el desempleo, sino que además esto pasó en un contexto donde "
                      "aumentó la cantidad de personas que buscan trabajo.")


@pytest.mark.parametrize("text, scope", [
    (UNEMPLOYMENT_CLAIM, "durante nuestra gestion"),
    ("Desde que asumimos, la pobreza bajó.", "desde que asumimos"),
    ("En nuestro gobierno la inflación cayó todos los meses.", "en nuestro gobierno"),
    ("Durante 2025 los salarios crecieron por encima de los precios.", "durante 2025"),
    ("En estos dos años la deuda no aumentó.", "en estos dos anos"),
])
def test_a_change_in_a_measure_with_a_claimed_scope_ranks_like_a_figure(text, scope):
    rule = score_sentence(text)
    assert rule.substantive and rule.score >= 7.5, rule.reasons
    assert any(r.startswith("change in a measure") for r in rule.reasons)
    assert f"claimed scope ({scope})" in rule.reasons


def test_change_rules_catch_negation_and_unscoped_changes_but_not_doctrine_or_hypotheticals():
    negated = score_sentence(UNEMPLOYMENT_CLAIM)
    assert "change in a measure (negated): aumentó el desempleo" in negated.reasons
    assert score_sentence("Les cuento que la tasa de desempleo cayó a pesar de que aumentó la oferta.").score >= 5.5
    assert score_sentence("Digamos, qué alergia le tienen a los datos, el desempleo bajó.").score >= 5.5
    # Present tense is how doctrine is said: no change claim, stays under the floor.
    doctrine = score_sentence("En definitiva, suben los salarios y los precios son más bajos, se consume más y el bienestar aumenta.")
    assert doctrine.score < scout.MIN_RULE_SCORE and not any(r.startswith("change") for r in doctrine.reasons)
    # "bajo" without its accent is the preposition unless it follows the measure.
    under = score_sentence("Querían meter siete de cada diez bajo la pobreza.")
    assert not any(r.startswith("change") for r in under.reasons)
    assert any(r.startswith("change") for r in score_sentence("El desempleo bajo en todo el país.").reasons)
    # Counterfactuals with a figure lose their points (rules v1 scored both 7.0).
    for text in ("Miren los números y se darán cuenta que si el progreso técnico generara desempleo, esa lógica "
                 "luego de la revolución industrial implica que el desempleo en el mundo sería del 90%.",
                 "Por ende, habría un desempleo de 90 % y ustedes estarían al duplicar los votos."):
        rule = score_sentence(text)
        assert any(r.startswith("hypothetical") for r in rule.reasons) and rule.score <= 4.0
    # Opinion and slogans without a measure and a change stay out.
    assert score_sentence("Les devolvimos la esperanza a los argentinos.").score < scout.MIN_RULE_SCORE
    assert score_sentence("Si para eso hay que trabajar, trabajamos.").score < scout.MIN_RULE_SCORE


def test_the_unemployment_claim_outranks_generic_sentences_in_a_run(video):
    turns, cursor = [], 1000
    filler = ["Ahora pasemos al análisis de la eficiencia económica.",
              "Una de las grandes mentiras que nos han inculcado es que abrir la economía perderá puestos de trabajo.",
              UNEMPLOYMENT_CLAIM,
              "En definitiva, suben los salarios y los precios son más bajos, se consume más y el bienestar aumenta.",
              "Ganan 48 millones de argentinos y pierden unos pocos."]
    for index, text in enumerate(filler, start=1):
        turns.append(Turn(utterance_id=f"t{index}", start_ms=cursor, end_ms=cursor + 6000, text=text))
        cursor += 6700
    transcript = Transcript(language="es", source="test", turns=turns, duration_ms=cursor + 1000)
    result = asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(api=False),
                                   transcript=transcript, transcript_label="t.json", log=lambda *_: None))
    assert result.candidates[0].text == UNEMPLOYMENT_CLAIM


def test_language_guard_flags_drifted_text_and_passes_spanish(video, tmp_path):
    from factclip.language import language_warning

    drifted = [
        "Hoy a 30% of commercial exterior from the PBI, when we have one of the triple, circa del 93%.",
        "…ahorrándole 2.000 millones de dollars a year to the society sin afectar la qualidad.",
        "In esta línea logramos eliminar in tan solo seis meses el déficit cuasi fiscal.",
    ]
    for text in drifted:
        assert language_warning(text).startswith("looks language-mixed"), text
    spanish = [
        "Hoy tenemos un 30% de comercio exterior sobre el PBI, cuando deberíamos tener uno del triple, cerca del 93%.",
        "Esto no es solo un acuerdo entre el presidente Trump y el presidente Milei.",
        "No he dicho que me son indiferentes; a mí no me fue mal, sin duda.",
        "Los F-16 ya custodian nuestro espacio aéreo.",
    ]
    for text in spanish:
        assert language_warning(text) == "", text
    turns = [Turn(utterance_id="t1", start_ms=1000, end_ms=7000, text=drifted[0]),
             Turn(utterance_id="t2", start_ms=8000, end_ms=14000, text="Durante 2024 redujimos en un 30% el gasto primario del Estado Nacional.")]
    transcript = Transcript(language="es", source="test", turns=turns, duration_ms=20000)
    result = asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(api=False),
                                   transcript=transcript, transcript_label="t.json", log=lambda *_: None))
    flags = {c.text: c.language_warning for c in result.candidates}
    assert flags[drifted[0]] and flags["Durante 2024 redujimos en un 30% el gasto primario del Estado Nacional."] == ""
    md = video.with_name("discurso-scout").joinpath("candidates.md").read_text(encoding="utf-8")
    assert "look language-mixed" in md and "⚠ Language:" in md
    saved = load_scout(video.with_name("discurso-scout") / "candidates.json")
    assert any(c.language_warning for c in saved.candidates)


def test_figures_said_in_words_and_digits():
    assert figures_in("bajó al cinco coma siete por ciento") == ["cinco coma siete por ciento"]
    assert figures_in("era del doscientos once por ciento en 2023") == ["doscientos once por ciento"]
    assert figures_in("un récord de 3.400 millones de dólares") == ["3.400 millones"]
    assert figures_in("del 41 al 38%") == ["41", "38%"]
    assert figures_in("un año, una vez") == []
    rule = score_sentence("La inflación fue del doscientos once por ciento.")
    assert "percentage" in rule.reasons and rule.substantive


def test_sentences_split_on_punctuation_pause_and_length():
    words = [Word(text=t, start_ms=i * 300, end_ms=i * 300 + 250) for i, t in enumerate("Hola a todos. La inflación bajó".split())]
    words.append(Word(text="mucho", start_ms=5000, end_ms=5300))  # after a pause
    transcript = Transcript(turns=[Turn(utterance_id="t1", start_ms=0, end_ms=5300, text="x", words=words)])
    sentences = sentences_from_transcript(transcript)
    assert [s.text for s in sentences] == ["Hola a todos.", "La inflación bajó", "mucho"]
    long_words = [Word(text="palabra", start_ms=i * 200, end_ms=i * 200 + 150) for i in range(130)]
    long = Transcript(turns=[Turn(utterance_id="t1", start_ms=0, end_ms=26000, text="x", words=long_words)])
    assert [len(s.words) for s in sentences_from_transcript(long)] == [60, 60, 10]


# --- windows, groups, queue -------------------------------------------------------------


def test_window_is_sentence_aligned_and_between_15_and_30_seconds():
    transcript = speech_transcript()
    sentences = sentences_from_transcript(transcript)
    for index in CHECKABLE:
        window = suggest_window(sentences, index, transcript.duration_ms)
        length = window.end_ms - window.start_ms
        assert 15_000 <= length <= 30_000, (index, length)
        assert window.start_ms <= sentences[index].start_ms and window.end_ms >= sentences[index].end_ms
        starts = [s.start_ms for s in sentences]
        first = max(i for i, start in enumerate(starts) if start <= window.start_ms + scout.LEAD_MS + 100)
        assert sentences[first].start_ms - window.start_ms <= scout.LEAD_MS + 100  # starts just before a sentence
        assert not any(s.start_ms < window.end_ms < s.end_ms for s in sentences)  # never ends mid-sentence
    # The short lead sentence ("Eso no es magia...") is kept before the unemployment claim.
    assert suggest_window(sentences, 4, transcript.duration_ms).start_ms < sentences[3].start_ms + 1


def test_window_transcript_is_shifted_to_the_trimmed_clip():
    transcript = speech_transcript()
    window = Window(start_ms=10_000, end_ms=26_000, sentences=3)
    part = window_transcript(transcript, window, source="w", speaker="Laura Ríos")
    first_word = next(w for t in transcript.turns for w in t.words if w.start_ms >= 10_000)
    assert part.turns[0].words[0].start_ms == first_word.start_ms - 10_000
    assert all(w.end_ms <= 16_000 for t in part.turns for w in t.words)
    assert part.speakers == {"speaker_0": "Laura Ríos"} and part.duration_ms == 16_000


def _candidate(cid: str, text: str, score: float, start: int, figures=()) -> Candidate:
    return Candidate(id=cid, start_ms=start, end_ms=start + 1000, text=text, score=score, figures=list(figures),
                     window=Window(start_ms=start, end_ms=start + 15000, sentences=1))


def test_repeats_are_grouped_under_the_best_one():
    kept = group_duplicates([
        _candidate("a", "El desempleo bajó al 5,7%, el nivel más bajo en 10 años.", 10, 1000, ["5,7%", "10"]),
        _candidate("b", "Repito: el desempleo bajó al 5,7%, el nivel más bajo en diez años.", 9, 50000, ["5,7%", "diez"]),
        _candidate("c", "Las exportaciones alcanzaron un récord.", 7, 20000),
    ])
    assert [c.id for c in kept] == ["a", "c"]
    assert kept[0].duplicates[0].start_ms == 50000


def test_chequeado_match_needs_the_same_speaker_when_both_are_known():
    item = QueueItem(id="chq-1", article_url="https://chequeado.com/x/", article_title="t",
                     statement="El desempleo bajó al 5,7%, el nivel más bajo en 10 años", speaker="Laura Ríos",
                     rating_label="Engañoso")
    scouted = QueueItem(id="sct-1", origin="scout", statement="El desempleo bajó al 5,7%")
    first = [_candidate("a", "El desempleo en la provincia bajó al 5,7%, el nivel más bajo en 10 años.", 10, 0)]
    assert match_queue(first, [item, scouted], "Laura Ríos") == 1
    assert first[0].queue_match.id == "chq-1" and first[0].queue_match.rating_label == "Engañoso"
    other = [_candidate("a", "El desempleo en la provincia bajó al 5,7%, el nivel más bajo en 10 años.", 10, 0)]
    assert match_queue(other, [item], "Javier Milei") == 0


# --- the whole run, with fake lanes -----------------------------------------------------


class FakeTriage(TriageProvider):
    def __init__(self, fail_on: str = "") -> None:
        self.calls: list[str] = []
        self.fail_on = fail_on

    async def triage(self, request):
        self.calls.append(request.text)
        if self.fail_on and self.fail_on in request.text:
            raise ProviderUnavailable("fake-triage", "boom")
        if "récord" in request.text:
            return TriageDecision(contains_verifiable_claim=False)
        return TriageDecision(contains_verifiable_claim=True, numerical_or_temporal=True)


class FakeRewriter(ClaimRewriter):
    def __init__(self) -> None:
        self.calls = 0

    async def rewrite(self, request):
        return request.text

    async def extract(self, request):
        self.calls += 1
        quote = request.text.split(",")[0]
        speaker = request.context.speaker if request.context else "El hablante"
        return [ClaimItem(quote=quote, standalone_claim=f"{speaker} dijo: {request.text}")]


class FakeChecker(FactChecker):
    def __init__(self) -> None:
        self.calls = 0

    async def check(self, request):
        self.calls += 1
        return FactCheckResult(verdict="uncertain", confidence=0.5, explanation="rápido",
                               sources=[SourceLink(title="INDEC", url="https://www.indec.gob.ar/")])


class FakeEscalator(Escalator):
    async def escalate(self, request):
        return FactCheckResult(verdict="misleading", confidence=0.85, explanation="La serie marca otra cifra. Ejemplo.",
                               escalated=True)


class Lanes:
    def __init__(self, triage=None) -> None:
        self.triage = triage or FakeTriage()
        self.rewriter = FakeRewriter()
        self.factchecker = FakeChecker()
        self.escalator = FakeEscalator()


def live_settings() -> Settings:
    return Settings(triage_provider="decider", chat_provider="anthropic", rewrite_model="small-model")


CONTEXT = ClipContext(speaker="Laura Ríos", speaker_role="gobernadora", date="2026-12-01", event="Acto")


def test_rules_only_run_writes_candidates_windows_and_commands(video, tmp_path):
    transcript = speech_transcript()
    result = asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(api=False),
                                   transcript=transcript, transcript_label="t.json", log=lambda *_: None))
    workdir = video.with_name("discurso-scout")
    assert result.api.mode == "none" and result.api.reason.startswith("--no-api")
    texts = [c.text for c in result.candidates]
    assert texts[0].startswith("El desempleo bajó al 5,7%")  # best score first
    assert len(result.candidates) == 3  # the repeat is grouped
    lead = result.candidates[0]
    assert lead.duplicates and lead.status == "rules_only"
    assert "--start" in lead.run_command and "--transcript" in lead.run_command and "'Laura Ríos'" in lead.run_command
    assert f"discurso-factclip-{lead.id}" in lead.run_command
    assert Path(lead.window_transcript).is_file()
    saved = load_scout(workdir / "candidates.json")
    assert saved.format == "factclip-scout@1" and saved.candidates[0].id == lead.id
    md = (workdir / "candidates.md").read_text(encoding="utf-8")
    assert "«El desempleo bajó al 5,7%" in md and "```bash" in md


def test_mock_triage_means_rules_only_without_any_call(video):
    result = asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(),
                                   transcript=speech_transcript(), log=lambda *_: None))
    assert result.api.mode == "none" and "TRIAGE_PROVIDER=mock" in result.api.reason


def test_api_pass_is_capped_confirms_and_caches(video):
    lanes, logs = Lanes(), []
    options = ScoutOptions(cap=2, check=1)
    result = asyncio.run(run_scout(video, settings=live_settings(), context=CONTEXT, options=options,
                                   transcript=speech_transcript(), services=lanes, log=logs.append))
    assert len(lanes.triage.calls) == 2 and lanes.rewriter.calls == 2 and lanes.factchecker.calls == 1
    assert result.api.calls == {"triage": 2, "extract": 2, "check": 1}
    assert any("at most" in line for line in logs) and any("API plan" in line for line in logs)
    confirmed = [c for c in result.candidates if c.status == "confirmed"]
    assert len(confirmed) == 2
    assert confirmed[0].standalone_claim.startswith("Laura Ríos dijo:")
    assert confirmed[0].claims[0].quote == confirmed[0].text.split(",")[0]
    assert confirmed[0].check.verdict == "misleading" and confirmed[0].check.escalated
    assert [c.status for c in result.candidates][-1] == "rules_only"  # beyond the cap
    # A rerun with the same configuration reuses the answers: no call.
    again = Lanes()
    rerun = asyncio.run(run_scout(video, settings=live_settings(), context=CONTEXT, options=ScoutOptions(cap=2),
                                  transcript=speech_transcript(), services=again, log=lambda *_: None))
    assert again.triage.calls == [] and rerun.api.reused == 2
    assert [c.status for c in rerun.candidates][:2] == ["confirmed", "confirmed"]


def test_triage_rejection_and_lane_errors_are_kept_and_ranked_down(video):
    lanes = Lanes(FakeTriage(fail_on="211%"))
    result = asyncio.run(run_scout(video, settings=live_settings(), context=CONTEXT, options=ScoutOptions(),
                                   transcript=speech_transcript(), services=lanes, log=lambda *_: None))
    by_status = {c.status: c for c in result.candidates}
    assert by_status["not_checkable"].text.startswith("Las exportaciones")
    assert "boom" in by_status["error"].status_note
    assert result.candidates[-1].status == "not_checkable"


def test_dry_run_calls_nothing_and_writes_nothing(video):
    lanes = Lanes()
    result = asyncio.run(run_scout(video, settings=live_settings(), context=CONTEXT, options=ScoutOptions(dry_run=True),
                                   transcript=speech_transcript(), services=lanes, log=lambda *_: None))
    assert lanes.triage.calls == [] and result.api.reason.startswith("--dry-run")
    assert not video.with_name("discurso-scout").exists()


def test_dry_run_refuses_paid_transcription(video):
    with pytest.raises(scout.ScoutStopped, match="paid"):
        asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(dry_run=True),
                              asr="elevenlabs", log=lambda *_: None))


def test_transcript_is_cached_next_to_the_file(video, monkeypatch):
    calls = []

    class FakeTranscriber:
        async def transcribe(self, path):
            calls.append(path)
            return BatchTranscript(language_code="es", words=[
                BatchWord(text=w, start_ms=i * 400, end_ms=i * 400 + 300, speaker_id="speaker_0")
                for i, w in enumerate("La inflación bajó al 2,4% en noviembre de 2026 según dijo.".split())
            ])

    monkeypatch.setattr("factclip.media.extract_audio", lambda src, out: Path(out))
    first = asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(api=False),
                                  transcriber=FakeTranscriber(), log=lambda *_: None))
    assert len(calls) == 1 and first.asr.startswith("local mlx-whisper")
    asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(api=False),
                          transcriber=FakeTranscriber(), log=lambda *_: None))
    assert len(calls) == 1  # cached
    video.write_bytes(b"a different file now")
    asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(api=False),
                          transcriber=FakeTranscriber(), log=lambda *_: None))
    assert len(calls) == 2  # the file changed
    second = asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(api=False),
                                   asr="parakeet", transcriber=FakeTranscriber(), log=lambda *_: None))
    assert len(calls) == 3 and second.asr.startswith("local parakeet-mlx")  # another engine: not the cached one
    asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(api=False),
                          asr="parakeet", transcriber=FakeTranscriber(), log=lambda *_: None))
    assert len(calls) == 3


# --- queue ------------------------------------------------------------------------------


def test_add_to_queue_creates_scouted_items_and_fills_chequeado_matches(video, tmp_path):
    queue_path = tmp_path / "queue" / "queue.json"
    chq = QueueItem(id="chq-9", article_url="https://chequeado.com/a/", article_title="Art",
                    statement="Las exportaciones alcanzaron un récord histórico de 3.400 millones de dólares",
                    speaker="Laura Ríos", rating_label="Falso")
    save_queue(QueueFile(items=[chq]), queue_path)
    result = asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT,
                                   options=ScoutOptions(api=False, queue_path=str(queue_path)),
                                   transcript=speech_transcript(), log=lambda *_: None))
    matched = next(c for c in result.candidates if c.queue_match)
    other = next(c for c in result.candidates if not c.queue_match)
    lines = add_to_queue(result, [other.id, matched.id], queue_path)
    assert len(lines) == 2
    queue = load_queue(queue_path)
    filled = queue.get("chq-9")
    assert filled.clip_path == str(video.resolve()) and filled.status == "clip_saved" and filled.scout.candidate_id == matched.id
    scouted = next(item for item in queue.items if item.origin == "scout")
    assert scouted.statement == other.text and scouted.start == f"{other.window.start_ms / 1000:.1f}"
    assert scouted.scout.transcript == other.window_transcript and scouted.speaker == "Laura Ríos"
    assert scouted.scout.context["speaker_role"] == "gobernadora"
    markdown = queue_path.with_suffix(".md").read_text(encoding="utf-8")
    assert "scouted" in markdown and "Make the video" in markdown
    # Adding again updates the same item.
    add_to_queue(result, [other.id], queue_path)
    assert sum(1 for item in load_queue(queue_path).items if item.origin == "scout") == 1
    with pytest.raises(KeyError):
        add_to_queue(result, ["nope"], queue_path)
    # The scouted item's context feeds analyze.
    context = context_from_item(scouted, speaker=None, role=None, date=None, event=None)
    assert context.speaker_role == "gobernadora" and context.date == "2026-12-01" and context.event == "Acto"


def test_old_queue_files_still_load(tmp_path):
    path = tmp_path / "q.json"
    path.write_text(json.dumps({"format": "factclip-queue@1", "items": [
        {"id": "chq-1", "article_url": "https://chequeado.com/x/", "article_title": "t"}]}), encoding="utf-8")
    item = load_queue(path).items[0]
    assert item.origin == "chequeado" and item.scout is None


def test_run_item_on_a_scouted_moment_uses_the_window_transcript_and_no_chequeado_link(video, tmp_path, monkeypatch, capsys):
    queue_path = tmp_path / "queue.json"
    result = asyncio.run(run_scout(video, settings=Settings(), context=CONTEXT, options=ScoutOptions(api=False),
                                   transcript=speech_transcript(), log=lambda *_: None))
    lead = result.candidates[0]
    add_to_queue(result, [lead.id], queue_path)
    item = next(i for i in load_queue(queue_path).items if i.origin == "scout")
    window_ms = lead.window.end_ms - lead.window.start_ms

    def fake_trim(source, out, start_ms, end_ms):
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, out)
        assert (start_ms, end_ms) == (lead.window.start_ms, lead.window.end_ms)
        return out

    monkeypatch.setattr("factclip.reference.trim", fake_trim)
    monkeypatch.setattr("factclip.analyze.probe", lambda p: MediaInfo(width=1280, height=720, duration_ms=window_ms, fps=25, has_audio=True))
    out = tmp_path / "work" / "cards.json"
    code = cli.main(["analyze", "--item", item.id, "--queue", str(queue_path), "--providers", "mock",
                     "--no-primary-source", "-o", str(out)])
    assert code == 0
    printed = capsys.readouterr().out
    assert "scout window transcript" in printed and "no published check" in printed
    cards = load_cards(out)
    assert cards.reference is None and cards.context.speaker_role == "gobernadora"
    assert cards.transcript[0].text.startswith(lead.text.split()[0]) or lead.text in " ".join(t.text for t in cards.transcript)
    assert load_queue(queue_path).get(item.id).status == "analyzed"


# --- sources ----------------------------------------------------------------------------


def test_sources_file_is_valid_and_honest():
    sources = load_sources(DEFAULT_SOURCES)
    ids = [s.id for s in sources.sources]
    assert len(ids) == len(set(ids)) >= 6
    assert {"casarosada", "senado", "diputados", "tvpublica", "rta-prisma", "agn"} <= set(ids)
    for source in sources.sources:
        assert source.url.startswith("https://")
        if source.licence_confirmed:
            assert source.licence_url.startswith("https://"), source.id  # a quote needs the page it came from
        else:
            assert source.must_ask, source.id  # nothing confirmed: say what to ask


def test_cli_scout_no_api_and_sources(video, tmp_path, capsys):
    transcript_path = tmp_path / "t.json"
    transcript_path.write_text(speech_transcript().model_dump_json(), encoding="utf-8")
    code = cli.main(["scout", str(video), "--transcript", str(transcript_path), "--no-api", "--speaker", "Laura Ríos",
                     "--queue", str(tmp_path / "none.json")])
    assert code == 0
    printed = capsys.readouterr().out
    assert "factclip run" in printed and "wrote" in printed and "language-mixed" not in printed
    assert cli.main(["scout", str(video), "--check", "2", "--no-api"]) == 2
    assert cli.main(["sources", "casarosada"]) == 0
    assert "CONFIRMED on the site" in capsys.readouterr().out
