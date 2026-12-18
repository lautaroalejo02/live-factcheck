"""Shared Choice / Noul question set for Jev and Perplexity Decider.

One triage call asks every lane-gate question about the same state. Decider
v1.3 can add a `locate` question; mixing locate with decision questions costs
an extra forward pass on that model, so the Decider adapter sends locate in
the same request only when the caller opts in.
"""

from live_factcheck.providers.base import FallacyHit, TriageDecision, TriageRequest
from live_factcheck.providers.prompts import TRIAGE_LANGUAGE_LINE
from live_factcheck.taxonomy import (
    CLARITY_LABELS,
    FALLACY_LABELS,
    NOISE_REASONS,
    NOUL_YES,
    Q_CLARITY,
    Q_CLAIM_SPAN,
    Q_FALLACY,
    Q_NOISE,
    Q_NUMERICAL,
    Q_VERIFIABLE,
)


def triage_state(request: TriageRequest) -> str:
    prior = request.prior_question or "(no hay una pregunta previa en la ventana)"
    return (
        f"{TRIAGE_LANGUAGE_LINE}\n\n"
        f"Prior question:\n{prior}\n\n"
        f"Speaker: {request.speaker_label}\n"
        f"Current turn:\n{request.text}\n\n"
        f"Rolling window:\n{request.window_text}"
    )


def _choice(instructions: str, options: tuple[str, ...]) -> dict[str, object]:
    return {
        "type": "choice",
        "instructions": instructions,
        "criteria": {option: option.replace("_", " ") for option in options},
    }


def _noul(instructions: str, yes: str, no: str) -> dict[str, object]:
    return {
        "type": "noul",
        "instructions": instructions,
        "criteria": {"true": yes, "false": no},
    }


def build_triage_questions(*, include_locate: bool) -> dict[str, object]:
    questions: dict[str, object] = {
        Q_VERIFIABLE: _noul(
            "Does the current turn assert a verifiable factual claim about the world? "
            "Spanish, including Argentine voseo and local idiom, counts as ordinary speech.",
            "A checkable claim about the world, including numbers, dates, prices, inflation, and causal facts.",
            "A question, greeting, opinion with no checkable proposition, or empty turn.",
        ),
        Q_NUMERICAL: _noul(
            "Does the current turn depend on a number, quantity, date, or time span?",
            "A numerical or temporal proposition is present.",
            "No number, date, or duration is material to the turn.",
        ),
        Q_NOISE: _choice(
            "Is the current turn irony, a joke, a hypothetical, or the speaker quoting someone else? "
            "Voseo and Argentine idioms (plata, laburo, emisión, cepo) are not noise by themselves.",
            NOISE_REASONS,
        ),
        Q_CLARITY: _choice(
            "If the current turn responds to the prior question, how directly does it answer? "
            "Use not_applicable when there is no prior question.",
            ("not_applicable", *CLARITY_LABELS),
        ),
        Q_FALLACY: _choice(
            "Which one high-signal fallacy, if any, is the primary move in the current turn? "
            "Choose none when the turn is not one of these fallacies.",
            ("none", *FALLACY_LABELS),
        ),
    }
    if include_locate:
        questions[Q_CLAIM_SPAN] = {
            "type": "locate",
            "instructions": "The shortest verbatim span that states the factual claim, if one is present.",
        }
    return questions


def parse_triage_answers(answers: dict[str, object]) -> TriageDecision:
    """Map a Jev or Decider `answers` object into a TriageDecision.

    Unknown labels fall back to the closed-taxonomy default rather than
    raising, so a provider adding an option cannot crash the socket. The
    caller still applies confidence thresholds before any card is emitted.
    """

    verifiable = _noul_yes(answers.get(Q_VERIFIABLE), default=False)
    numerical = _noul_yes(answers.get(Q_NUMERICAL), default=False)
    noise_choice, noise_confidence = _choice_value(answers.get(Q_NOISE), default="none")
    if noise_choice not in NOISE_REASONS:
        noise_choice = "none"
    clarity_choice, clarity_confidence = _choice_value(answers.get(Q_CLARITY), default="not_applicable")
    clarity = clarity_choice if clarity_choice in CLARITY_LABELS else None
    fallacy_choice, fallacy_confidence = _choice_value(answers.get(Q_FALLACY), default="none")
    fallacies: list[FallacyHit] = []
    if fallacy_choice in FALLACY_LABELS:
        fallacies.append(FallacyHit(label=fallacy_choice, confidence=fallacy_confidence, quote=""))
    span_text, span_start, span_end = _locate_span(answers.get(Q_CLAIM_SPAN))
    return TriageDecision(
        contains_verifiable_claim=verifiable,
        numerical_or_temporal=numerical,
        noise=noise_choice != "none",
        noise_reason=noise_choice,  # type: ignore[arg-type]
        clarity=clarity,  # type: ignore[arg-type]
        clarity_confidence=clarity_confidence,
        fallacies=fallacies,
        claim_span=span_text,
        claim_span_start=span_start,
        claim_span_end=span_end,
    )


def _noul_yes(answer: object, *, default: bool) -> bool:
    if not isinstance(answer, dict):
        return default
    value = answer.get("noul")
    if isinstance(value, (int, float)):
        return float(value) >= NOUL_YES
    return default


def _choice_value(answer: object, *, default: str) -> tuple[str, float]:
    if not isinstance(answer, dict):
        return default, 0.0
    choice = answer.get("choice")
    confidence = answer.get("confidence", 0.0)
    if not isinstance(choice, str):
        return default, 0.0
    if not isinstance(confidence, (int, float)):
        confidence = 0.0
    return choice, max(0.0, min(1.0, float(confidence)))


def _locate_span(answer: object) -> tuple[str | None, int | None, int | None]:
    if not isinstance(answer, dict):
        return None, None, None
    spans = answer.get("spans")
    if not isinstance(spans, list) or not spans:
        return None, None, None
    first = spans[0]
    if not isinstance(first, dict):
        return None, None, None
    text = first.get("text")
    start = first.get("start")
    end = first.get("end")
    if not isinstance(text, str) or not text:
        return None, None, None
    start_i = start if isinstance(start, int) else None
    end_i = end if isinstance(end, int) else None
    return text, start_i, end_i
