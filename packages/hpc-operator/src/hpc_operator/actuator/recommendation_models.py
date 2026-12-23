"""Compatibility exports for recommendation models.

Semantic action types live in ``hslegend.domain``; frame/OCR evidence lives in
the legacy adapter package.
"""

from hpc_operator.core.adapters.legacy.evidence import FrameEvidence, OcrEvidence, OcrLine
from hpc_operator.core.domain.recommendation import (
    ActionKind,
    ProposedAction,
    SlotRef,
    ValidationResult,
)

__all__ = [
    "ActionKind",
    "FrameEvidence",
    "OcrEvidence",
    "OcrLine",
    "ProposedAction",
    "SlotRef",
    "ValidationResult",
]
