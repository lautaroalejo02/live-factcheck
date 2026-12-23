"""The amended edit (design/TIKTOK-V2.md, "Amendments"): the cut, the identity strip, the
claim headline, before/after and context beats, the schedule's still cap and final card,
the caption, the voice mix and the picture warnings. No ffmpeg, Chrome or vendor calls."""

import pytest

from factclip import editorial, narration
from factclip.cards import BeforeAfter, Card, CardsFile, ContextBeat, Point
from factclip.cut import cut_frames, cut_view, outside_cut, propose_cut
from factclip.export import caption, checklist, hashtags, sources_text
from factclip.media import MediaInfo
from factclip.picture import SAMPLE_H, SAMPLE_W, corner_marks_from, softness_note
from factclip.render import audio_graph, voice_plan, zoom_expression
from factclip.timeline import (
    FINAL_FRAMES,
    VERDICT_TARGET_FRAMES,
    build_timeline,
    describe_structure,
    punch_ins,
    zoom_at,
)
from factclip.videocopy import normalize_period, parse_before_after, parse_context

CLAIM = ("Pese a lo que dicen los críticos, durante nuestra gestión no solo que no aumentó el desempleo, "
         "sino que además aumentó la cantidad de personas que buscan trabajo.")


def timed(text: str, start_ms: int, per_word: int = 300, speaker: str = "speaker_0", uid: str = "t") -> dict:
    words = []
    at = start_ms
    for word in text.split():
        words.append({"text": word, "start_ms": at, "end_ms": at + per_word - 40})
        at += per_word
    return {"utterance_id": uid, "speaker_id": speaker, "start_ms": start_ms, "end_ms": at - 40,
            "text": text, "words": words}


def unemployment_card(**extra) -> dict:
    card = {
        "id": "c1", "start_ms": 1600, "end_ms": 9100, "quote": CLAIM, "reviewed": True,
        "claim": "No aumentó el desempleo durante la gestión.", "verdict": "refuted", "topic": "Desempleo",
        "explanation": "El desempleo subió de 5,7 % a 6,6 %.",
        "sources": [{"name": "Chequeado", "url": "https://chequeado.com/x"}],
        "primary_source": {"name": "INDEC", "program": "EPH", "period": "tercer trimestre de 2025",
                           "url": "https://www.indec.gob.ar/x"},
        "before_after": {"before": {"period": "3.er trim. 2023", "value": 5.7},
                         "after": {"period": "3.er trim. 2025", "value": 6.6},
                         "unit": "%", "label": "el desempleo", "source": "INDEC"},
    }
    card.update(extra)
    return card


def sample(cut=True, **extra) -> CardsFile:
    """A stray tail at 0 s, the claim from 1.6 s, then a fragment, like the verification sample."""

    stray = timed("el trabajo.", 0, uid="t0")
    claim = timed(CLAIM, 1600, uid="t1")
    fragment = timed("El análisis es muy simple: cuando", claim["end_ms"] + 900, uid="t2")
    data = {
        "video": {"width": 1280, "height": 720, "duration_ms": fragment["end_ms"] + 1500},
        "context": {"speaker": "Ana Pérez", "speaker_short": "PÉREZ", "date": "2026-03-01",
                    "event": "Entrevista radial"},
        "cards": [unemployment_card(start_ms=1600, end_ms=claim["end_ms"],
                                    context_beat={"text": "8,3 % (3.er trim. 2026)"})],
        "transcript": [stray, claim, fragment],
        **extra,
    }
    cards = CardsFile.model_validate(data)
    if cut:
        cards.cut = propose_cut(cards)
    return cards


# ---- A1: the cut


def test_cut_drops_the_stray_tail_and_the_trailing_fragment():
    cards = sample()
    cut = cards.cut
    assert cut is not None and cut.card == "c1"
    assert 1300 <= cut.in_ms <= 1600  # the claim's sentence, after the stray "el trabajo."
    claim_end = cards.transcript[1].end_ms
    assert claim_end <= cut.out_ms < cards.transcript[2].start_ms  # the fragment is cut
    assert "el trabajo." in cut.dropped_before and cut.dropped_after.startswith("El análisis")
    assert cut.reasons[0].startswith("in at") and cut.reasons[1].startswith("out at")


