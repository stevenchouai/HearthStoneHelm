"""Compatibility shim for the application recommendation flow."""

from hpc_operator.core.application.recommendation_flow import (
    FlowStepResult,
    FlowStepStatus,
    PendingRecommendationAction,
    RecommendationFlow,
    ResultStatus,
    _UNSET_TURN,
    _accepts_action_kind,
)

__all__ = [
    "FlowStepResult",
    "FlowStepStatus",
    "PendingRecommendationAction",
    "RecommendationFlow",
    "ResultStatus",
    "_UNSET_TURN",
    "_accepts_action_kind",
]
