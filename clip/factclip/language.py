"""A cheap check for transcript text that drifted out of Spanish.

Speech-to-text can switch language mid-speech: Parakeet wrote "Hoy a 30% of commercial
exterior from the PBI" for a Spanish sentence. A sentence like that is not a quote anyone can
put on screen or send to claim extraction, so scout flags it for a person to read first.

The test counts English (and a few unambiguous Italian) function words that are not also
Spanish words: "the", "of", "with", "when" count; "a", "no", "he", "has", "me", "son", "come"
and "fue" do not. Proper names and loanwords ("marketing", "Trump") are not in the list, so
they do not trip it. It is a word list, not a language model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Only words that are not Spanish words too. Checked against common Spanish: no "a", "no",
# "he", "has", "me", "son", "come", "fue", "sin", "so", "as", "de", "en", "con", "un".
FOREIGN_WORDS = frozenset("""
the of and with when from to is are was were have having this that which what where who
we they our their it its for by at an in on or but not be been being will would there these
those than then also about into very you your my his her him one two three year years
million millions billion dollars thousand society because while after before during over
under through only just more most such each other some any can could should does did done
make made get got here how why people government
il della nella anche molto perché
""".split())

_WORD = re.compile(r"[A-Za-zÀ-ÿ']+")
MIN_HITS = 2
MIN_SHARE = 0.15


@dataclass(frozen=True)
class LanguageCheck:
    words: int
    foreign: list[str]

    @property
    def mixed(self) -> bool:
        hits = len(self.foreign)
        return hits >= MIN_HITS or (hits >= 1 and self.words and hits / self.words >= MIN_SHARE)

    def warning(self) -> str:
        if not self.mixed:
            return ""
        shown = ", ".join(dict.fromkeys(word.lower() for word in self.foreign[:6]))
        return (f"looks language-mixed ({len(self.foreign)} non-Spanish word(s): {shown}): "
                "listen to it before using it; the transcript may have drifted out of Spanish")


def check_language(text: str) -> LanguageCheck:
    words = _WORD.findall(text)
    return LanguageCheck(len(words), [word for word in words if word.lower() in FOREIGN_WORDS])


def language_warning(text: str) -> str:
    """Empty when the text reads as Spanish; otherwise why it looks mixed."""

    return check_language(text).warning()
