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
    assert editorial.hook_question(cards({"compare": compare})) == "¿De verdad 800 viviendas?"
    assert editorial.hook_question(cards({"compare": {**compare, "unit": "%", "said": 2}})) == "¿De verdad 2\u00a0%?"
    assert editorial.hook_question(cards()) == editorial.FALLBACK_QUESTION
    written = cards(editorial_fields={"hook_question": "¿Entregaron 800 viviendas?"})
    assert editorial.hook_question(written) == "¿Entregaron 800 viviendas?"


def test_hook_splits_around_its_figure():
    assert editorial.split_hook("¿Entregaron 800 casas?") == ("¿Entregaron", "800", "casas?")
    assert editorial.split_hook("¿De verdad 2\u00a0%?") == ("¿De verdad", "2\u202f%?", "")
    assert editorial.split_hook("¿800 casas?") == ("", "¿800", "casas?")
    assert editorial.split_hook("¿Es cierto lo que dijo?") == ("¿Es cierto lo que dijo?", "", "")


def test_hook_lines_put_the_figure_or_key_phrase_in_the_middle():
    lines = editorial.hook_lines("¿Entregaron 800 casas?")
    assert [(line["text"], line["role"]) for line in lines] == [("¿Entregaron", "pre"), ("800", "figure"), ("casas?", "post")]
    lines = editorial.hook_lines("¿Bajó la pobreza diez puntos?")
    assert [line["role"] for line in lines] == ["pre", "key", "post"]
    assert all(len(line["text"]) <= editorial.HOOK_LINE_CHARS for line in lines)
    assert " ".join(line["text"] for line in lines if line["text"]) == "¿Bajó la pobreza diez puntos?"
    assert [line["text"] for line in editorial.hook_lines("¿Cierto?")] == ["", "¿Cierto?", ""]
    assert editorial.cover_lines("¿Entregaron 800 casas?") == ["¿Entregaron", "800 casas?"]


def test_kicker_uses_only_confirmed_names_and_the_flag_only_short_ones():
    assert editorial.hook_kicker(cards()) == ""
    assert editorial.flag_text(cards()) == ""  # unknown speaker: no flag
    assert editorial.flag_text(cards(speakers={"speaker_1": "Intendente"})) == "INTENDENTE"
    long = cards(editorial_fields={"hook_kicker": "Ana Pérez, intendenta · 12/6/2026"})
    assert editorial.hook_kicker(long) == "Ana Pérez, intendenta · 12/6/2026" and editorial.flag_text(long) == ""
    assert editorial.flag_text(cards(editorial_fields={"series": "Ejemplo ficticio"})) == "EJEMPLO FICTICIO"


def test_hook_with_an_unbacked_figure_is_flagged():
    assert editorial.hook_problem(cards(editorial_fields={"hook_question": "¿Entregaron 800 viviendas?"})) is None
    problem = editorial.hook_problem(cards(editorial_fields={"hook_question": "¿Entregaron 900 viviendas?"}))
    assert problem and "900" in problem


def test_topic_subject_and_credit():
    c = cards()
    assert editorial.topic(c.cards[0]) == "Entregamos 800…"  # the claim cut to 22 characters
    assert editorial.topic(cards({"topic": "Viviendas entregadas"}).cards[0]) == "Viviendas entregadas"
    excerpt = cards({"topic": "Viviendas", "excerpt": "800 casas en junio"}).cards[0]
    assert editorial.subject(excerpt) == "Viviendas" and editorial.subject(excerpt, delayed=True) == "800 casas en junio"
    assert editorial.credit(c.cards[0]) is None  # no source: no public verdict
    sourced = cards({"sources": [{"name": "Registro de Obras"}], "period": "junio 2026"}).cards[0]
    assert editorial.credit(sourced) == "Fuente: Registro de Obras · junio 2026"


