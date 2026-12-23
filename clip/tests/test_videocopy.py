"""The video-copy step with fake chat providers: no vendor is called."""

import asyncio
import json

from live_factcheck.config import Settings

from factclip.analyze import prepare_for_video
from factclip.cards import CardsFile, ClipContext
from factclip.videocopy import (
    COPY_LIMIT,
    chat_client_for,
    fit_sentences,
    strip_citations,
    unbacked,
    write_video_copy,
)

LONG = (
    "Según datos del INDEC, la tasa de desocupación pasó de 6,2 % en el cuarto trimestre de 2023 a 7,6 % en el "
    "primer trimestre de 2024 [1][2]. La suba se explica por la caída de la actividad [3]. Otros relevamientos "
    "privados muestran una tendencia parecida, aunque con diferencias de método que conviene mirar con cuidado [4]."
)


def cards_file(**editorial) -> CardsFile:
    return CardsFile.model_validate(
        {
            "video": {"path": "clip.mp4", "width": 1280, "height": 720, "duration_ms": 45000},
            "speakers": {"speaker_0": ""},
            "providers": {"triage": "decider"},
            "cards": [
                {"id": "c1", "start_ms": 2000, "end_ms": 6000, "speaker_id": "speaker_0",
                 "quote": "No aumentó el desempleo, bajó al 6 por ciento.", "claim": "El desempleo no aumentó.",
                 "verdict": "refuted", "explanation": LONG, "confidence": 0.9, "escalated": True,
                 "sources": [{"name": "INDEC", "url": "https://www.indec.gob.ar/eph", "title": "INDEC, mercado de trabajo"}]},
                {"id": "c2", "start_ms": 9000, "end_ms": 13000, "speaker_id": "speaker_0",
                 "quote": "La inflación de marzo fue del 3,7 por ciento.", "claim": "La inflación de marzo de 2025 fue de 3,7 %.",
                 "verdict": "supported", "confidence": 0.8, "escalated": True,
                 "explanation": "El INDEC informó una inflación mensual de 3,7 % para marzo de 2025 [1].",
                 "sources": [{"name": "INDEC", "url": "https://www.indec.gob.ar/ipc", "title": "INDEC, IPC marzo 2025"}]},
            ],
            "transcript": [],
            "editorial": editorial,
        }
    )


class FakeChat:
    name = "fake/model"

    def __init__(self, reply) -> None:
        self.reply = reply
        self.calls: list[tuple[str, str]] = []

    async def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply, ensure_ascii=False)


GOOD = {
    "headline": "No aumentó el desempleo",
    "hook_question": "¿Es cierto que no aumentó el desempleo?",
    "cards": [
        {"id": "c1", "explanation": "Subió de 6,2 % a 7,6 % en 2024.",
         "topic": "Desempleo", "compare": {"said": 6, "data": 7.6, "unit": "%", "period": "2024", "source": "INDEC"}},
        {"id": "c2", "explanation": "Fue de 3,7 % en marzo de 2025.", "topic": "Inflación de marzo",
         "compare": None},
    ],
}


def test_model_copy_is_used_when_every_figure_is_in_the_evidence():
    cards = cards_file()
    chat = FakeChat(GOOD)
    report = asyncio.run(write_video_copy(cards, chat))
    assert len(chat.calls) == 1  # one call per clip
    system, user = chat.calls[0]
    assert "rioplatense" in system and "42 caracteres" in system and "9 palabras" in system
    assert "44 caracteres" in system and "22 caracteres" in system and "5 caracteres" in system
    assert "32 caracteres" in system and "nunca a la persona" in system
    assert LONG in user and '"principal": true' in user
    c1, c2 = cards.cards
    assert c1.explanation == "Subió de 6,2 % a 7,6 % en 2024." and len(c1.explanation) <= COPY_LIMIT
    assert c1.pipeline_explanation == LONG  # the reviewer keeps the full check
    assert c1.topic == "Desempleo"
    assert c1.compare is not None and (c1.compare.said, c1.compare.data, c1.compare.source) == (6, 7.6, "INDEC")
    assert c2.topic == "Inflación de marzo" and c2.compare is None
    assert cards.editorial.hook_question == "¿Es cierto que no aumentó el desempleo?"
    assert cards.editorial.headline == "No aumentó el desempleo" and report.headline == "No aumentó el desempleo"
    assert report.model_cards == ["c1", "c2"] and report.origin == "model fake/model"
    assert all(card.reviewed is False for card in cards.cards)


