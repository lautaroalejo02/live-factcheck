import pytest

from live_factcheck.guards import quote_verbatim, should_escalate
from live_factcheck.normalize import normalize_claim


def test_verbatim_quote_is_case_sensitive_and_has_a_minimum_length() -> None:
    transcript = "The unemployment rate is two percent, the lowest in history."
    assert quote_verbatim("The unemployment rate is two percent, the lowest in history.", transcript)
    assert quote_verbatim("The unemployment rate is two percent,\nthe lowest in history.", transcript)
    assert not quote_verbatim("the unemployment rate is two percent, the lowest in history.", transcript)
    assert not quote_verbatim("too short", transcript)
    assert not quote_verbatim("this sentence was never spoken by anyone", transcript)


def test_escalation_policy() -> None:
    assert should_escalate(numerical_or_temporal=True, verdict="refuted", confidence=0.95)
    assert should_escalate(numerical_or_temporal=False, verdict="supported", confidence=0.99)
    assert should_escalate(numerical_or_temporal=False, verdict="uncertain", confidence=0.9)
    assert should_escalate(numerical_or_temporal=False, verdict="refuted", confidence=0.5)
    assert not should_escalate(numerical_or_temporal=False, verdict="refuted", confidence=0.8)


def test_normalize_claim_is_stable() -> None:
    assert normalize_claim("The Unemployment Rate, is TWO percent!") == "the unemployment rate is two percent"
    with pytest.raises(TypeError):
        normalize_claim(None)  # type: ignore[arg-type]
