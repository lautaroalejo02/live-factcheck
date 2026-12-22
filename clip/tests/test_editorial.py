"""Template copy, number formatting, analyze prefill, and the synthesized cues."""

import math

import pytest

from factclip import editorial
from factclip.cards import CardsFile, Compare
from factclip.sfx import RATE, cue_sound, cue_track
from factclip.timeline import Cue


def cards(card_overrides=None, editorial_fields=None, speakers=None):
    card = {"id": "c1", "start_ms": 1000, "end_ms": 3000, "speaker_id": "speaker_1",
            "quote": "Entregamos 800 viviendas.", "verdict": "refuted", "explanation": "El registro cuenta 320."}
    card.update(card_overrides or {})
    data = {"video": {"width": 720, "height": 1280, "duration_ms": 10000}, "cards": [card],
            "transcript": [{"utterance_id": "t1", "start_ms": 1000, "end_ms": 3000, "text": "Entregamos 800 viviendas."}]}
    if editorial_fields is not None:
        data["editorial"] = editorial_fields
    if speakers is not None:
        data["speakers"] = speakers
    return CardsFile.model_validate(data)


@pytest.mark.parametrize(("value", "text"), [(800, "800"), (4.8, "4,8"), (200000, "200.000"), (1234.5, "1.234,5"), (2.0, "2"), (0.125, "0,13")])
def test_numbers_use_es_ar_conventions(value, text):
    assert editorial.format_number(value) == text


def test_measures_keep_short_units():
    assert editorial.format_measure(4.8, "%") == "4,8\u00a0%"
    assert editorial.format_measure(800, "viviendas") == "800"


def test_hook_from_reviewed_figures_or_a_neutral_question():
    compare = {"said": 800, "data": 320, "unit": "viviendas", "source": "Registro"}
    assert editorial.hook_question(cards({"compare": compare})) == "¿Posta 800 viviendas?"
    assert editorial.hook_question(cards({"compare": {**compare, "unit": "%", "said": 2}})) == "¿Posta 2\u00a0%?"
    assert editorial.hook_question(cards()) == editorial.FALLBACK_QUESTION
    written = cards(editorial_fields={"hook_question": "¿Entregaron 800 viviendas?"})
    assert editorial.hook_question(written) == "¿Entregaron 800 viviendas?"


def test_hook_splits_around_its_figure():
    assert editorial.split_hook("¿Entregaron 800 viviendas?") == ("¿Entregaron", "800", "viviendas?")
    assert editorial.split_hook("¿Posta 2\u00a0%?") == ("¿Posta", "2\u00a0%", "?")
    assert editorial.split_hook("¿Es cierto lo que dijo?") == ("¿Es cierto lo que dijo?", "", "")


def test_kicker_uses_only_confirmed_names():
    assert editorial.hook_kicker(cards()) == ""
    assert editorial.hook_kicker(cards(speakers={"speaker_1": "Intendente"})) == "INTENDENTE"
    assert editorial.hook_kicker(cards(editorial_fields={"hook_kicker": "Intendente / 12 jun 2026"})) == "INTENDENTE / 12 JUN 2026"


def test_hook_with_an_unbacked_figure_is_flagged():
    assert editorial.hook_problem(cards(editorial_fields={"hook_question": "¿Entregaron 800 viviendas?"})) is None
    problem = editorial.hook_problem(cards(editorial_fields={"hook_question": "¿Entregaron 900 viviendas?"}))
    assert problem and "900" in problem


def test_series_cta_topic_and_heading_defaults():
    c = cards()
    assert editorial.series(c) == "EN FOCO" and editorial.cta(c) == "Seguinos para más chequeos"
    assert editorial.topic(c.cards[0]) == "Entregamos 800 viviendas."
    assert editorial.topic(cards({"topic": "Viviendas entregadas"}).cards[0]) == "Viviendas entregadas"
    assert [editorial.recap_heading(n) for n in (0, 1, 4)] == ["Sin chequeos en este clip", "1 chequeo", "4 chequeos"]


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        ("Entregamos 800 viviendas.", Compare(said=800)),
        ("La inflación está en 4,8 % anual.", Compare(said=4.8, unit="%")),
        ("Creamos 200.000 empleos.", Compare(said=200000)),
        ("Bajó al 2 por ciento.", Compare(said=2, unit="%")),
        ("En 2025 hicimos todo.", None),  # a year is not a figure
        ("Pasamos de 3 a 5 barrios.", None),  # two figures: the reviewer decides
        ("Subió 2.5 puntos.", None),  # ambiguous decimal mark
        ("La inflación está en el dos por ciento.", None),  # words, not digits
    ],
)
def test_analyze_prefills_only_the_unambiguous_said_figure(quote, expected):
    assert editorial.prefill_compare(quote) == expected


def test_prefilled_comparison_is_not_drawable_until_reviewed():
    compare = editorial.prefill_compare("Entregamos 800 viviendas.")
    assert compare is not None and compare.data is None and not compare.drawable()


# ---- cues ----

@pytest.mark.parametrize(("kind", "ms"), [("whoosh", 100), ("impact", 115), ("tick_low", 36), ("tick_high", 36), ("chime", 140)])
def test_cues_have_the_recipe_length_and_unit_peak(kind, ms):
    sound = cue_sound(kind)
    assert len(sound) == int(ms / 1000 * RATE)
    assert max(abs(x) for x in sound) == pytest.approx(1.0, abs=1e-3)
    assert abs(sound[0]) < 0.05  # starts from silence: no click


def test_cue_track_places_cues_at_frame_times_and_levels():
    track = cue_track([Cue("impact", 30, -10.0), Cue("tick_low", 60, -21.0)], 90, 30, -6.0)
    assert len(track) == 90 * 1600
    assert all(x == 0 for x in track[: 30 * 1600])
    impact_peak = max(abs(x) for x in track[30 * 1600: 60 * 1600])
    tick_peak = max(abs(x) for x in track[60 * 1600:])
    assert 20 * math.log10(impact_peak) == pytest.approx(-16.0, abs=0.05)
    assert 20 * math.log10(tick_peak) == pytest.approx(-27.0, abs=0.05)


def test_noise_cues_are_deterministic():
    assert cue_sound("whoosh") == cue_sound("whoosh")