def test_an_invented_figure_falls_back_to_the_original_cut_at_a_sentence():
    reply = json.loads(json.dumps(GOOD))
    reply["cards"][0]["explanation"] = "Subió al 8,1 %."  # 8,1 is not in the evidence
    reply["cards"][1]["explanation"] = "Fue 3,7 %, la mitad que en 2024."  # "mitad", 2024
    cards = cards_file()
    report = asyncio.run(write_video_copy(cards, FakeChat(reply)))
    c1, c2 = cards.cards
    assert "8,1" in report.fallback_cards["c1"]
    assert c1.explanation == "La tasa de desocupación pasó…"  # the source line carries "Según datos del INDEC"
    assert "[" not in c1.explanation and len(c1.explanation) <= COPY_LIMIT
    assert c1.copy_note.startswith("template: model copy rejected") and "check it keeps the qualifier" in c1.copy_note
    assert c2.explanation == "El INDEC informó una inflación mensual…"
    assert "mitad" in report.fallback_cards["c2"] or "2024" in report.fallback_cards["c2"]
    # The topic and compare of a card are checked on their own.
    assert c1.topic == "Desempleo"


def test_compare_needs_both_figures_in_the_evidence_and_a_listed_source():
    reply = json.loads(json.dumps(GOOD))
    reply["cards"][0]["compare"] = {"said": 6, "data": 9.9, "unit": "%", "source": "INDEC"}
    reply["cards"][1]["compare"] = {"said": 3.7, "data": 3.7, "unit": "%", "source": "Reuters"}
    cards = cards_file()
    asyncio.run(write_video_copy(cards, FakeChat(reply)))
    c1, c2 = cards.cards
    assert c1.compare is None and "9.9" in c1.copy_note
    assert c2.compare is None and "not one of the card's sources" in c2.copy_note


def test_hook_with_a_figure_the_speaker_did_not_say_is_dropped():
    reply = json.loads(json.dumps(GOOD))
    reply["hook_question"] = "¿El desempleo está en 7,6 %?"
    cards = cards_file()
    report = asyncio.run(write_video_copy(cards, FakeChat(reply)))
    assert cards.editorial.hook_question == ""
    assert any("hook question not used" in warning for warning in report.warnings)


def test_hook_gets_spanish_question_marks():
    reply = json.loads(json.dumps(GOOD))
    reply["hook_question"] = "\"Es cierto que no aumentó el desempleo\""
    cards = cards_file()
    asyncio.run(write_video_copy(cards, FakeChat(reply)))
    assert cards.editorial.hook_question == "¿Es cierto que no aumentó el desempleo?"


def test_broken_reply_or_failing_vendor_uses_the_template_for_every_card():
    for reply in ("no JSON here", RuntimeError("HTTP 503")):
        cards = cards_file()
        report = asyncio.run(write_video_copy(cards, FakeChat(reply)))
        assert report.origin.startswith("template")
        assert set(report.fallback_cards) == {"c1", "c2"}
        assert all("[" not in card.explanation and len(card.explanation) <= COPY_LIMIT for card in cards.cards)
        assert report.warnings


def test_no_chat_provider_means_template_copy_and_no_call():
    cards = cards_file()
    report = asyncio.run(write_video_copy(cards, None))
    assert report.origin.startswith("template (no chat provider")
    assert cards.cards[1].explanation == "El INDEC informó una inflación mensual…"
    assert chat_client_for(Settings()) is None  # pytest has every key empty


def test_chat_client_follows_the_chat_provider_setting():
    perplexity = chat_client_for(Settings(chat_provider="perplexity", perplexity_api_key="k", escalation_model="perplexity/glm-5.3"))
    assert perplexity is not None and perplexity.name == "perplexity/perplexity/glm-5.3"
    assert chat_client_for(Settings(chat_provider="perplexity", perplexity_api_key="k")) is None  # no model
    anthropic = chat_client_for(Settings(anthropic_api_key="k", rewrite_model="m"))
    assert anthropic is not None and anthropic.name == "anthropic/m"
    assert chat_client_for(Settings(chat_provider="openai", openai_api_key="", escalation_model="m")) is None


def test_text_helpers():
    assert strip_citations("Bajó 2 % [1][2], según el INDEC [3, 4].") == "Bajó 2 %, según el INDEC."
    assert unbacked("pasó de 6,2 % a 7,6 %", "de 6.2 a 7,6") == []
    assert unbacked("fue la mitad", "fue de 3 %") == ["mitad"]
    assert unbacked("doscientos mil empleos", "doscientos mil empleos en 2025") == []
    text, mid = fit_sentences(LONG)
    assert mid and len(text) <= COPY_LIMIT and not text.startswith("Según")
    text, mid = fit_sentences("Se entregaron 320 casas. El resto sigue en obra según el registro.")
    assert (text, mid) == ("Se entregaron 320 casas.", False)
    text, mid = fit_sentences("Según el registro, se entregaron 320 casas.")
    assert (text, mid) == ("Se entregaron 320 casas.", False)
    one = "Una sola oración muy larga " + "con muchas palabras, " * 10 + "que nunca termina."
    text, mid = fit_sentences(one)
    assert mid and text.endswith("…") and len(text) <= COPY_LIMIT