def test_cut_keeps_the_sino_clause_of_a_no_solo_claim_in_a_run_on_sentence():
    # One long sentence: the out point falls at the claim's clause, but "no solo" waits for "sino".
    first = timed("Durante nuestra gestión no solo que no aumentó el desempleo,", 1600, uid="t1")
    second = timed("sino que además aumentó la cantidad de personas que buscan trabajo,", first["end_ms"] + 300, uid="t2")
    third = timed("y eso lo muestran todos los números que publica el instituto cada trimestre sin falta alguna "
                  "desde hace muchos años en todo el país.", second["end_ms"] + 300, uid="t3")
    cards = CardsFile.model_validate({
        "video": {"width": 1280, "height": 720, "duration_ms": third["end_ms"] + 2000},
        "cards": [unemployment_card(quote="no solo que no aumentó el desempleo", start_ms=2200, end_ms=first["end_ms"])],
        "transcript": [first, second, third],
    })
    cut = propose_cut(cards)
    assert cut.kept_clause and second["end_ms"] <= cut.out_ms < third["start_ms"]
    assert any("sino" in reason for reason in cut.reasons)
    assert cut.dropped_after.startswith("y eso")


def test_cut_starts_at_a_clause_when_the_sentence_would_put_the_verdict_past_eleven_seconds():
    long_lead = timed("Mirá yo te digo una cosa que la gente sabe muy bien porque lo vive todos los días, "
                      "nuestra gestión bajó la inflación.", 0, per_word=500)
    claim_start = long_lead["words"][-5]["start_ms"]
    cards = CardsFile.model_validate({
        "video": {"width": 1280, "height": 720, "duration_ms": long_lead["end_ms"] + 2000},
        "cards": [unemployment_card(quote="nuestra gestión bajó la inflación", start_ms=claim_start, end_ms=long_lead["end_ms"],
                                    before_after=None)],
        "transcript": [long_lead],
    })
    cut = propose_cut(cards)
    assert cut.in_ms > 0 and cut.out_ms - cut.in_ms <= 11000
    assert any("past the 11 s soft target" in reason for reason in cut.reasons)


def test_cut_may_drop_the_quotes_lead_in_but_never_its_core():
    # A slow speaker: from the sentence start the verdict would land past 10 s.
    claim = timed(CLAIM, 1600, per_word=440, uid="t1")
    cards = CardsFile.model_validate({
        "video": {"width": 1280, "height": 720, "duration_ms": claim["end_ms"] + 3000},
        "context": {"speaker": "Ana Pérez"},
        "cards": [unemployment_card(start_ms=1600, end_ms=claim["end_ms"])],
        "transcript": [timed("el trabajo.", 0, uid="t0"), claim],
    })
    cut = propose_cut(cards)
    durante = next(w for w in claim["words"] if w["text"] == "durante")
    assert durante["start_ms"] - 200 <= cut.in_ms <= durante["start_ms"]  # "Pese a lo que dicen los críticos," goes
    assert any("lead-in" in reason and "críticos" in reason for reason in cut.reasons)


MILEI = ("durante nuestra gestión no solo que no aumentó el desempleo, sino que además esto pasó en un contexto "
         "donde aumentó la cantidad de personas que buscan trabajo.")


def milei_cut(per_word: int, pause_after_gestion: int = 320) -> tuple[CardsFile, list[dict]]:
    """The real shape: a lead-in sentence, then the claim with a pause (no comma) after "gestión"."""

    lead = timed("Les digo algo.", 0, uid="t0")
    words, at = [], lead["end_ms"] + 800
    for word in MILEI.split():
        words.append({"text": word, "start_ms": at, "end_ms": at + per_word - 40})
        at += per_word + (pause_after_gestion if word == "gestión" else 0)
    claim = {"utterance_id": "t1", "speaker_id": "speaker_0", "start_ms": words[0]["start_ms"], "end_ms": words[-1]["end_ms"],
             "text": MILEI, "words": words}
    cards = CardsFile.model_validate({
        "video": {"width": 1280, "height": 720, "duration_ms": claim["end_ms"] + 3000},
        "context": {"speaker": "Javier Milei", "speaker_short": "MILEI"},
        "editorial": {"headline": "No aumentó el desempleo"},
        "cards": [unemployment_card(quote=MILEI.rstrip("."), start_ms=claim["start_ms"], end_ms=claim["end_ms"])],
        "transcript": [lead, claim],
    })
    return cards, words


