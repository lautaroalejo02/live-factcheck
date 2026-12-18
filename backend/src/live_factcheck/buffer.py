"""Per-speaker rolling window with retroactive speaker merges."""

from dataclasses import dataclass, field


@dataclass
class Utterance:
    utterance_id: str
    speaker_id: str
    speaker_label: str
    start_ms: int
    end_ms: int
    text: str
    is_final: bool
    is_question: bool = False


@dataclass
class RollingSpeakerBuffer:
    """Keeps finalized turns inside a time window and resolves speaker aliases.

    ElevenLabs sends `speakers_merged` when two ids are one person. Ids are
    never reused. Merges can chain, so aliases are applied in receive order
    until a canonical id is reached.
    """

    window_ms: int = 60_000
    utterances: list[Utterance] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)

    def resolve(self, speaker_id: str) -> str:
        seen: set[str] = set()
        while speaker_id in self.aliases and speaker_id not in seen:
            seen.add(speaker_id)
            speaker_id = self.aliases[speaker_id]
        return speaker_id

    def add(self, utterance: Utterance) -> Utterance:
        utterance.speaker_id = self.resolve(utterance.speaker_id)
        self.utterances.append(utterance)
        return utterance

    def merge(self, from_speaker_id: str, to_speaker_id: str, to_label: str | None = None) -> list[str]:
        canonical = self.resolve(to_speaker_id)
        source = self.resolve(from_speaker_id)
        affected: list[str] = []
        if source == canonical:
            self.aliases[from_speaker_id] = canonical
            return affected
        for utterance in self.utterances:
            if self.resolve(utterance.speaker_id) == source or utterance.speaker_id == from_speaker_id:
                utterance.speaker_id = canonical
                if to_label:
                    utterance.speaker_label = to_label
                affected.append(utterance.utterance_id)
        self.aliases[from_speaker_id] = canonical
        if source != from_speaker_id:
            self.aliases[source] = canonical
        return affected

    def window_for(self, speaker_id: str, end_ms: int) -> list[Utterance]:
        canonical = self.resolve(speaker_id)
        start = end_ms - self.window_ms
        return [
            utterance
            for utterance in self.utterances
            if utterance.speaker_id == canonical and utterance.end_ms >= start and utterance.end_ms <= end_ms
        ]

    def last_question(self, before_ms: int) -> Utterance | None:
        for utterance in reversed(self.utterances):
            if utterance.is_question and utterance.end_ms <= before_ms:
                return utterance
        return None

    def transcript_text(self) -> str:
        return "\n".join(utterance.text for utterance in self.utterances)

    def render_window(self, speaker_id: str, end_ms: int, prior_question: Utterance | None) -> str:
        lines: list[str] = []
        if prior_question is not None:
            lines.append(f"[{prior_question.speaker_label}] {prior_question.text}")
        for utterance in self.window_for(speaker_id, end_ms):
            lines.append(f"[{utterance.speaker_label}] {utterance.text}")
        return "\n".join(lines)
