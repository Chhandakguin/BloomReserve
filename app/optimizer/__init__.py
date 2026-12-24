"""Exact Net-Profit Split-Lot Optimizer package (BR06, BR09, BR12)."""

from app.optimizer.explain import (
    LocalizedExplanations,
    build_deterministic_explanations,
    build_solver_limit_explanations,
    build_spoken_explanation_for_proposal,
)
from app.optimizer.solver import (
    AllocationItem,
    BuyerCandidate,
    BuyerDisposition,
    BuyerEvaluation,
    BuyerRejectionReason,
    HarvestLotInput,
    OptimizationResult,
    buyer_candidate_from_model,
    lot_input_from_model,
    optimize_split_lot,
)

__all__ = [
    "AllocationItem",
    "BuyerCandidate",
    "BuyerDisposition",
    "BuyerEvaluation",
    "BuyerRejectionReason",
    "HarvestLotInput",
    "LocalizedExplanations",
    "OptimizationResult",
    "build_deterministic_explanations",
    "build_solver_limit_explanations",
    "build_spoken_explanation_for_proposal",
    "buyer_candidate_from_model",
    "lot_input_from_model",
    "optimize_split_lot",
]
