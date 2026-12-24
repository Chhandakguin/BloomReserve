"""Exact Net-Profit Split-Lot Optimizer package (BR06, BR09, BR12)."""

from app.optimizer.explain import (
    EffectiveProposalStatus,
    LocalizedExplanations,
    ProposalMetrics,
    build_deterministic_explanations,
    build_solver_limit_explanations,
    build_spoken_explanation_for_proposal,
    build_status_aware_explanations_for_proposal,
    extract_proposal_metrics,
    resolve_effective_proposal_status,
    resolve_proposal_explanations,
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
    "EffectiveProposalStatus",
    "HarvestLotInput",
    "LocalizedExplanations",
    "OptimizationResult",
    "ProposalMetrics",
    "build_deterministic_explanations",
    "build_solver_limit_explanations",
    "build_spoken_explanation_for_proposal",
    "build_status_aware_explanations_for_proposal",
    "buyer_candidate_from_model",
    "extract_proposal_metrics",
    "lot_input_from_model",
    "optimize_split_lot",
    "resolve_effective_proposal_status",
    "resolve_proposal_explanations",
]
