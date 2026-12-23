"""`factclip sources`: where to get footage legitimately, read from an editable data file.

The file is `factclip/footage_sources.json` (schema `factclip-sources@1`, documented in
clip/README.md "Footage sources"). It is written by hand, not scraped: each entry says
what the site itself states about reuse (`licence_confirmed`, quoted, with the page it
came from) and what must still be asked (`must_ask`). An empty `licence_confirmed` means
nothing was found on the site; never fill it from memory. The tool never downloads video.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_SOURCES = Path(__file__).with_name("footage_sources.json")


class FootageSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    url: str
    url_status: str = ""
    also: list[str] = Field(default_factory=list)
    offers: str = ""
    licence: str = "unknown"
    licence_confirmed: str = ""
    licence_url: str = ""
    must_ask: str = ""
    contact: str = ""
    attribution: str = ""
    eras: str = ""


class SourcesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: str = "factclip-sources@1"
    about: str = ""
    checked_on: str = ""
    sources: list[FootageSource] = Field(default_factory=list)


def load_sources(path: str | Path | None = None) -> SourcesFile:
    return SourcesFile.model_validate_json(Path(path or DEFAULT_SOURCES).read_text(encoding="utf-8"))


def print_sources(sources: SourcesFile, only: str | None = None) -> None:
    print(f"footage sources (checked {sources.checked_on or 'n/a'}); the tool never downloads video\n")
    chosen = [s for s in sources.sources if not only or s.id == only]
    if only and not chosen:
        print(f"no source {only!r}; ids: {', '.join(s.id for s in sources.sources)}")
        return
    for source in chosen:
        confirmed = "CONFIRMED on the site" if source.licence_confirmed else "NOT confirmed"
        print(f"[{source.id}] {source.name}")
        print(f"  {source.url}  ({source.url_status or 'status not recorded'})")
        for extra in source.also:
            print(f"  {extra}")
        if source.offers:
            print(f"  offers:   {source.offers}")
        print(f"  licence:  {source.licence} ({confirmed})")
        if source.licence_confirmed:
            print(f"  says:     {source.licence_confirmed}")
            if source.licence_url:
                print(f"  from:     {source.licence_url}")
        if source.must_ask:
            print(f"  ask:      {source.must_ask}")
        if source.contact:
            print(f"  contact:  {source.contact}")
        if source.attribution:
            print(f"  credit:   {source.attribution}")
        print()
