"""Load diarized transcript fixtures shipped with the package."""

from importlib.resources import files
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, TypeAdapter

from live_factcheck.providers.mock import UtteranceGold


class FixtureUtterance(BaseModel):
    kind: Literal["utterance"]
    utterance_id: str
    speaker_id: str
    speaker_label: str
    start_ms: int
    end_ms: int
    text: str
    is_final: bool = True
    gold: UtteranceGold = Field(default_factory=UtteranceGold)


class FixtureMerge(BaseModel):
    kind: Literal["speakers_merged"]
    from_speaker_id: str
    to_speaker_id: str
    to_speaker_label: str | None = None


FixtureEvent = Annotated[Union[FixtureUtterance, FixtureMerge], Field(discriminator="kind")]


class Fixture(BaseModel):
    id: str
    title: str
    language: str = "es"
    fictional: bool = True
    note: str = ""
    events: list[FixtureEvent]


_FIXTURE = TypeAdapter(Fixture)


class UnknownFixture(FileNotFoundError):
    pass


def available_fixtures() -> list[str]:
    root = files("live_factcheck").joinpath("fixtures")
    names: list[str] = []
    for entry in root.iterdir():
        name = entry.name
        if name.endswith(".json"):
            names.append(name[: -len(".json")])
    return sorted(names)


def load_fixture(name: str) -> Fixture:
    stem = name.removesuffix(".json")
    path = files("live_factcheck").joinpath(f"fixtures/{stem}.json")
    if not path.is_file():
        known = ", ".join(available_fixtures()) or "(none)"
        raise UnknownFixture(f"Unknown fixture '{stem}'. Available: {known}")
    return _FIXTURE.validate_json(path.read_text(encoding="utf-8"))


def gold_index(fixture: Fixture) -> dict[str, UtteranceGold]:
    gold: dict[str, UtteranceGold] = {}
    for event in fixture.events:
        if isinstance(event, FixtureUtterance):
            gold[event.utterance_id] = event.gold
    return gold
