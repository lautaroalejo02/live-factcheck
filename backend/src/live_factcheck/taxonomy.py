"""Closed labels shared by triage, the wire protocol, and the side panel."""

from typing import Literal, get_args

FallacyLabel = Literal[
    "strawman",
    "ad_hominem",
    "false_dilemma",
    "whataboutism",
    "goalpost_moving",
    "cherry_picking",
    "appeal_to_authority",
    "appeal_to_popularity",
    "slippery_slope",
    "hasty_generalization",
    "equivocation",
]

ClarityLabel = Literal["clear", "ambiguous", "non_reply"]
NoiseReason = Literal["none", "irony", "joke", "hypothetical", "quotation"]
VerdictLabel = Literal["supported", "refuted", "uncertain", "misleading"]

FALLACY_LABELS: tuple[str, ...] = get_args(FallacyLabel)
CLARITY_LABELS: tuple[str, ...] = get_args(ClarityLabel)
NOISE_REASONS: tuple[str, ...] = get_args(NoiseReason)
VERDICT_LABELS: tuple[str, ...] = get_args(VerdictLabel)

# Decision-model question ids. Live adapters must send these keys.
Q_VERIFIABLE = "verifiable_claim"
Q_NUMERICAL = "numerical_or_temporal"
Q_NOISE = "noise"
Q_CLARITY = "clarity"
Q_FALLACY = "fallacy"
Q_CLAIM_SPAN = "claim_span"

# Noul answers at or above this probability count as yes.
NOUL_YES = 0.7

# Rhetoric below this confidence is dropped. Ambiguous clarity is noisier
# than a clear non-reply (SemEval-2026 CLARITY annotator agreement), so it
# uses a higher bar. See SPEC.md.
RHETORIC_MIN_CONFIDENCE = 0.75
AMBIGUOUS_MIN_CONFIDENCE = 0.85
CONTRADICTION_MIN_CONFIDENCE = 0.70
FACTCHECK_MIN_CONFIDENCE = 0.40
MIN_QUOTE_CHARS = 12
RETRIEVAL_TOP_K = 5
RETRIEVAL_MIN_COSINE = 0.20