def test_pair_shows_reviewed_comparable_figures_only():
    compare = {"said": 800, "data": 320, "unit": "casas", "source": "Registro", "period": "junio 2026"}
    card = cards({"compare": compare, "sources": [{"name": "Registro"}]}).cards[0]
    assert editorial.pair(card) == {"unit": "CASAS", "said": "800", "data": "320"}
    assert editorial.credit(card) == "Fuente: Registro · junio 2026"  # period from compare
    percent = cards({"compare": {**compare, "unit": "%", "said": 2, "data": 4.8, "data_label": "inflación anual"},
                     "sources": [{"name": "Registro"}]}).cards[0]
    assert editorial.pair(percent) == {"unit": "INFLACIÓN ANUAL", "said": "2\u202f%", "data": "4,8\u202f%"}
    assert editorial.pair(cards({"compare": compare, "sources": [{"name": "Otro"}]}).cards[0]) is None
    assert editorial.pair(cards({"compare": compare, "sources": [{"name": "Registro"}], "verdict": "uncertain"}).cards[0]) is None


def test_fact_lines_balance_two_lines_of_21():
    assert editorial.fact_lines("Se entregaron 320 casas.") == ["Se entregaron", "320 casas."]
    assert editorial.fact_lines("Bajó.") == ["Bajó."]
    lines = editorial.fact_lines("Es el empleo total, no solo la industria.")
    assert len(lines) == 2 and all(len(line) <= 21 for line in lines)


def test_copy_problems_name_the_element_and_the_limit():
    long = cards({"explanation": "La serie oficial del registro marca 320 casas entregadas en junio.",
                  "topic": "Casas entregadas en el mes de junio", "sources": [{"name": "Registro Nacional de Obras Públicas"}]},
                 editorial_fields={"hook_question": "¿Es verdad que entregaron 800 viviendas en junio?"})
    notes = "\n".join(editorial.copy_problems(long))
    assert "hook question is 49 characters, limit 36" in notes
    assert "c1 topic is 35 characters, limit 22" in notes
    assert "c1 explanation is 66 characters, limit 42" in notes
    assert "c1 source name is 35 characters, limit 24" in notes
    fine = cards({"explanation": "Se entregaron 320 casas.", "topic": "Casas", "sources": [{"name": "Registro"}]},
                 editorial_fields={"hook_question": "¿Entregaron 800 viviendas?"})
    assert editorial.copy_problems(fine) == []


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

@pytest.mark.parametrize(("kind", "ms"), [("hook", 74), ("impact_low", 190), ("impact_high", 45), ("fact", 112)])
def test_cues_have_the_recipe_length_and_unit_peak(kind, ms):
    sound = cue_sound(kind)
    assert len(sound) == round(ms / 1000 * RATE)
    assert max(abs(x) for x in sound) == pytest.approx(1.0, abs=1e-3)
    assert sound[0] == 0  # linear attack from zero: no click
    assert abs(sound[-1]) < 1e-4  # decays to 0.00001


def test_cue_track_places_cues_at_frame_times_and_levels():
    track = cue_track([Cue("impact_low", 30, -18.0), Cue("fact", 60, -26.0)], 90, 30)
    assert len(track) == 90 * 1600
    assert all(x == 0 for x in track[: 30 * 1600])
    impact_peak = max(abs(x) for x in track[30 * 1600: 60 * 1600])
    fact_peak = max(abs(x) for x in track[60 * 1600:])
    assert 20 * math.log10(impact_peak) == pytest.approx(-18.0, abs=0.05)
    assert 20 * math.log10(fact_peak) == pytest.approx(-26.0, abs=0.05)


def test_cues_are_deterministic():
    assert cue_sound("impact_low") == cue_sound("impact_low")


def test_a_short_question_without_a_figure_uses_the_fewest_lines():
    from factclip.editorial import hook_lines

    assert [slot["text"] for slot in hook_lines("¿Es cierto lo que dijo?")] == ["¿Es cierto", "lo que dijo?", ""]