def test_prepare_for_video_names_the_speaker_ranks_and_writes_copy_without_reviewing():
    cards = cards_file()
    chat = FakeChat(GOOD)
    context = ClipContext(speaker="Ana Pérez", speaker_role="ministra", date="2025-04-14", event="Conferencia de prensa")
    warnings = asyncio.run(prepare_for_video(cards, settings=Settings(), context=context, chat=chat))
    assert cards.speakers["speaker_0"] == "Ana Pérez"
    assert cards.editorial.hook_kicker == "Ana Pérez, ministra · Conferencia de prensa · 14/4/2025"
    assert cards.providers["video_copy"] == "model fake/model"
    assert all(card.selection for card in cards.cards)
    assert not any(card.reviewed for card in cards.cards)
    assert isinstance(warnings, list)


def test_mock_lanes_never_call_a_configured_chat_provider(monkeypatch):
    cards = cards_file()
    cards.providers = {"lanes": "mock (gold answers from the transcript)"}
    settings = Settings(chat_provider="perplexity", perplexity_api_key="k", escalation_model="m")

    def boom(*args, **kwargs):
        raise AssertionError("no vendor call with mock lanes")

    monkeypatch.setattr("factclip.videocopy._CompletionsChat.complete", boom)
    asyncio.run(prepare_for_video(cards, settings=settings))
    assert cards.providers["video_copy"].startswith("template")


def test_spoken_numbers_back_digits_by_value():
    from factclip.videocopy import spoken_numbers

    assert [v for _, v in spoken_numbers("está en el dos por ciento")] == [2]
    assert [v for _, v in spoken_numbers("creamos doscientos mil empleos")] == [200000]
    assert [v for _, v in spoken_numbers("un millón doscientos mil")] == [1_200_000]
    assert [v for _, v in spoken_numbers("bajó cuatro coma ocho puntos")] == [4.8]
    assert [v for _, v in spoken_numbers("treinta y cinco años")] == [35]
    assert spoken_numbers("un gobierno y una oposición") == []
    assert unbacked("No fue 2 %, fue 4,8 %", "dijo dos por ciento; el INDEC marca 4,8 %") == []
    assert unbacked("fueron 300.000", "creamos doscientos mil empleos") == ["300.000"]
    assert unbacked("cuarenta mil", "40.000 puestos") == []


def test_compare_said_can_come_from_a_figure_spoken_in_words():
    cards = cards_file()
    cards.cards[0].quote = "No aumentó el desempleo, bajó al seis por ciento."
    asyncio.run(write_video_copy(cards, FakeChat(GOOD)))
    assert cards.cards[0].compare is not None and cards.cards[0].compare.said == 6


def test_model_copy_over_the_design_limits_is_rejected():
    reply = json.loads(json.dumps(GOOD))
    reply["cards"][0]["explanation"] = "Subió: pasó de 6,2 % a 7,6 % entre fines de 2023 y 2024."  # 57 characters
    reply["cards"][1]["topic"] = "La inflación del mes de marzo"  # 6 words
    reply["cards"][0]["compare"] = {"said": 6, "data": 7.6, "unit": "%", "period": "1.er trimestre 2024", "source": "INDEC"}
    reply["hook_question"] = "¿Es verdad que no aumentó el desempleo en todo el país entero?"
    cards = cards_file()
    report = asyncio.run(write_video_copy(cards, FakeChat(reply)))
    c1, c2 = cards.cards
    assert "limit 42" in report.fallback_cards["c1"]
    assert c2.topic == "" and "topic rejected" in c2.copy_note
    assert c1.compare is None and "period" in c1.copy_note
    assert cards.editorial.hook_question == "" and any("44 characters" in w for w in report.warnings)


def test_compare_figures_longer_than_five_characters_fall_back_to_prose():
    from factclip.videocopy import parse_compare

    cards = cards_file()
    card = cards.cards[0]
    card.quote = "Creamos 200.000 empleos."
    card.pipeline_explanation = "El registro marca 120.000 empleos [1]."
    compare, problem = parse_compare({"said": 200000, "data": 120000, "unit": "empleos", "source": "INDEC"}, card)
    assert compare is None and "over 5 characters" in problem