def test_cut_keeps_the_claims_subject_and_time_frame_when_the_verdict_lands_a_bit_late():
    # From "durante" the verdict lands at about 11.8 s: past the 11 s soft target, under 12 s.
    cards, words = milei_cut(per_word=410)
    cut = propose_cut(cards)
    durante = words[0]
    assert durante["start_ms"] - 200 <= cut.in_ms <= durante["start_ms"]  # not "no solo que …"
    landing = (cut.out_ms + 133 - cut.in_ms) / 1000
    assert 11 < landing <= 12
    assert any("kept the claim's clause" in reason and "durante nuestra gestión" in reason for reason in cut.reasons)


def test_cut_goes_into_the_claims_clause_only_past_about_twelve_seconds_and_says_so():
    cards, words = milei_cut(per_word=520)
    cut = propose_cut(cards)
    no = next(w for w in words if w["text"] == "no")
    assert no["start_ms"] - 400 <= cut.in_ms <= no["start_ms"]  # the pause after "gestión"
    assert any("CUT INTO THE CLAIM'S CLAUSE" in reason and "durante nuestra gestión" in reason for reason in cut.reasons)


def test_cut_in_range_starts_at_the_claims_sentence_without_a_note():
    cards, words = milei_cut(per_word=250)
    cut = propose_cut(cards)
    assert words[0]["start_ms"] - 200 <= cut.in_ms <= words[0]["start_ms"]
    assert not any("claim's clause" in reason or "CLAUSE" in reason for reason in cut.reasons)


def test_cut_view_shifts_every_clock_and_mutes_after_the_out_point():
    cards = sample()
    cards.editorial.cover_ms = 8000
    view, frames = cut_view(cards)
    assert frames.enabled and frames.in_frame == round(cards.cut.in_ms * 30 / 1000)
    shift = frames.in_frame * 1000 / 30
    assert view.cards[0].start_ms == round(1600 - shift)
    assert view.editorial.cover_ms == round(8000 - shift)
    assert all(w.start_ms < frames.speech_end * 1000 / 30 for t in view.transcript for w in t.words)
    assert not any("análisis" in t.text for t in view.transcript)
    assert view.cut is None and outside_cut(cards) == []


def test_disabled_cut_plays_the_whole_clip():
    cards = sample()
    cards.cut.enabled = False
    frames = cut_frames(cards)
    assert not frames.enabled and frames.in_frame == 0


# ---- A2: the identity strip


def test_identity_strip_shortens_the_date_then_the_name_and_never_disappears():
    cards = sample()
    assert editorial.identity_line(cards) == "PÉREZ · 1 MAR 2026"
    cards.context.speaker_short = "FERNÁNDEZ DE KIRCHNER"
    line = editorial.identity_line(cards)
    assert len(line) <= editorial.STRIP_MAX_CHARS and line.endswith("2026") and line.startswith("FERNÁNDEZ")
    cards.context.speaker_short = ""
    assert editorial.identity_line(cards).startswith("PÉREZ")  # the last word of the full name
    cards.context.date = ""
    assert editorial.identity_line(cards) == "PÉREZ"
    assert any("no date" in note for note in editorial.identity_problems(cards))


def test_event_is_an_optional_second_line():
    cards = sample()
    assert editorial.event_line(cards) == "Entrevista radial"
    cards.context.event = "Conferencia de prensa conjunta en la Casa Rosada por el anuncio"
    assert editorial.event_line(cards) == ""
    assert any("event" in note for note in editorial.identity_problems(cards))


# ---- A3: the claim headline and the question


def test_headline_must_keep_the_order_and_the_negations_of_the_quote():
    assert editorial.check_headline("No aumentó el desempleo", CLAIM) is None
    assert "negation" in editorial.check_headline("Aumentó el desempleo", CLAIM)
    assert "not in the quote" in editorial.check_headline("El desempleo no aumentó", CLAIM)
    assert "not in the quote" in editorial.check_headline("No bajó el desempleo", CLAIM)
    assert "skips" in editorial.check_headline("Pese a gestión desempleo", CLAIM)


