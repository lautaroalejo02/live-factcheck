"""Fill the reviewer-only fields of the sample's cards.json, as a person would.

The sample dialogue and its figures are fictional. This adds a topic to each
card, the comparison figures for the inflation card and the series label that
marks the clip as an example. It does not set `reviewed`: read the cards, then
run `factclip review CARDS --approve`.

Usage: python clip/samples/fill_review.py samples/out/vertical-factclip/cards.json
"""

from __future__ import annotations

import sys
from pathlib import Path

from factclip.cards import Compare, load_cards, save_cards

TOPICS = {
    "dos por ciento": ("Inflación interanual", Compare(said=2, data=4.8, unit="%", period="junio 2026", source="INDEC", data_label="Serie oficial")),
    "doscientos mil": ("Empleo industrial", None),
    "pobreza": ("Pobreza", None),
}


def main() -> int:
    path = Path(sys.argv[1])
    cards = load_cards(path)
    cards.editorial.series = "EJEMPLO FICTICIO"
    for card in cards.cards:
        for needle, (topic, compare) in TOPICS.items():
            if needle in card.quote.lower():
                card.topic = topic
                if compare is not None:
                    card.compare = compare
    save_cards(cards, path)
    print(f"filled topics and figures in {path}; now read it and run: factclip review {path} --approve")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
