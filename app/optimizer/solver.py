"""Deterministic Exact Net-Profit Split-Lot Optimizer (BR06, BR09).

Solves the exact subset & split-lot recovery objective from TECHNICAL_SPEC.md Section 3.C:

    max [ sum_{i in S} q_i * (p_i - c_i) - sum_{i in S} F_i + q_rem * v_fallback ]

Paisa Settlement & Ledger Rounding Rules (INR 0.01, ROUND_HALF_UP):
- Each allocation settles at 2-decimal paisa precision:
      net_inr_i = round_0.01(q_i * (p_i - c_i) - F_i)
- Per-destination fallback opportunity settles at:
      fallback_opp_inr_i = round_0.01(q_i * v_fallback)
- Residual unsold fallback settles at:
      fallback_net_inr = round_0.01(q_rem * v_fallback)
- Ledger totals are strictly additive in paise:
      allocations_net_inr = sum_{i in S} net_inr_i
      total_net_inr = allocations_net_inr + fallback_net_inr
      baseline_fallback_net_inr = max(round_0.01(Q * v_fallback), 0.00)
      net_gain_over_fallback_inr = total_net_inr - baseline_fallback_net_inr
- Strict realizable gain enforcement (BR09):
  - Every selected destination must beat fallback both exactly and by >= 0.01 INR:
        exact_net_inr_i > q_i * v_fallback  AND  net_inr_i > fallback_opp_inr_i
  - Overall plan must beat baseline both exactly and by >= 0.01 INR:
        exact_total_net_inr > max(Q * v_fallback, 0)
        AND total_net_inr > max(baseline_fallback_net_inr, 0.00)
- Revenue honesty before farmer approval (BR05, BR07, BR08):
  - Neither standing demand nor external offers are confirmed prior to farmer approval
    (`confirmed_revenue_inr` is always `0.00` at proposal time).
  - Projected standing demand (`standing_platform`) and unconfirmed external offers
    (`external_farmer_contact`) are tracked and reported separately.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
from enum import StrEnum
import time
from typing import Any
import uuid

from app.db.models import (
    Buyer,
    BuyerType,
    FlowerType,
    HarvestLot,
    RecoveryProposalStatus,
)

_ZERO = Decimal("0")
_ZERO_INR = Decimal("0.00")
_KG_QUANTUM = Decimal("0.001")
_INR_QUANTUM = Decimal("0.01")
_HALF_PAISA = Decimal("0.005")
_RATE_QUANTUM = Decimal("0.000001")
DEFAULT_MAX_ELIGIBLE_BUYERS = 15


class BuyerRejectionReason(StrEnum):
    INACTIVE = "inactive"
    FLOWER_TYPE_MISMATCH = "flower_type_mismatch"
    NO_REMAINING_CAPACITY = "no_remaining_capacity"
    DEMAND_EXPIRED = "demand_expired"
    DEADLINE_PASSED = "deadline_passed"
    STANDING_DEMAND_NOT_AUTHORIZED = "standing_demand_not_authorized"
    EXTERNAL_CONTACTS_EXCLUDED = "external_contacts_excluded"
    BELOW_MIN_ACCEPTABLE_PRICE = "below_min_acceptable_price"
    UNIT_MARGIN_NOT_ABOVE_FALLBACK = "unit_margin_not_above_fallback"
    FIXED_TRIP_COST_EXCEEDS_GAIN = "fixed_trip_cost_exceeds_gain"
    ZERO_REALIZABLE_PAISA_GAIN = "zero_realizable_paisa_gain"


class BuyerDisposition(StrEnum):
    SELECTED = "selected"
    REJECTED_INELIGIBLE = "rejected_ineligible"
    OUTCOMPETED_BY_OPTIMAL_PLAN = "outcompeted_by_optimal_plan"
    NOT_SELECTED_NO_FEASIBLE_PLAN = "not_selected_no_feasible_plan"


def _to_decimal(value: Decimal | int | str, field_name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise ValueError(
            f"{field_name} must be Decimal, int, or numeric string (got {type(value).__name__})"
        )
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid Decimal for {field_name}: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite Decimal for {field_name}: {value!r}")
    return dec


def _quantize_kg(value: Decimal, field_name: str) -> Decimal:
    q = value.quantize(_KG_QUANTUM)
    if q != value:
        raise ValueError(f"{field_name} ({value}) exceeds 3-decimal kg precision")
    return q


def _quantize_inr_input(value: Decimal, field_name: str) -> Decimal:
    q = value.quantize(_INR_QUANTUM)
    if q != value:
        raise ValueError(f"{field_name} ({value}) exceeds 2-decimal INR precision")
    return q


def _round_inr(value: Decimal) -> Decimal:
    return value.quantize(_INR_QUANTUM, rounding=ROUND_HALF_UP)


def _normalize_utc(dt: datetime, field_name: str) -> datetime:
    if not isinstance(dt, datetime):
        raise ValueError(f"{field_name} must be a datetime")
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class HarvestLotInput:
    """Validated harvest lot parameters for split-lot recovery optimization."""

    harvest_lot_id: uuid.UUID
    flower_type: FlowerType
    unallocated_kg: Decimal
    min_acceptable_price_per_kg: Decimal
    fallback_net_per_kg: Decimal
    lot_version: int = 1


@dataclass(frozen=True, slots=True)
class BuyerCandidate:
    """Candidate buyer record evaluated by the split-lot optimizer."""

    buyer_id: uuid.UUID
    name: str
    buyer_type: BuyerType
    flower_type: FlowerType
    price_per_kg: Decimal
    variable_cost_per_kg: Decimal
    fixed_trip_cost: Decimal
    remaining_capacity_kg: Decimal
    expires_at: datetime
    deadline_at: datetime
    auto_match_authorized: bool
    is_active: bool = True
    buyer_version: int = 1


@dataclass(frozen=True, slots=True)
class AllocationItem:
    """Single buyer allocation in the winning split-lot recovery plan."""

    buyer_id: uuid.UUID
    buyer_name: str
    buyer_type: BuyerType
    quantity_kg: Decimal
    price_per_kg: Decimal
    variable_cost_per_kg: Decimal
    fixed_trip_cost: Decimal
    gross_revenue_inr: Decimal
    variable_cost_inr: Decimal
    exact_net_inr: Decimal
    net_inr: Decimal
    exact_fallback_opportunity_inr: Decimal
    fallback_opportunity_inr: Decimal
    exact_gain_over_fallback_inr: Decimal
    gain_over_fallback_inr: Decimal
    buyer_version_snapshot: int
    lot_version_snapshot: int

    def to_spec_dict(self) -> dict[str, Any]:
        """Serialize to the `allocations_json` structure in TECHNICAL_SPEC.md Section 2."""
        return {
            "buyer_id": str(self.buyer_id),
            "buyer_name": self.buyer_name,
            "buyer_type": self.buyer_type.value,
            "revenue_classification": (
                "projected_standing_unapproved"
                if self.buyer_type == BuyerType.STANDING_PLATFORM
                else "unconfirmed_external_offer"
            ),
            "q_i": str(self.quantity_kg),
            "p_i": str(self.price_per_kg),
            "c_i": str(self.variable_cost_per_kg),
            "F_i": str(self.fixed_trip_cost),
            "net_inr": str(self.net_inr),
            "exact_net_inr": str(self.exact_net_inr),
            "gross_revenue_inr": str(self.gross_revenue_inr),
            "variable_cost_inr": str(self.variable_cost_inr),
            "fallback_opportunity_inr": str(self.fallback_opportunity_inr),
            "gain_over_fallback_inr": str(self.gain_over_fallback_inr),
            "exact_gain_over_fallback_inr": str(self.exact_gain_over_fallback_inr),
            "buyer_version_snapshot": self.buyer_version_snapshot,
            "lot_version_snapshot": self.lot_version_snapshot,
        }


@dataclass(frozen=True, slots=True)
class BuyerEvaluation:
    """Traceable per-buyer eligibility and optimization disposition."""

    buyer_id: uuid.UUID
    buyer_name: str
    buyer_type: BuyerType
    disposition: BuyerDisposition
    rejection_reasons: tuple[BuyerRejectionReason, ...]
    unit_margin_per_kg: Decimal
    unit_gain_over_fallback_per_kg: Decimal
    max_possible_quantity_kg: Decimal
    standalone_exact_net_inr: Decimal
    standalone_exact_gain_over_fallback_inr: Decimal
    standalone_settled_net_inr: Decimal
    standalone_settled_gain_over_fallback_inr: Decimal
    allocated_quantity_kg: Decimal

    def to_dict(self) -> dict[str, Any]:
        return {
            "buyer_id": str(self.buyer_id),
            "buyer_name": self.buyer_name,
            "buyer_type": self.buyer_type.value,
            "disposition": self.disposition.value,
            "rejection_reasons": [r.value for r in self.rejection_reasons],
            "unit_margin_per_kg": str(self.unit_margin_per_kg),
            "unit_gain_over_fallback_per_kg": str(self.unit_gain_over_fallback_per_kg),
            "max_possible_quantity_kg": str(self.max_possible_quantity_kg),
            "standalone_exact_net_inr": str(self.standalone_exact_net_inr),
            "standalone_exact_gain_over_fallback_inr": str(
                self.standalone_exact_gain_over_fallback_inr
            ),
            "standalone_settled_net_inr": str(self.standalone_settled_net_inr),
            "standalone_settled_gain_over_fallback_inr": str(
                self.standalone_settled_gain_over_fallback_inr
            ),
            "allocated_quantity_kg": str(self.allocated_quantity_kg),
        }


@dataclass(frozen=True, slots=True)
class OptimizationResult:
    """Complete deterministic output of the Exact Net-Profit Split-Lot Optimizer.

    Revenue Honesty Invariant (BR05, BR07, BR08):
    - Proposals NEVER confirm revenue prior to farmer approval (`confirmed_revenue_inr == 0.00`).
    - `projected_standing_net_inr` tracks standing platform demand pending farmer approval
      and atomic revalidation.
    - `unconfirmed_external_offer_net_inr` tracks external farmer contacts requiring
      WhatsApp outreach and buyer reply (`offer_pending_reply`).
    - Additive paisa ledger invariant:
          projected_standing_net_inr + unconfirmed_external_offer_net_inr == allocations_net_inr
          allocations_net_inr + fallback_net_inr == total_net_inr
    """

    status: RecoveryProposalStatus
    is_feasible: bool
    approval_required: bool
    harvest_lot_id: uuid.UUID
    flower_type: FlowerType
    unallocated_kg: Decimal
    allocated_kg: Decimal
    fallback_remaining_kg: Decimal
    min_acceptable_price_per_kg: Decimal
    fallback_net_per_kg: Decimal

    # Revenue separation (neither standing nor external is confirmed before farmer approval)
    confirmed_revenue_inr: Decimal
    projected_standing_kg: Decimal
    projected_standing_net_inr: Decimal
    unconfirmed_external_offer_kg: Decimal
    unconfirmed_external_offer_net_inr: Decimal

    # Exact Decimal calculations (unrounded analytical reference)
    exact_allocations_net_inr: Decimal
    exact_fallback_net_inr: Decimal
    exact_total_net_inr: Decimal
    exact_baseline_fallback_net_inr: Decimal
    exact_net_gain_over_fallback_inr: Decimal

    # Additive paisa-settled ledger totals (0.01 INR, ROUND_HALF_UP per line item)
    allocations_net_inr: Decimal
    fallback_net_inr: Decimal
    total_net_inr: Decimal
    baseline_fallback_net_inr: Decimal
    net_gain_over_fallback_inr: Decimal

    allocations: tuple[AllocationItem, ...]
    buyer_evaluations: tuple[BuyerEvaluation, ...]
    eligible_buyers_count: int
    evaluated_subsets_count: int
    solve_time_ms: Decimal

    def to_allocations_json(self) -> list[dict[str, Any]]:
        return [item.to_spec_dict() for item in self.allocations]

    def to_trace_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "is_feasible": self.is_feasible,
            "approval_required": self.approval_required,
            "harvest_lot_id": str(self.harvest_lot_id),
            "flower_type": self.flower_type.value,
            "objective_formula": (
                "max [ sum_i round_0.01(q_i * (p_i - c_i) - F_i) + round_0.01(q_rem * v_fallback) ]"
            ),
            "settlement_rule": (
                "Each allocation net_inr and residual fallback_net_inr is settled to 0.01 INR "
                "(ROUND_HALF_UP); total_net_inr = sum(net_inr_i) + fallback_net_inr. "
                "Requires >= 0.01 INR realizable gain over baseline and per destination."
            ),
            "inputs": {
                "Q_kg": str(self.unallocated_kg),
                "p_min_per_kg": str(self.min_acceptable_price_per_kg),
                "v_fallback_per_kg": str(self.fallback_net_per_kg),
            },
            "quantities": {
                "allocated_kg": str(self.allocated_kg),
                "projected_standing_kg": str(self.projected_standing_kg),
                "unconfirmed_external_offer_kg": str(
                    self.unconfirmed_external_offer_kg
                ),
                "fallback_remaining_kg": str(self.fallback_remaining_kg),
            },
            "revenue_classification": {
                "confirmed_revenue_inr": str(self.confirmed_revenue_inr),
                "projected_standing_net_inr": str(self.projected_standing_net_inr),
                "unconfirmed_external_offer_net_inr": str(
                    self.unconfirmed_external_offer_net_inr
                ),
                "note": (
                    "Proposal stage only: neither projected standing demand nor external "
                    "WhatsApp offers are confirmed revenue before farmer approval."
                ),
            },
            "settled_ledger_rupee_math": {
                "baseline_fallback_only_net_inr": str(self.baseline_fallback_net_inr),
                "selected_allocations_net_inr": str(self.allocations_net_inr),
                "residual_fallback_net_inr": str(self.fallback_net_inr),
                "total_net_inr": str(self.total_net_inr),
                "net_gain_over_fallback_inr": str(self.net_gain_over_fallback_inr),
            },
            "exact_unrounded_reference": {
                "baseline_fallback_only_net_inr": str(
                    self.exact_baseline_fallback_net_inr
                ),
                "selected_allocations_net_inr": str(self.exact_allocations_net_inr),
                "residual_fallback_net_inr": str(self.exact_fallback_net_inr),
                "total_net_inr": str(self.exact_total_net_inr),
                "net_gain_over_fallback_inr": str(
                    self.exact_net_gain_over_fallback_inr
                ),
            },
            "solver_stats": {
                "eligible_buyers_count": self.eligible_buyers_count,
                "evaluated_subsets_count": self.evaluated_subsets_count,
                "solve_time_ms": str(self.solve_time_ms),
            },
            "allocations": self.to_allocations_json(),
            "buyer_evaluations": [ev.to_dict() for ev in self.buyer_evaluations],
        }


def lot_input_from_model(
    lot: HarvestLot, *, unallocated_kg: Decimal | None = None
) -> HarvestLotInput:
    """Build `HarvestLotInput` from a `HarvestLot` ORM model."""
    qty = lot.available_kg if unallocated_kg is None else unallocated_kg
    return HarvestLotInput(
        harvest_lot_id=lot.id,
        flower_type=FlowerType(lot.flower_type),
        unallocated_kg=qty,
        min_acceptable_price_per_kg=lot.min_acceptable_price_per_kg,
        fallback_net_per_kg=lot.fallback_net_per_kg,
        lot_version=lot.version,
    )


def buyer_candidate_from_model(buyer: Buyer) -> BuyerCandidate:
    """Build `BuyerCandidate` from a `Buyer` ORM model."""
    return BuyerCandidate(
        buyer_id=buyer.id,
        name=buyer.name,
        buyer_type=BuyerType(buyer.buyer_type),
        flower_type=FlowerType(buyer.flower_type),
        price_per_kg=buyer.price_per_kg,
        variable_cost_per_kg=buyer.variable_cost_per_kg,
        fixed_trip_cost=buyer.fixed_trip_cost,
        remaining_capacity_kg=buyer.remaining_capacity_kg,
        expires_at=buyer.expires_at,
        deadline_at=buyer.deadline_at,
        auto_match_authorized=buyer.auto_match_authorized,
        is_active=buyer.is_active,
        buyer_version=buyer.version,
    )


@dataclass(frozen=True, slots=True)
class _EligibleBuyer:
    candidate: BuyerCandidate
    buyer_id_str: str
    capacity_kg: Decimal
    unit_margin: Decimal  # p_i - c_i
    unit_gain: Decimal  # (p_i - c_i) - v_fallback (> 0)
    fixed_cost: Decimal  # F_i
    max_possible_q: Decimal
    max_possible_exact_gain: Decimal  # max_possible_q * unit_gain - F_i (> 0)
    full_cap_exact_net: Decimal  # capacity_kg * unit_margin - F_i
    full_cap_settled_net: Decimal  # round_0.01(full_cap_exact_net)
    full_cap_exact_fb: Decimal  # capacity_kg * v_fallback
    full_cap_settled_fb: Decimal  # round_0.01(full_cap_exact_fb)
    full_cap_exact_gain: Decimal  # capacity_kg * unit_gain - F_i
    full_cap_settled_gain: Decimal  # full_cap_settled_net - full_cap_settled_fb
    # Exact upper bound on per-kg exact gain over fallback: ceil((cap*unit_gain - F)/cap)
    # Valid for all 0 < q <= cap because F >= 0 implies (q*m - F)/q <= (cap*m - F)/cap.
    max_rate_per_kg: Decimal
    symmetry_key: tuple[str, Decimal, Decimal, Decimal, Decimal]


def optimize_split_lot(
    lot: HarvestLotInput,
    buyers: Sequence[BuyerCandidate],
    *,
    now: datetime | None = None,
    max_eligible_buyers: int = DEFAULT_MAX_ELIGIBLE_BUYERS,
    include_external_contacts: bool = True,
) -> OptimizationResult:
    """Solve exact paisa-settled net-profit split-lot allocation in pure `Decimal`.

    Guarantees exact global optimality across all subsets S <= B under consistent
    paisa settlement rules while enforcing TECHNICAL_SPEC.md Section 3.C rules 1-6.
    """
    t0_ns = time.perf_counter_ns()
    eval_now = (
        datetime.now(timezone.utc) if now is None else _normalize_utc(now, "now")
    )

    if max_eligible_buyers < 1:
        raise ValueError("max_eligible_buyers must be >= 1")
    if lot.lot_version < 1:
        raise ValueError("lot_version must be >= 1")

    q_total = _quantize_kg(
        _to_decimal(lot.unallocated_kg, "unallocated_kg"), "unallocated_kg"
    )
    p_min = _quantize_inr_input(
        _to_decimal(lot.min_acceptable_price_per_kg, "min_acceptable_price_per_kg"),
        "min_acceptable_price_per_kg",
    )
    v_fallback = _quantize_inr_input(
        _to_decimal(lot.fallback_net_per_kg, "fallback_net_per_kg"),
        "fallback_net_per_kg",
    )

    if q_total < _ZERO:
        raise ValueError("unallocated_kg must be >= 0")
    if p_min < _ZERO:
        raise ValueError("min_acceptable_price_per_kg must be >= 0")
    if v_fallback < _ZERO:
        raise ValueError("fallback_net_per_kg must be >= 0")

    lot_flower = FlowerType(lot.flower_type)
    exact_baseline = max(q_total * v_fallback, _ZERO)
    settled_baseline = max(_round_inr(exact_baseline), _ZERO_INR)

    seen_ids: set[uuid.UUID] = set()
    pre_evals: list[
        tuple[
            BuyerCandidate,
            tuple[BuyerRejectionReason, ...],
            Decimal,
            Decimal,
            Decimal,
            Decimal,
            Decimal,
            Decimal,
            Decimal,
        ]
    ] = []
    eligible: list[_EligibleBuyer] = []

    for b in buyers:
        if b.buyer_id in seen_ids:
            raise ValueError(f"Duplicate buyer_id in candidate list: {b.buyer_id}")
        seen_ids.add(b.buyer_id)
        if b.buyer_version < 1:
            raise ValueError(f"buyer_version must be >= 1 for buyer {b.buyer_id}")

        p_i = _quantize_inr_input(
            _to_decimal(b.price_per_kg, "price_per_kg"), "price_per_kg"
        )
        c_i = _quantize_inr_input(
            _to_decimal(b.variable_cost_per_kg, "variable_cost_per_kg"),
            "variable_cost_per_kg",
        )
        f_i = _quantize_inr_input(
            _to_decimal(b.fixed_trip_cost, "fixed_trip_cost"), "fixed_trip_cost"
        )
        cap_i = _quantize_kg(
            _to_decimal(b.remaining_capacity_kg, "remaining_capacity_kg"),
            "remaining_capacity_kg",
        )
        if p_i < _ZERO or c_i < _ZERO or f_i < _ZERO or cap_i < _ZERO:
            raise ValueError(f"Buyer {b.buyer_id} has negative price, cost, or capacity")

        exp_at = _normalize_utc(b.expires_at, "expires_at")
        ddl_at = _normalize_utc(b.deadline_at, "deadline_at")
        b_type = BuyerType(b.buyer_type)
        b_flower = FlowerType(b.flower_type)

        unit_margin = p_i - c_i
        unit_gain = unit_margin - v_fallback
        max_q = min(q_total, cap_i) if cap_i > _ZERO and q_total > _ZERO else _ZERO
        standalone_exact_net = (max_q * unit_margin - f_i) if max_q > _ZERO else -f_i
        standalone_exact_fb = max_q * v_fallback
        standalone_exact_gain = (
            (max_q * unit_gain - f_i) if max_q > _ZERO else -f_i
        )
        standalone_settled_net = _round_inr(standalone_exact_net)
        standalone_settled_fb = _round_inr(standalone_exact_fb)
        standalone_settled_gain = standalone_settled_net - standalone_settled_fb

        reasons: list[BuyerRejectionReason] = []
        if not b.is_active:
            reasons.append(BuyerRejectionReason.INACTIVE)
        if b_flower != lot_flower:
            reasons.append(BuyerRejectionReason.FLOWER_TYPE_MISMATCH)
        if cap_i <= _ZERO:
            reasons.append(BuyerRejectionReason.NO_REMAINING_CAPACITY)
        if exp_at <= eval_now:
            reasons.append(BuyerRejectionReason.DEMAND_EXPIRED)
        if ddl_at <= eval_now:
            reasons.append(BuyerRejectionReason.DEADLINE_PASSED)
        if b_type == BuyerType.STANDING_PLATFORM and not b.auto_match_authorized:
            reasons.append(BuyerRejectionReason.STANDING_DEMAND_NOT_AUTHORIZED)
        if (
            not include_external_contacts
            and b_type == BuyerType.EXTERNAL_FARMER_CONTACT
        ):
            reasons.append(BuyerRejectionReason.EXTERNAL_CONTACTS_EXCLUDED)
        if p_i < p_min:
            reasons.append(BuyerRejectionReason.BELOW_MIN_ACCEPTABLE_PRICE)
        if unit_gain <= _ZERO:
            reasons.append(BuyerRejectionReason.UNIT_MARGIN_NOT_ABOVE_FALLBACK)
        elif max_q > _ZERO and standalone_exact_gain <= _ZERO:
            reasons.append(BuyerRejectionReason.FIXED_TRIP_COST_EXCEEDS_GAIN)
        elif (
            max_q > _ZERO
            and standalone_exact_gain < _INR_QUANTUM
            and standalone_settled_gain <= _ZERO_INR
        ):
            # Note: If exact gain < 0.01 AND even if a smaller q_i could never yield
            # > 0.005 exact gain, we only mark zero_realizable_paisa_gain upfront when
            # standalone_exact_gain <= 0.005? No: round(A) > round(B) only requires
            # A - B > 0 at boundary; we keep candidates with 0 < exact_gain < 0.01 in
            # DFS so rounding-aware oracle matches 100% and record reason post-solve if
            # no feasible plan exists.
            pass

        normalized_candidate = BuyerCandidate(
            buyer_id=b.buyer_id,
            name=b.name,
            buyer_type=b_type,
            flower_type=b_flower,
            price_per_kg=p_i,
            variable_cost_per_kg=c_i,
            fixed_trip_cost=f_i,
            remaining_capacity_kg=cap_i,
            expires_at=exp_at,
            deadline_at=ddl_at,
            auto_match_authorized=b.auto_match_authorized,
            is_active=b.is_active,
            buyer_version=b.buyer_version,
        )
        reason_tuple = tuple(reasons)
        pre_evals.append(
            (
                normalized_candidate,
                reason_tuple,
                unit_margin,
                unit_gain,
                max_q,
                standalone_exact_net,
                standalone_exact_gain,
                standalone_settled_net,
                standalone_settled_gain,
            )
        )

        if not reason_tuple and q_total > _ZERO:
            fc_exact_net = cap_i * unit_margin - f_i
            fc_settled_net = _round_inr(fc_exact_net)
            fc_exact_fb = cap_i * v_fallback
            fc_settled_fb = _round_inr(fc_exact_fb)
            fc_exact_gain = cap_i * unit_gain - f_i
            fc_settled_gain = fc_settled_net - fc_settled_fb

            # Exact upper-bound rate for fractional knapsack relaxation:
            # For any 0 < q <= max_q <= cap_i with F_i >= 0:
            #   (q*unit_gain - F_i)/q <= (max_q*unit_gain - F_i)/max_q
            # Rounded UP via ROUND_CEILING so the bound can never underestimate.
            rate_ub = (standalone_exact_gain / max_q).quantize(
                _RATE_QUANTUM, rounding=ROUND_CEILING
            )

            eligible.append(
                _EligibleBuyer(
                    candidate=normalized_candidate,
                    buyer_id_str=str(b.buyer_id),
                    capacity_kg=cap_i,
                    unit_margin=unit_margin,
                    unit_gain=unit_gain,
                    fixed_cost=f_i,
                    max_possible_q=max_q,
                    max_possible_exact_gain=standalone_exact_gain,
                    full_cap_exact_net=fc_exact_net,
                    full_cap_settled_net=fc_settled_net,
                    full_cap_exact_fb=fc_exact_fb,
                    full_cap_settled_fb=fc_settled_fb,
                    full_cap_exact_gain=fc_exact_gain,
                    full_cap_settled_gain=fc_settled_gain,
                    max_rate_per_kg=rate_ub,
                    symmetry_key=(b_type.value, p_i, c_i, f_i, cap_i),
                )
            )

    if len(eligible) > max_eligible_buyers:
        raise ValueError(
            f"Eligible active buyers ({len(eligible)}) exceed max_eligible_buyers ({max_eligible_buyers})"
        )

    # Sort once by descending (p_i - c_i), descending F_i, descending capacity, ascending buyer_id_str.
    # Identical-economics buyers are guaranteed adjacent in ascending buyer_id_str order,
    # enabling lossless symmetry breaking and canonical lexicographically smallest tie-breaking.
    eligible.sort(
        key=lambda eb: (
            -eb.unit_margin,
            -eb.fixed_cost,
            -eb.capacity_kg,
            eb.symmetry_key,
            eb.buyer_id_str,
        )
    )
    n_elig = len(eligible)

    # Precompute exact suffix sum of max_possible_exact_gain and fixed-cost-aware rate ordering.
    suffix_exact_gain: list[Decimal] = [_ZERO] * (n_elig + 1)
    for idx in range(n_elig - 1, -1, -1):
        suffix_exact_gain[idx] = (
            suffix_exact_gain[idx + 1] + eligible[idx].max_possible_exact_gain
        )

    # Indices sorted by descending max_rate_per_kg for exact fixed-cost-aware fractional knapsack bound.
    rate_sorted_indices: tuple[int, ...] = tuple(
        sorted(range(n_elig), key=lambda i: -eligible[i].max_rate_per_kg)
    )

    # Track best valid paisa-settled plan.
    # Optimization order:
    # 1. Higher settled `total_net_inr` (additive paisa ledger)
    # 2. Higher unrounded `exact_total_net_inr`
    # 3. Higher `allocated_kg`
    # 4. Fewer trips (`-len(selection)`)
    # 5. Lexicographically SMALLEST `buyer_id_str` tuple (canonical first-visited order)
    best_has_solution = False
    best_settled_total = settled_baseline
    best_exact_total = exact_baseline
    best_allocated_kg = _ZERO
    best_neg_trips = 0
    best_buyer_ids: tuple[str, ...] = ()
    best_selection: tuple[tuple[_EligibleBuyer, Decimal, Decimal, Decimal], ...] = ()
    evaluated_subsets = 0

    current_selection: list[tuple[_EligibleBuyer, Decimal, Decimal, Decimal]] = []

    def _fractional_knapsack_exact_gain_ub(start_idx: int, rem_q: Decimal) -> Decimal:
        """Exact lossless LP upper bound on sum_{j in T} (q_j * unit_gain_j - F_j) for T <= [start_idx..n-1]."""
        q_left = rem_q
        ub = _ZERO
        for j in rate_sorted_indices:
            if j < start_idx:
                continue
            eb_j = eligible[j]
            cap_j = eb_j.max_possible_q
            if q_left >= cap_j:
                ub += cap_j * eb_j.max_rate_per_kg
                q_left -= cap_j
                if q_left <= _ZERO:
                    break
            else:
                ub += q_left * eb_j.max_rate_per_kg
                break
        return ub

    def _dfs(
        idx: int,
        remaining_q: Decimal,
        current_settled_alloc_net: Decimal,
        current_exact_alloc_net: Decimal,
        allocated_q: Decimal,
        excluded_since_include: tuple[_EligibleBuyer, ...],
    ) -> None:
        nonlocal best_has_solution, best_settled_total, best_exact_total
        nonlocal best_allocated_kg, best_neg_trips, best_buyer_ids, best_selection
        nonlocal evaluated_subsets

        if idx >= n_elig or remaining_q <= _ZERO:
            return

        # Step A: Cheap O(1) lossless upper bound on settled total_net_inr.
        rem_fb_exact = remaining_q * v_fallback
        cheap_extra_ub = remaining_q * eligible[idx].unit_gain
        if suffix_exact_gain[idx] < cheap_extra_ub:
            cheap_extra_ub = suffix_exact_gain[idx]

        rounding_cushion = Decimal(n_elig - idx + 1) * _HALF_PAISA
        cheap_settled_ub = (
            current_settled_alloc_net + rem_fb_exact + cheap_extra_ub + rounding_cushion
        )
        if cheap_settled_ub <= settled_baseline:
            return
        if best_has_solution and cheap_settled_ub < best_settled_total:
            return

        # Step B: Tight fixed-cost-aware fractional knapsack bound.
        if best_has_solution and (n_elig - idx) >= 2:
            fk_extra_ub = _fractional_knapsack_exact_gain_ub(idx, remaining_q)
            fk_settled_ub = (
                current_settled_alloc_net + rem_fb_exact + fk_extra_ub + rounding_cushion
            )
            if fk_settled_ub < best_settled_total:
                return
            if (
                fk_settled_ub == best_settled_total
                and (current_exact_alloc_net + rem_fb_exact + fk_extra_ub)
                < best_exact_total
            ):
                return

        eb = eligible[idx]

        # Lossless Adjacent-Excluded Dominance & Symmetry Pruning:
        # If any buyer `prev` excluded since the last included buyer has identical capacity,
        # higher-or-equal unit margin, and lower-or-equal fixed cost (with strictly better
        # economics OR identical economics + smaller buyer_id_str), then replacing `eb` with
        # `prev` preserves every allocation quantity in the entire subset while strictly
        # improving the canonical optimization tuple (settled_total, exact_total, ..., -buyer_ids).
        can_include = True
        for prev in excluded_since_include:
            if (
                prev.capacity_kg == eb.capacity_kg
                and prev.unit_margin >= eb.unit_margin
                and prev.fixed_cost <= eb.fixed_cost
                and (
                    prev.unit_margin > eb.unit_margin
                    or prev.fixed_cost < eb.fixed_cost
                    or prev.buyer_id_str < eb.buyer_id_str
                )
            ):
                can_include = False
                break

        # Branch 1: Include eb in subset S
        if can_include:
            if remaining_q >= eb.capacity_kg:
                q_i = eb.capacity_kg
                dest_exact_net = eb.full_cap_exact_net
                dest_settled_net = eb.full_cap_settled_net
                dest_exact_fb = eb.full_cap_exact_fb
                dest_settled_fb = eb.full_cap_settled_fb
            else:
                q_i = remaining_q
                dest_exact_net = q_i * eb.unit_margin - eb.fixed_cost
                dest_settled_net = _round_inr(dest_exact_net)
                dest_exact_fb = q_i * v_fallback
                dest_settled_fb = _round_inr(dest_exact_fb)

            # Step 4 (Exact + Realizable Paisa Gain):
            # Every selected destination must beat fallback both exactly AND by >= 0.01 INR.
            if (
                q_i > _ZERO
                and dest_exact_net > dest_exact_fb
                and dest_settled_net > dest_settled_fb
            ):
                evaluated_subsets += 1
                new_settled_alloc = current_settled_alloc_net + dest_settled_net
                new_exact_alloc = current_exact_alloc_net + dest_exact_net
                new_allocated = allocated_q + q_i
                new_rem = remaining_q - q_i

                rem_exact_fb = new_rem * v_fallback
                rem_settled_fb = _round_inr(rem_exact_fb)
                cand_settled_total = new_settled_alloc + rem_settled_fb
                cand_exact_total = new_exact_alloc + rem_exact_fb

                current_selection.append((eb, q_i, dest_exact_net, dest_settled_net))

                # Step 5: Must strictly beat pure fallback baseline in BOTH settled INR and exact INR.
                if (
                    cand_settled_total > settled_baseline
                    and cand_settled_total > _ZERO_INR
                    and cand_exact_total > exact_baseline
                ):
                    is_better = False
                    if not best_has_solution or cand_settled_total > best_settled_total:
                        is_better = True
                    elif cand_settled_total == best_settled_total:
                        if cand_exact_total > best_exact_total:
                            is_better = True
                        elif cand_exact_total == best_exact_total:
                            cand_neg_trips = -len(current_selection)
                            if new_allocated > best_allocated_kg:
                                is_better = True
                            elif new_allocated == best_allocated_kg:
                                if cand_neg_trips > best_neg_trips:
                                    is_better = True
                                elif cand_neg_trips == best_neg_trips:
                                    cand_ids = tuple(
                                        item[0].buyer_id_str for item in current_selection
                                    )
                                    if cand_ids < best_buyer_ids:
                                        is_better = True

                    if is_better:
                        best_has_solution = True
                        best_settled_total = cand_settled_total
                        best_exact_total = cand_exact_total
                        best_allocated_kg = new_allocated
                        best_neg_trips = -len(current_selection)
                        best_buyer_ids = tuple(
                            item[0].buyer_id_str for item in current_selection
                        )
                        best_selection = tuple(current_selection)

                if new_rem > _ZERO and idx + 1 < n_elig:
                    _dfs(
                        idx + 1,
                        new_rem,
                        new_settled_alloc,
                        new_exact_alloc,
                        new_allocated,
                        (),
                    )

                current_selection.pop()

        # Branch 2: Exclude eb from subset S
        if idx + 1 < n_elig:
            _dfs(
                idx + 1,
                remaining_q,
                current_settled_alloc_net,
                current_exact_alloc_net,
                allocated_q,
                excluded_since_include + (eb,),
            )

    if q_total > _ZERO and n_elig > 0:
        _dfs(0, q_total, _ZERO_INR, _ZERO, _ZERO, ())

    selected_qty_by_id: dict[uuid.UUID, Decimal] = {}
    allocation_items: list[AllocationItem] = []
    exact_alloc_net = _ZERO
    settled_alloc_net = _ZERO_INR
    projected_standing_kg = _ZERO.quantize(_KG_QUANTUM)
    projected_standing_net_inr = _ZERO_INR
    unconfirmed_external_offer_kg = _ZERO.quantize(_KG_QUANTUM)
    unconfirmed_external_offer_net_inr = _ZERO_INR

    if best_has_solution:
        for eb, q_i, exact_net_i, settled_net_i in best_selection:
            cand = eb.candidate
            selected_qty_by_id[cand.buyer_id] = q_i
            gross = q_i * cand.price_per_kg
            var_cost = q_i * cand.variable_cost_per_kg
            exact_fb_i = q_i * v_fallback
            settled_fb_i = _round_inr(exact_fb_i)
            exact_gain_i = exact_net_i - exact_fb_i
            settled_gain_i = settled_net_i - settled_fb_i

            exact_alloc_net += exact_net_i
            settled_alloc_net += settled_net_i

            if cand.buyer_type == BuyerType.STANDING_PLATFORM:
                projected_standing_kg += q_i
                projected_standing_net_inr += settled_net_i
            else:
                unconfirmed_external_offer_kg += q_i
                unconfirmed_external_offer_net_inr += settled_net_i

            allocation_items.append(
                AllocationItem(
                    buyer_id=cand.buyer_id,
                    buyer_name=cand.name,
                    buyer_type=cand.buyer_type,
                    quantity_kg=q_i,
                    price_per_kg=cand.price_per_kg,
                    variable_cost_per_kg=cand.variable_cost_per_kg,
                    fixed_trip_cost=cand.fixed_trip_cost,
                    gross_revenue_inr=gross,
                    variable_cost_inr=var_cost,
                    exact_net_inr=exact_net_i,
                    net_inr=settled_net_i,
                    exact_fallback_opportunity_inr=exact_fb_i,
                    fallback_opportunity_inr=settled_fb_i,
                    exact_gain_over_fallback_inr=exact_gain_i,
                    gain_over_fallback_inr=settled_gain_i,
                    buyer_version_snapshot=cand.buyer_version,
                    lot_version_snapshot=lot.lot_version,
                )
            )

        fallback_rem_kg = q_total - best_allocated_kg
        exact_fb_net = fallback_rem_kg * v_fallback
        settled_fb_net = _round_inr(exact_fb_net)
        exact_total_net = exact_alloc_net + exact_fb_net
        settled_total_net = settled_alloc_net + settled_fb_net
        exact_gain = exact_total_net - exact_baseline
        settled_gain = settled_total_net - settled_baseline
        status = RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    else:
        best_allocated_kg = _ZERO.quantize(_KG_QUANTUM)
        fallback_rem_kg = q_total
        exact_alloc_net = _ZERO
        settled_alloc_net = _ZERO_INR
        exact_fb_net = q_total * v_fallback
        settled_fb_net = _round_inr(exact_fb_net)
        exact_total_net = exact_fb_net
        settled_total_net = settled_fb_net
        exact_gain = _ZERO
        settled_gain = _ZERO_INR
        status = RecoveryProposalStatus.NO_FEASIBLE_RECOVERY

    evaluations: list[BuyerEvaluation] = []
    for (
        cand,
        reasons,
        unit_margin,
        unit_gain,
        max_q,
        standalone_exact_net,
        standalone_exact_gain,
        standalone_settled_net,
        standalone_settled_gain,
    ) in pre_evals:
        alloc_q = selected_qty_by_id.get(cand.buyer_id, _ZERO.quantize(_KG_QUANTUM))
        effective_reasons = reasons
        if (
            not effective_reasons
            and not best_has_solution
            and max_q > _ZERO
            and standalone_exact_gain > _ZERO
            and standalone_settled_gain <= _ZERO_INR
        ):
            effective_reasons = (BuyerRejectionReason.ZERO_REALIZABLE_PAISA_GAIN,)

        if effective_reasons:
            disposition = BuyerDisposition.REJECTED_INELIGIBLE
        elif alloc_q > _ZERO:
            disposition = BuyerDisposition.SELECTED
        elif best_has_solution:
            disposition = BuyerDisposition.OUTCOMPETED_BY_OPTIMAL_PLAN
        else:
            disposition = BuyerDisposition.NOT_SELECTED_NO_FEASIBLE_PLAN

        evaluations.append(
            BuyerEvaluation(
                buyer_id=cand.buyer_id,
                buyer_name=cand.name,
                buyer_type=cand.buyer_type,
                disposition=disposition,
                rejection_reasons=effective_reasons,
                unit_margin_per_kg=unit_margin,
                unit_gain_over_fallback_per_kg=unit_gain,
                max_possible_quantity_kg=max_q,
                standalone_exact_net_inr=standalone_exact_net,
                standalone_exact_gain_over_fallback_inr=standalone_exact_gain,
                standalone_settled_net_inr=standalone_settled_net,
                standalone_settled_gain_over_fallback_inr=standalone_settled_gain,
                allocated_quantity_kg=alloc_q,
            )
        )

    elapsed_ns = time.perf_counter_ns() - t0_ns
    solve_ms = (Decimal(elapsed_ns) / Decimal("1000000")).quantize(
        Decimal("0.001"), rounding=ROUND_HALF_UP
    )

    return OptimizationResult(
        status=status,
        is_feasible=best_has_solution,
        approval_required=best_has_solution,
        harvest_lot_id=lot.harvest_lot_id,
        flower_type=lot_flower,
        unallocated_kg=q_total,
        allocated_kg=best_allocated_kg,
        fallback_remaining_kg=fallback_rem_kg,
        min_acceptable_price_per_kg=p_min,
        fallback_net_per_kg=v_fallback,
        confirmed_revenue_inr=_ZERO_INR,
        projected_standing_kg=projected_standing_kg,
        projected_standing_net_inr=projected_standing_net_inr,
        unconfirmed_external_offer_kg=unconfirmed_external_offer_kg,
        unconfirmed_external_offer_net_inr=unconfirmed_external_offer_net_inr,
        exact_allocations_net_inr=exact_alloc_net,
        exact_fallback_net_inr=exact_fb_net,
        exact_total_net_inr=exact_total_net,
        exact_baseline_fallback_net_inr=exact_baseline,
        exact_net_gain_over_fallback_inr=exact_gain,
        allocations_net_inr=settled_alloc_net,
        fallback_net_inr=settled_fb_net,
        total_net_inr=settled_total_net,
        baseline_fallback_net_inr=settled_baseline,
        net_gain_over_fallback_inr=settled_gain,
        allocations=tuple(allocation_items),
        buyer_evaluations=tuple(evaluations),
        eligible_buyers_count=n_elig,
        evaluated_subsets_count=evaluated_subsets,
        solve_time_ms=solve_ms,
    )