def test_template_headline_is_verbatim_and_attributed():
    cards = sample()
    text = editorial.template_headline(cards.cards[0])
    assert text and editorial.check_headline(text, CLAIM) is None
    assert editorial.fold(text).startswith("no aumento el desempleo")
    opening = editorial.opening(cards)
    assert opening["style"] == "claim" and opening["kicker"] == "PÉREZ:" and opening["text"] == f"“{text}”"


def test_a_reviewer_headline_that_flips_polarity_is_reported():
    cards = sample()
    cards.editorial.headline = "Aumentó el desempleo"
    assert "negation" in editorial.headline_problem(cards)


def test_question_style_asks_whether_the_claim_is_true():
    cards = sample(editorial={"hook_style": "question"})
    opening = editorial.opening(cards)
    assert opening["style"] == "question" and opening["text"].startswith("¿Es cierto que no aumentó")
    assert editorial.question_problem("¿No aumentó el desempleo?") is not None
    assert editorial.question_problem("¿Bajó el desempleo?", model=True) is not None
    assert editorial.question_problem("¿Es cierto que no aumentó el desempleo?", model=True) is None


# ---- A4 and A5: before/after and the context beat


def test_before_after_shows_both_periods_and_credits_the_producer():
    card = sample().cards[0]
    shown = editorial.before_after(card)
    assert shown["before"]["period"] == "3.er trim. 2023" and shown["after"]["period"] == "3.er trim. 2025"
    assert shown["before"]["value"].startswith("5,7") and shown["after"]["value"].startswith("6,6")
    assert editorial.credit_line(card) == "Fuente: INDEC (EPH)"
    assert editorial.fact_kind(card) == "before_after"


def test_before_after_needs_distinct_periods_and_a_known_source():
    card = Card.model_validate(unemployment_card())
    card.before_after.after.period = "3.er trim. 2023"
    assert editorial.before_after(card) is None and "same" in editorial.before_after_problem(card)
    card = Card.model_validate(unemployment_card())
    card.before_after.source = "Consultora X"
    assert editorial.before_after(card) is None and "source" in editorial.before_after_problem(card)


def test_model_before_after_takes_values_only_from_the_evidence():
    card = Card.model_validate(unemployment_card(before_after=None, explanation=(
        "Según el INDEC, la desocupación fue 5,7 % en el tercer trimestre de 2023 y 6,6 % en el tercer trimestre de 2025.")))
    raw = {"before": {"period": "tercer trimestre de 2023", "value": 5.7},
           "after": {"period": "3er trimestre 2025", "value": 6.6}, "unit": "%", "label": "el desempleo", "source": "INDEC"}
    parsed, problem = parse_before_after(raw, card)
    assert problem is None and parsed.before.period == "3.er trim. 2023" and parsed.after.period == "3.er trim. 2025"
    invented = dict(raw, after={"period": "3.er trim. 2025", "value": 7.9})
    parsed, problem = parse_before_after(invented, card)
    assert parsed is None and problem


def test_period_labels_are_normalised_to_the_short_form():
    assert normalize_period("tercer trimestre de 2023") == "3.er trim. 2023"
    assert normalize_period("2.º trimestre 2025") == "2.º trim. 2025"
    assert normalize_period("junio 2026") == "junio 2026"


def test_context_beat_is_labelled_later_data_and_off_when_empty():
    card = Card.model_validate(unemployment_card(context_beat={"text": "8,3 % (3.er trim. 2026)"}))
    assert editorial.context_line(card) == "DESPUÉS: 8,3 % (3.er trim. 2026)"
    assert editorial.context_line(Card.model_validate(unemployment_card(context_beat={"text": " "}))) is None
    evidence = Card.model_validate(unemployment_card(explanation="En el tercer trimestre de 2026 llegó a 8,3 %."))
    parsed, problem = parse_context({"label": "DESPUÉS", "text": "8,3 % (3.er trim. 2026)"}, evidence)
    assert problem is None and parsed.text.startswith("8,3")
    parsed, problem = parse_context({"label": "DESPUÉS", "text": "9,1 % (3.er trim. 2026)"}, evidence)
    assert parsed is None and problem


