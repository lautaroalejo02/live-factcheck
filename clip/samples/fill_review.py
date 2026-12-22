"""Fill the reviewer-only fields of the sample's cards.json, as a person would.

The sample dialogue and its figures are fictional. This adds a topic, a period
and a short identifying excerpt to each card, the comparison figures for the
inflation card, a one-fact explanation within the design's limits (9 words, 42
characters) and the flag that marks the clip as an example. It does not set
`reviewed`: read the cards, then run `factclip review CARDS --approve`.

`--all` also includes every card (the ranking keeps two for a clip this short);
`--one` keeps only the first.

Usage: python clip/samples/fill_review.py samples/out/vertical-factclip/cards.json
"""

from __future__ import annotations

import sys
from pathlib import Path

from factclip.cards import Compare, load_cards, save_cards

# needle: (topic, excerpt, period, explanation, compare)
TOPICS = {
    "dos por ciento": ("Inflación interanual", "Inflación del 2 %", "junio 2026", "La serie oficial marca 4,8 %.",
                       Compare(said=2, data=4.8, unit="%", period="junio 2026", source="INDEC", data_label="inflación anual")),
    "doscientos mil": ("Empleo industrial", "200 mil empleos", "2025", "Es el empleo total, no solo la industria.", None),
    "pobreza": ("Pobreza", "Pobreza diez puntos", "2026", "La pobreza bajó diez puntos, según la EPH.", None),
}


def main() -> int:
    path = Path(sys.argv[1])
    cards = load_cards(path)
    cards.editorial.series = "EJEMPLO FICTICIO"
    for index, card in enumerate(sorted(cards.cards, key=lambda c: c.start_ms)):
        if "--all" in sys.argv:
            card.include = True
        if "--one" in sys.argv:
            card.include = index == 0
        for needle, (topic, excerpt, period, explanation, compare) in TOPICS.items():
            if needle in card.quote.lower():
                card.topic, card.excerpt, card.period, card.explanation = topic, excerpt, period, explanation
                if compare is not None:
                    card.compare = compare
    save_cards(cards, path)
    print(f"filled topics and figures in {path}; now read it and run: factclip review {path} --approve")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
