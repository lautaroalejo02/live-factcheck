"""Provider interfaces. Live adapters implement these; replay uses the mocks."""

from abc import ABC, abstractmethod
from typing import Literal

from pydantic import BaseModel, Field

from live_factcheck.protocol import SourceLink
from live_factcheck.statement_context import StatementContext
from live_factcheck.taxonomy import RETRIEVAL_MIN_COSINE, ClarityLabel, FallacyLabel, NoiseReason, VerdictLabel


class ProviderNotConfigured(RuntimeError):
    def __init__(self, provider: str, env_var: str) -> None:
        super().__init__(f"{provider} requires {env_var}")
        self.provider = provider
        self.env_var = env_var


class ProviderUnavailable(RuntimeError):
    """A configured provider failed at call time: timeout, HTTP error, bad payload.

    Live adapters raise this instead of leaking transport exceptions. The
    pipeline degrades that lane for the turn and keeps the socket open.
    """

    def __init__(self, provider: str, detail: str) -> None:
        super().__init__(f"{provider} unavailable: {detail}")
        self.provider = provider
        self.detail = detail


class TriageRequest(BaseModel):
    utterance_id: str
    speaker_id: str
    speaker_label: str
    text: str
    window_text: str
    prior_question: str | None = None


class FallacyHit(BaseModel):
    label: FallacyLabel
    confidence: float = Field(ge=0, le=1)
    quote: str


class TriageDecision(BaseModel):
    contains_verifiable_claim: bool = False
    numerical_or_temporal: bool = False
    noise: bool = False
    noise_reason: NoiseReason = "none"
    is_question: bool = False
    clarity: ClarityLabel | None = None
    clarity_confidence: float = 0
    fallacies: list[FallacyHit] = Field(default_factory=list)
    claim_span: str | None = None
    claim_span_start: int | None = None
    claim_span_end: int | None = None

    @classmethod
    def neutral(cls) -> "TriageDecision":
        return cls()


class RewriteRequest(BaseModel):
    utterance_id: str
    text: str
    window_text: str
    # Upper bound on claims `ClaimRewriter.extract` may return for this turn.
    max_claims: int = Field(default=1, ge=1)
    # Who is speaking and when, when the operator gave it. None leaves the prompt as it is.
    context: StatementContext | None = None


class ClaimItem(BaseModel):
    """One checkable claim extracted from a turn.

    `quote` is what the model says the speaker literally said. The pipeline keeps
    the item only if `quote_verbatim(quote, turn)` holds. `quote` is None when the
    rewriter returned plain text (the single-claim path).
    """

    quote: str | None = None
    standalone_claim: str


class FactCheckRequest(BaseModel):
    utterance_id: str
    claim: str
    numerical_or_temporal: bool
    # The statement's date and speaker. The evidence judge weighs sources against it.
    context: StatementContext | None = None


class FactCheckResult(BaseModel):
    verdict: VerdictLabel
    confidence: float = Field(ge=0, le=1)
    explanation: str
    sources: list[SourceLink] = Field(default_factory=list)
    escalated: bool = False
    # Rendered search snippets the fast verdict was judged on. Internal only:
    # the escalator reads it; it is not cached and not sent on the wire.
    evidence: str = Field(default="", exclude=True)


class EscalationRequest(BaseModel):
    utterance_id: str
    claim: str
    fast: FactCheckResult
    numerical_or_temporal: bool
    context: StatementContext | None = None


class ContradictionRequest(BaseModel):
    new_utterance_id: str
    new_claim: str
    new_quote: str
    prior_claim_id: str
    prior_normalized_claim: str
    prior_quote: str
    # When the earlier claim was said, as an ISO date. Set only for a claim from an
    # earlier session, so the judge can tell a change over time from a contradiction.
    prior_said_on: str | None = None


class ContradictionResult(BaseModel):
    contradicts: bool
    confidence: float = Field(ge=0, le=1)
    explanation: str


class AsrUtterance(BaseModel):
    kind: Literal["utterance"] = "utterance"
    utterance_id: str
    speaker_id: str
    speaker_label: str
    start_ms: int
    end_ms: int
    text: str
    is_final: bool = True


class AsrSpeakerMerge(BaseModel):
    kind: Literal["speakers_merged"] = "speakers_merged"
    from_speaker_id: str
    to_speaker_id: str
    to_speaker_label: str | None = None


class AsrSpeakerNames(BaseModel):
    kind: Literal["speaker_names"] = "speaker_names"
    names: dict[str, str]


AsrEvent = AsrUtterance | AsrSpeakerMerge | AsrSpeakerNames


class TriageProvider(ABC):
    @abstractmethod
    async def triage(self, request: TriageRequest) -> TriageDecision:
        """One decision call covering claim, noise, clarity, and fallacy."""


class ClaimRewriter(ABC):
    @abstractmethod
    async def rewrite(self, request: RewriteRequest) -> str:
        """Return a standalone claim. Pronouns are resolved from the window."""

    async def extract(self, request: RewriteRequest) -> list[ClaimItem]:
        """Return up to `request.max_claims` atomic checkable claims from the turn.

        This is what the pipeline calls. The default wraps `rewrite` as one claim
        with no quote, which is the single-claim behavior. Live chat rewriters
        override it with one call that returns a JSON list.
        """

        text = await self.rewrite(request)
        return [ClaimItem(standalone_claim=text)] if text.strip() else []


class FactChecker(ABC):
    @abstractmethod
    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        """Search and a fast verdict. Does not run the reasoning escalation."""


class Escalator(ABC):
    @abstractmethod
    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        """Reasoning-model review. The returned result is what the UI may show."""


class EmbeddingProvider(ABC):
    dim: int
    # Identifies the vector space: provider, model, and dimension. Vectors from two
    # spaces are never compared. Empty means `embedding_space` derives one.
    space: str = ""
    # Neighbors below this cosine are not judged. Each embedder has its own scale.
    min_cosine: float = RETRIEVAL_MIN_COSINE

    @abstractmethod
    async def embed(self, text: str) -> list[float]:
        """Unit vector. Callers rank with a dot product."""


class ContradictionJudge(ABC):
    @abstractmethod
    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        """Decide whether two claims from the same speaker conflict."""