# ---- A6: the schedule


def test_sample_hits_the_targets_with_no_dead_time():
    cards = sample(cut=True)
    tl = build_timeline(cards)
    lead = next(b for b in tl.beats if not b.final)
    final = tl.beats[-1]
    assert final.final and final.end == tl.total_frames and final.end - final.v == FINAL_FRAMES
    assert lead.v <= VERDICT_TARGET_FRAMES  # the verdict by 10 s
    assert 18 * 30 <= tl.total_frames <= 25 * 30
    assert tl.pacing.stills == 0  # no mid-video freeze
    assert all(i.at >= tl.timemap.source_frames for i in tl.timemap.inserts)  # only the hold after the source ends
    assert all(c.frame < final.v for c in tl.cues)
    # No source speech after the verdict: every caption ends by it.
    assert all(page.end <= lead.v for page in tl.captions)


def test_a_mid_speech_still_never_exceeds_the_cap():
    cards = sample(cut=False)
    cards.editorial.max_still_s = 0.5
    tl = build_timeline(cards)
    mid = [i for i in tl.timemap.inserts if i.at < tl.timemap.source_frames]
    assert all(i.frames <= 15 for i in mid)


def test_structure_lists_every_beat_with_total_and_silent_time():
    tl = build_timeline(sample())
    lines = describe_structure(tl, sample())
    text = "\n".join(lines)
    assert "final card" in text and "verdict" in text.lower()
    assert "total" in lines[-1] and "silent" in lines[-1]


def test_final_card_carries_the_claim_verdict_source_and_disclosure():
    tl = build_timeline(sample())
    scene = tl.to_scene()
    final = scene["final"]
    assert final["start"] == tl.end_card[0]
    footer = " ".join(final["footer"])
    assert editorial.DISCLOSURE in footer
    assert scene["identity"]["line"] == "PÉREZ · 1 MAR 2026"
    assert "Chequeo automático" not in str(scene)


# ---- A7 and A11: caption, hashtags and the sources comment


def test_caption_opens_with_the_search_phrase_and_ends_with_the_disclosure_and_tags():
    cards = sample()
    tags = hashtags(cards)
    assert 3 <= len(tags) <= 5 and len(set(tags)) == len(tags)
    assert "#desempleo" in tags and all(t.startswith("#") and " " not in t for t in tags)
    text = caption(cards, tags)
    first = text.splitlines()[0]
    assert "Pérez" in first or "PÉREZ" in first.upper()
    assert "INDEC" in text and editorial.DISCLOSURE in text and text.rstrip().endswith(tags[-1])
    assert CLAIM in text  # the full quote, not only the headline
    assert text.index(first) < text.index("INDEC") < text.index(editorial.DISCLOSURE)


def test_sources_text_reads_as_a_first_comment():
    text = sources_text(sample())
    assert text.startswith("Fuentes del chequeo") and "indec.gob.ar" in text and editorial.DISCLOSURE in text


def test_checklist_asks_to_set_the_cover_by_hand():
    text = checklist(sample(), caption_len=900, duration_s=21.0, warnings=[], cover_s=6.4)
    assert "cover" in text.lower() and "6.4" in text


# ---- A8: punch-ins and softness


def test_punch_ins_are_slow_monotone_and_deterministic():
    tl = build_timeline(sample())
    keys = punch_ins(tl.beats, tl.total_frames)
    zooms = [zoom_at(keys, f) for f in range(tl.total_frames)]
    assert zooms[0] == 1.0 and max(zooms) <= 1.08 + 1e-9
    assert all(b >= a - 1e-12 for a, b in zip(zooms, zooms[1:]))
    assert max(b - a for a, b in zip(zooms, zooms[1:])) < 0.002  # about 1/500 of the frame per frame
    assert punch_ins(tl.beats, tl.total_frames, enabled=False) == [(0, 1.0)]
    expr = zoom_expression(keys)
    assert expr == zoom_expression(punch_ins(build_timeline(sample()).beats, tl.total_frames))


