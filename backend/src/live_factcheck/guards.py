"""Alert gates that do not depend on a provider."""

from live_factcheck.normalize import collapse_ws
from live_factcheck.taxonomy import MIN_QUOTE_CHARS


def quote_verbatim(quote: str, transcript: str) -> bool:
    """True when `quote` appears in `transcript` after whitespace collapse.

    Matching is case-sensitive. A rewritten or paraphrased claim must not be
    shown as the speaker's words.
    """

    collapsed = collapse_ws(quote)
    if len(collapsed) < MIN_QUOTE_CHARS:
        return False
    return collapsed in collapse_ws(transcript)


def should_escalate(*, numerical_or_temporal: bool, verdict: str, confidence: float) -> bool:
    """Escalate before a card is shown.

    Supported verdicts are escalated because jev-1.13.0's published
    false-verification rate on unsupported claims is 23.23% (arXiv:2610.20634).
    Numerical and temporal claims are escalated because decision models are
    not the arithmetic step. Uncertain or low-confidence verdicts are escalated
    because the fast label is not actionable on its own.
    """

    if numerical_or_temporal:
        return True
    if verdict == "supported":
        return True
    if verdict == "uncertain" or confidence < 0.6:
        return True
    return False