def test_softness_warning_recommends_1080p():
    cards = sample()
    cards.video.width, cards.video.height = 640, 360
    assert "1080p" in softness_note(cards)
    cards.video.width, cards.video.height = 1920, 1080
    assert softness_note(cards) is None


# ---- A9: the corner logo heuristic


def _mask_with_box(x0, y0, x1, y1):
    mask = [False] * (SAMPLE_W * SAMPLE_H)
    for y in range(y0, y1):
        for x in range(x0, x1):
            if (x + y) % 2 == 0:
                mask[y * SAMPLE_W + x] = True
    return mask


def test_a_static_mark_in_a_corner_is_found_and_judged_against_the_crop():
    top_right = _mask_with_box(SAMPLE_W - 22, 2, SAMPLE_W - 4, 14)
    marks = corner_marks_from(top_right, 1280, 720)
    assert [m.corner for m in marks] == ["top-right"]
    assert not marks[0].visible  # a centred vertical crop of 16:9 leaves the corner out
    assert corner_marks_from([False] * (SAMPLE_W * SAMPLE_H), 1280, 720) == []


def test_a_mark_inside_a_vertical_source_is_visible():
    marks = corner_marks_from(_mask_with_box(4, 2, 20, 14), 1080, 1920)
    assert marks and marks[0].corner == "top-left" and marks[0].visible


# ---- A10: narration and the voice mix


def test_narration_script_names_the_speaker_verdict_and_both_periods():
    text = narration.script(sample())
    assert text.startswith("Pérez dijo que no aumentó el desempleo")
    assert "falso" in text and "INDEC" in text and "tercer trimestre de 2023" in text


def test_narration_is_written_to_the_work_folder(tmp_path):
    path = narration.write(sample(), tmp_path / "narration.txt", room_s=8)
    body = path.read_text(encoding="utf-8")
    assert "--voice" in body and "No synthetic voices" in body


def test_voice_goes_after_the_fact_and_ducks_the_source():
    tl = build_timeline(sample())
    plan = voice_plan(tl, 4000)
    lead = next(b for b in tl.beats if not b.final)
    assert plan.start > lead.d and plan.end <= tl.total_frames and not plan.truncated
    long = voice_plan(tl, 60000)
    assert long.truncated and long.end < tl.total_frames
    media = MediaInfo(width=1280, height=720, duration_ms=20000, fps=30, has_audio=True)
    graph = ";".join(audio_graph(tl, media, 0.0, None, None, "3:a", plan))
    delay = round(plan.start * 1000 / 30)
    assert f"adelay={delay}|{delay}" in graph
    assert f"volume=enable='between(t,{plan.start / 30:.4f},{plan.end / 30:.4f})':volume=-14.0dB" in graph
    assert "[ducked][voice]amix=inputs=2" in graph


def test_no_voice_plan_without_findings():
    cards = sample()
    for card in cards.cards:
        card.include = False
    assert voice_plan(build_timeline(cards), 3000) is None


@pytest.mark.parametrize("style", ["claim", "question"])
def test_both_opening_styles_reach_the_scene(style):
    tl = build_timeline(sample(editorial={"hook_style": style}))
    assert tl.to_scene()["opening"]["style"] == style


def test_caption_keeps_the_full_quote_when_the_video_starts_after_its_lead_in():
    claim = timed(CLAIM, 1600, per_word=440, uid="t1")
    cards = CardsFile.model_validate({
        "video": {"width": 1280, "height": 720, "duration_ms": claim["end_ms"] + 3000},
        "context": {"speaker": "Ana Pérez", "date": "2026-03-01"},
        "cards": [unemployment_card(start_ms=1600, end_ms=claim["end_ms"])],
        "transcript": [timed("el trabajo.", 0, uid="t0"), claim],
    })
    cards.cut = propose_cut(cards)
    assert cards.cut.in_ms > 1600  # the video starts at "durante"
    assert CLAIM in caption(cards, hashtags(cards))


def test_zoom_filter_moves_in_sub_pixels():
    from factclip.render import zoom_filter

    tl = build_timeline(sample())
    text = zoom_filter(tl)
    assert text.startswith("perspective=") and "interpolation=cubic" in text and "eval=frame" in text
    assert "zoompan" not in text
