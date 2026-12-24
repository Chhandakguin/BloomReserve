"""Tests for Phase 1.3 Exact Net-Profit Split-Lot Optimizer (BR06, BR09).

Includes:
- Exact fixed-trip-cost split-lot vs single-buyer trade-offs
- Consistent paisa settlement (0.01 INR, ROUND_HALF_UP) & additive ledger conservation
- Zero realizable gain rejection (sub-paisa phantom profit rejected as `no_feasible_recovery`)
- Separate projected standing revenue vs unconfirmed external offers (neither confirmed before approval)
- Independent rounding-aware exhaustive brute-force oracle verification across 200 randomized instances
- Latency benchmarks for 5, 10, and 15 active eligible buyers + adversarial 15-buyer suite
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import itertools
import random
import statistics
import time
import uuid

import pytest
from sqlalchemy.orm import Session

from app.db.models import (
    Buyer,
    BuyerType,
    FlowerType,
    HarvestLot,
    RecoveryProposal,
    RecoveryProposalStatus,
    StorageCondition,
    TriggerReason,
    Workspace,
    WorkspaceMode,
)
from app.optimizer import (
    BuyerCandidate,
    BuyerDisposition,
    BuyerRejectionReason,
    HarvestLotInput,
    buyer_candidate_from_model,
    lot_input_from_model,
    optimize_split_lot,
)

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
_INR = Decimal("0.01")


def _r_inr(val: Decimal) -> Decimal:
    return val.quantize(_INR, rounding=ROUND_HALF_UP)


def _lot(
    *,
    q: str = "40.000",
    p_min: str = "40.00",
    v_fb: str = "15.00",
    flower: FlowerType = FlowerType.MARIGOLD,
    version: int = 2,
) -> HarvestLotInput:
    return HarvestLotInput(
        harvest_lot_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        flower_type=flower,
        unallocated_kg=Decimal(q),
        min_acceptable_price_per_kg=Decimal(p_min),
        fallback_net_per_kg=Decimal(v_fb),
        lot_version=version,
    )


def _buyer(
    idx: int,
    *,
    p: str = "65.00",
    c: str = "2.00",
    f: str = "100.00",
    cap: str = "40.000",
    buyer_type: BuyerType = BuyerType.STANDING_PLATFORM,
    flower: FlowerType = FlowerType.MARIGOLD,
    auto_match: bool = True,
    is_active: bool = True,
    exp_offset_min: int = 120,
    ddl_offset_min: int = 240,
    version: int = 1,
) -> BuyerCandidate:
    return BuyerCandidate(
        buyer_id=uuid.UUID(int=idx),
        name=f"Buyer-{idx}",
        buyer_type=buyer_type,
        flower_type=flower,
        price_per_kg=Decimal(p),
        variable_cost_per_kg=Decimal(c),
        fixed_trip_cost=Decimal(f),
        remaining_capacity_kg=Decimal(cap),
        expires_at=NOW + timedelta(minutes=exp_offset_min),
        deadline_at=NOW + timedelta(minutes=ddl_offset_min),
        auto_match_authorized=auto_match,
        is_active=is_active,
        buyer_version=version,
    )


def _independent_rounding_aware_oracle(
    lot: HarvestLotInput,
    buyers: list[BuyerCandidate],
    now: datetime,
    *,
    include_external_contacts: bool = True,
) -> tuple[RecoveryProposalStatus, Decimal, Decimal]:
    """Independent brute-force rounding-aware exhaustive oracle.

    Zero branch-and-bound, zero symmetry breaking, zero fractional knapsack:
    enumerates every non-empty subset S of eligible buyers and evaluates exact
    paisa settlement rules from scratch.

    Returns: `(status, optimal_settled_total_net_inr, optimal_exact_total_net_inr)`.
    """
    q_total = lot.unallocated_kg
    p_min = lot.min_acceptable_price_per_kg
    v_fb = lot.fallback_net_per_kg
    exact_baseline = max(q_total * v_fb, Decimal("0"))
    settled_baseline = max(_r_inr(exact_baseline), Decimal("0.00"))

    if q_total <= Decimal("0"):
        return RecoveryProposalStatus.NO_FEASIBLE_RECOVERY, settled_baseline, exact_baseline

    elig: list[BuyerCandidate] = []
    for b in buyers:
        if not b.is_active:
            continue
        if b.flower_type != lot.flower_type:
            continue
        if b.remaining_capacity_kg <= Decimal("0"):
            continue
        if b.expires_at <= now or b.deadline_at <= now:
            continue
        if b.buyer_type == BuyerType.STANDING_PLATFORM and not b.auto_match_authorized:
            continue
        if not include_external_contacts and b.buyer_type == BuyerType.EXTERNAL_FARMER_CONTACT:
            continue
        if b.price_per_kg < p_min:
            continue
        elig.append(b)

    best_settled = settled_baseline
    best_exact = exact_baseline
    found = False

    # Sort eligible deterministically by the same allocation priority used within each subset
    # (descending unit margin, descending F_i, descending capacity, buyer_type, p, c, buyer_id).
    elig_sorted = sorted(
        elig,
        key=lambda b: (
            -(b.price_per_kg - b.variable_cost_per_kg),
            -b.fixed_trip_cost,
            -b.remaining_capacity_kg,
            b.buyer_type.value,
            b.price_per_kg,
            b.variable_cost_per_kg,
            str(b.buyer_id),
        ),
    )

    for r in range(1, len(elig_sorted) + 1):
        for subset in itertools.combinations(elig_sorted, r):
            if any((b.price_per_kg - b.variable_cost_per_kg) <= v_fb for b in subset):
                continue

            rem = q_total
            settled_alloc = Decimal("0.00")
            exact_alloc = Decimal("0")
            valid_subset = True

            for b in subset:
                q_i = min(rem, b.remaining_capacity_kg)
                exact_dest_net = q_i * (b.price_per_kg - b.variable_cost_per_kg) - b.fixed_trip_cost
                settled_dest_net = _r_inr(exact_dest_net)
                exact_dest_fb = q_i * v_fb
                settled_dest_fb = _r_inr(exact_dest_fb)

                if (
                    q_i <= Decimal("0")
                    or exact_dest_net <= exact_dest_fb
                    or settled_dest_net <= settled_dest_fb
                ):
                    valid_subset = False
                    break
                settled_alloc += settled_dest_net
                exact_alloc += exact_dest_net
                rem -= q_i

            if not valid_subset:
                continue

            exact_fb_rem = rem * v_fb
            settled_fb_rem = _r_inr(exact_fb_rem)
            settled_total = settled_alloc + settled_fb_rem
            exact_total = exact_alloc + exact_fb_rem

            if (
                settled_total > settled_baseline
                and settled_total > Decimal("0.00")
                and exact_total > exact_baseline
            ):
                if (
                    not found
                    or exact_total > best_exact
                    or (exact_total == best_exact and settled_total > best_settled)
                ):
                    best_settled = settled_total
                    best_exact = exact_total
                    found = True

    if not found:
        return RecoveryProposalStatus.NO_FEASIBLE_RECOVERY, settled_baseline, exact_baseline
    return RecoveryProposalStatus.AWAITING_FARMER_APPROVAL, best_settled, best_exact


def test_fixed_trip_cost_makes_split_beat_high_unit_price_trap() -> None:
    """Naive highest-price greedy picks Buyer 1, but fixed trip cost makes Buyer 2+3 optimal."""
    lot = _lot(q="40.000", p_min="40.00", v_fb="10.00")
    b1 = _buyer(1, p="80.00", c="0.00", f="1500.00", cap="40.000")
    b2 = _buyer(2, p="64.00", c="2.00", f="80.00", cap="25.000")
    b3 = _buyer(3, p="61.00", c="1.00", f="70.00", cap="20.000")

    res = optimize_split_lot(lot, [b1, b2, b3], now=NOW)
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert res.is_feasible is True
    assert res.approval_required is True
    assert res.confirmed_revenue_inr == Decimal("0.00")
    assert [a.buyer_id for a in res.allocations] == [b2.buyer_id, b3.buyer_id]
    assert [a.quantity_kg for a in res.allocations] == [
        Decimal("25.000"),
        Decimal("15.000"),
    ]
    assert res.total_net_inr == Decimal("2300.00")
    assert res.projected_standing_net_inr == Decimal("2300.00")
    assert res.unconfirmed_external_offer_net_inr == Decimal("0.00")
    assert res.fallback_remaining_kg == Decimal("0.000")
    assert res.baseline_fallback_net_inr == Decimal("400.00")
    assert res.net_gain_over_fallback_inr == Decimal("1900.00")

    eval_by_id = {ev.buyer_id: ev for ev in res.buyer_evaluations}
    assert eval_by_id[b1.buyer_id].disposition == BuyerDisposition.OUTCOMPETED_BY_OPTIMAL_PLAN


def test_single_lower_price_buyer_beats_two_high_fixed_cost_trips() -> None:
    """Saving a second fixed trip cost makes single Buyer 3 beat splitting across Buyer 1 + 2."""
    lot = _lot(q="50.000", p_min="45.00", v_fb="10.00")
    b1 = _buyer(1, p="65.00", c="0.00", f="400.00", cap="30.000")
    b2 = _buyer(2, p="64.00", c="0.00", f="400.00", cap="30.000")
    b3 = _buyer(3, p="60.00", c="0.00", f="150.00", cap="50.000")

    res = optimize_split_lot(lot, [b1, b2, b3], now=NOW)
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert len(res.allocations) == 1
    assert res.allocations[0].buyer_id == b3.buyer_id
    assert res.allocations[0].quantity_kg == Decimal("50.000")
    assert res.total_net_inr == Decimal("2850.00")


def test_residual_fallback_beats_unprofitable_second_leg() -> None:
    """Step 4: Second leg with positive gross net is skipped if it fails to beat fallback for q_2."""
    lot = _lot(q="100.000", p_min="30.00", v_fb="20.00")
    b1 = _buyer(1, p="55.00", c="5.00", f="200.00", cap="60.000")
    b2 = _buyer(2, p="32.00", c="2.00", f="450.00", cap="50.000")

    res = optimize_split_lot(lot, [b1, b2], now=NOW)
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert [a.buyer_id for a in res.allocations] == [b1.buyer_id]
    assert res.allocated_kg == Decimal("60.000")
    assert res.fallback_remaining_kg == Decimal("40.000")
    assert res.allocations_net_inr == Decimal("2800.00")
    assert res.fallback_net_inr == Decimal("800.00")
    assert res.total_net_inr == Decimal("3600.00")


def test_sub_paisa_phantom_gain_rejected_and_ledger_is_strictly_additive() -> None:
    """Regression: 0.004 INR exact gain rounds to 0.00 INR and MUST be rejected (BR09).
    Also verifies sum(a.net_inr) + fallback_net_inr == total_net_inr to the exact paisa.
    """
    # Case 1: Sub-paisa phantom profit -> exact gain = 0.00400, settled gain = 0.00 -> REJECTED!
    lot_sp = _lot(q="0.400", p_min="10.00", v_fb="10.00")
    b_sp = _buyer(1, p="10.01", c="0.00", f="0.00", cap="0.400")
    res_sp = optimize_split_lot(lot_sp, [b_sp], now=NOW)
    assert res_sp.status == RecoveryProposalStatus.NO_FEASIBLE_RECOVERY
    assert res_sp.is_feasible is False
    assert res_sp.approval_required is False
    assert res_sp.net_gain_over_fallback_inr == Decimal("0.00")
    assert res_sp.total_net_inr == Decimal("4.00")
    assert res_sp.baseline_fallback_net_inr == Decimal("4.00")
    assert BuyerRejectionReason.ZERO_REALIZABLE_PAISA_GAIN in (
        res_sp.buyer_evaluations[0].rejection_reasons
    )

    # Case 2: Two fractional allocations whose unrounded nets each end in .004 ->
    # settled ledger sums their settled nets (4.00 + 4.00 = 8.00), matching Order rows exactly!
    lot_sr = _lot(q="0.800", p_min="10.00", v_fb="0.00")
    b1 = _buyer(1, p="10.01", c="0.00", f="0.00", cap="0.400")
    b2 = _buyer(2, p="10.01", c="0.00", f="0.00", cap="0.400")
    res_sr = optimize_split_lot(lot_sr, [b1, b2], now=NOW)
    assert res_sr.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert [a.net_inr for a in res_sr.allocations] == [Decimal("4.00"), Decimal("4.00")]
    assert sum(a.net_inr for a in res_sr.allocations) + res_sr.fallback_net_inr == res_sr.total_net_inr
    assert res_sr.total_net_inr == Decimal("8.00")
    assert res_sr.exact_total_net_inr == Decimal("8.00800")


def test_exact_net_ranking_beats_per_destination_rounding_distortion() -> None:
    """Regression: 0.002 kg with zero costs/fallback must pick 1x 0.002 kg @ Rs 7 (Rs 0.014 exact)
    over 2x 0.001 kg @ Rs 5 (Rs 0.010 exact, even though per-destination rounding sums to Rs 0.02).
    """
    lot = _lot(q="0.002", p_min="0.00", v_fb="0.00")
    b_low_1 = _buyer(1, p="5.00", c="0.00", f="0.00", cap="0.001")
    b_low_2 = _buyer(2, p="5.00", c="0.00", f="0.00", cap="0.001")
    b_high = _buyer(3, p="7.00", c="0.00", f="0.00", cap="0.002")

    res = optimize_split_lot(lot, [b_low_1, b_low_2, b_high], now=NOW)
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert [a.buyer_id for a in res.allocations] == [b_high.buyer_id]
    assert res.exact_total_net_inr == Decimal("0.01400")
    assert res.total_net_inr == Decimal("0.01")
    assert (
        sum((a.net_inr for a in res.allocations), Decimal("0.00"))
        + res.fallback_net_inr
        == res.total_net_inr
    )


def test_revenue_separation_and_no_pre_approval_confirmation() -> None:
    """Separates projected standing demand from unconfirmed external offers; confirms neither."""
    lot = _lot(q="50.000", p_min="40.00", v_fb="10.00")
    standing_buyer = _buyer(
        1,
        p="60.00",
        c="2.00",
        f="80.00",
        cap="25.000",
        buyer_type=BuyerType.STANDING_PLATFORM,
        auto_match=True,
    )
    external_buyer = _buyer(
        2,
        p="55.00",
        c="1.00",
        f="50.00",
        cap="25.000",
        buyer_type=BuyerType.EXTERNAL_FARMER_CONTACT,
        auto_match=False,
    )

    res = optimize_split_lot(lot, [standing_buyer, external_buyer], now=NOW)
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert res.approval_required is True
    # Neither standing nor external is confirmed before farmer approval!
    assert res.confirmed_revenue_inr == Decimal("0.00")
    # Standing: 25 * (60 - 2) - 80 = 1370.00
    assert res.projected_standing_kg == Decimal("25.000")
    assert res.projected_standing_net_inr == Decimal("1370.00")
    # External: 25 * (55 - 1) - 50 = 1300.00
    assert res.unconfirmed_external_offer_kg == Decimal("25.000")
    assert res.unconfirmed_external_offer_net_inr == Decimal("1300.00")
    assert (
        res.projected_standing_net_inr + res.unconfirmed_external_offer_net_inr
        == res.allocations_net_inr
    )
    assert res.allocations_net_inr + res.fallback_net_inr == res.total_net_inr

    trace = res.to_trace_dict()
    assert trace["revenue_classification"]["confirmed_revenue_inr"] == "0.00"
    assert trace["revenue_classification"]["projected_standing_net_inr"] == "1370.00"
    assert trace["revenue_classification"]["unconfirmed_external_offer_net_inr"] == "1300.00"

    alloc_json = res.to_allocations_json()
    assert alloc_json[0]["revenue_classification"] == "projected_standing_unapproved"
    assert alloc_json[1]["revenue_classification"] == "unconfirmed_external_offer"

    # Standing-only mode excludes external contacts explicitly
    standing_only = optimize_split_lot(
        lot, [standing_buyer, external_buyer], now=NOW, include_external_contacts=False
    )
    assert standing_only.projected_standing_kg == Decimal("25.000")
    assert standing_only.unconfirmed_external_offer_kg == Decimal("0.000")
    assert standing_only.fallback_remaining_kg == Decimal("25.000")
    eval_by_id = {ev.buyer_id: ev for ev in standing_only.buyer_evaluations}
    assert BuyerRejectionReason.EXTERNAL_CONTACTS_EXCLUDED in (
        eval_by_id[external_buyer.buyer_id].rejection_reasons
    )


def test_all_buyer_rejection_reasons_and_no_feasible_recovery() -> None:
    """Every rejection reason is recorded accurately and unprofitable scenarios return no_feasible_recovery."""
    lot = _lot(q="30.000", p_min="50.00", v_fb="25.00", flower=FlowerType.MARIGOLD)

    buyers = [
        _buyer(1, is_active=False),
        _buyer(2, flower=FlowerType.ROSE),
        _buyer(3, cap="0.000"),
        _buyer(4, exp_offset_min=0),
        _buyer(5, ddl_offset_min=-5),
        _buyer(6, buyer_type=BuyerType.STANDING_PLATFORM, auto_match=False),
        _buyer(7, p="49.99", c="0.00", f="0.00", cap="30.000"),
        _buyer(8, p="55.00", c="30.00", f="0.00", cap="30.000"),
        _buyer(9, p="55.00", c="20.00", f="300.00", cap="30.000"),
    ]

    res = optimize_split_lot(lot, buyers, now=NOW)
    assert res.status == RecoveryProposalStatus.NO_FEASIBLE_RECOVERY
    assert res.is_feasible is False
    assert res.approval_required is False
    assert res.confirmed_revenue_inr == Decimal("0.00")
    assert res.allocations == ()
    assert res.allocated_kg == Decimal("0.000")
    assert res.fallback_remaining_kg == Decimal("30.000")
    assert res.total_net_inr == Decimal("750.00")
    assert res.net_gain_over_fallback_inr == Decimal("0.00")

    reasons_by_idx = {
        ev.buyer_id.int: ev.rejection_reasons for ev in res.buyer_evaluations
    }
    assert BuyerRejectionReason.INACTIVE in reasons_by_idx[1]
    assert BuyerRejectionReason.FLOWER_TYPE_MISMATCH in reasons_by_idx[2]
    assert BuyerRejectionReason.NO_REMAINING_CAPACITY in reasons_by_idx[3]
    assert BuyerRejectionReason.DEMAND_EXPIRED in reasons_by_idx[4]
    assert BuyerRejectionReason.DEADLINE_PASSED in reasons_by_idx[5]
    assert BuyerRejectionReason.STANDING_DEMAND_NOT_AUTHORIZED in reasons_by_idx[6]
    assert BuyerRejectionReason.BELOW_MIN_ACCEPTABLE_PRICE in reasons_by_idx[7]
    assert BuyerRejectionReason.UNIT_MARGIN_NOT_ABOVE_FALLBACK in reasons_by_idx[8]
    assert BuyerRejectionReason.FIXED_TRIP_COST_EXCEEDS_GAIN in reasons_by_idx[9]


def test_decimal_precision_validation_and_orm_roundtrip(db_session: Session) -> None:
    """Rejects float/excess-scale inputs and persists cleanly into RecoveryProposal ORM rows."""
    bad_float_lot = HarvestLotInput(
        harvest_lot_id=uuid.uuid4(),
        flower_type=FlowerType.MARIGOLD,
        unallocated_kg=10.5,  # type: ignore[arg-type]
        min_acceptable_price_per_kg=Decimal("40.00"),
        fallback_net_per_kg=Decimal("10.00"),
    )
    with pytest.raises(ValueError, match="Decimal"):
        optimize_split_lot(bad_float_lot, [], now=NOW)

    excess_kg_lot = _lot(q="10.0005")
    with pytest.raises(ValueError, match="3-decimal"):
        optimize_split_lot(excess_kg_lot, [], now=NOW)

    ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
    db_session.add(ws)
    db_session.flush()

    orm_lot = HarvestLot(
        workspace_id=ws.id,
        client_request_id=uuid.uuid4(),
        flower_type=FlowerType.JASMINE.value,
        total_kg=Decimal("12.345"),
        available_kg=Decimal("12.345"),
        storage_condition=StorageCondition.SHADED.value,
        min_acceptable_price_per_kg=Decimal("40.00"),
        fallback_net_per_kg=Decimal("10.25"),
        version=3,
    )
    orm_buyer = Buyer(
        workspace_id=ws.id,
        name="Kolkata Jasmine Florist",
        buyer_type=BuyerType.STANDING_PLATFORM.value,
        is_synthetic_demo=True,
        flower_type=FlowerType.JASMINE.value,
        price_per_kg=Decimal("55.75"),
        variable_cost_per_kg=Decimal("1.50"),
        fixed_trip_cost=Decimal("25.00"),
        max_capacity_kg=Decimal("10.000"),
        remaining_capacity_kg=Decimal("10.000"),
        deadline_at=NOW + timedelta(hours=5),
        expires_at=NOW + timedelta(hours=3),
        auto_match_authorized=True,
        is_active=True,
        version=5,
    )
    db_session.add_all([orm_lot, orm_buyer])
    db_session.commit()

    res = optimize_split_lot(
        lot_input_from_model(orm_lot),
        [buyer_candidate_from_model(orm_buyer)],
        now=NOW,
    )
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    # Settled allocation: 517.50, settled fallback: round(2.345 * 10.25 = 24.03625) = 24.04
    # Additive settled total: 517.50 + 24.04 = 541.54
    assert res.allocations_net_inr == Decimal("517.50")
    assert res.fallback_net_inr == Decimal("24.04")
    assert res.total_net_inr == Decimal("541.54")
    assert res.exact_total_net_inr == Decimal("541.53625")

    proposal = RecoveryProposal(
        workspace_id=ws.id,
        harvest_lot_id=orm_lot.id,
        trigger_reason=TriggerReason.SURPLUS_RISK.value,
        unallocated_kg=res.unallocated_kg,
        status=res.status.value,
        allocations_json=res.to_allocations_json(),
        total_net_inr=res.total_net_inr,
        fallback_remaining_kg=res.fallback_remaining_kg,
        fallback_net_inr=res.fallback_net_inr,
        expires_at=NOW + timedelta(minutes=30),
    )
    db_session.add(proposal)
    db_session.commit()

    trace = res.to_trace_dict()
    assert trace["settled_ledger_rupee_math"]["total_net_inr"] == "541.54"
    assert trace["exact_unrounded_reference"]["total_net_inr"] == "541.53625"


def test_optimality_against_independent_rounding_aware_oracle_and_permutation_invariance() -> None:
    """Verify exact optimality against rounding-aware brute-force oracle across 200 cases.

    Includes standard random instances, fractional-kg rounding boundary cases,
    and identical twin-buyer symmetry cases.
    """
    rng = random.Random(20261224)

    for case_idx in range(200):
        n_buyers = rng.randint(1, 7)
        if case_idx < 40:
            # Concentrated sub-kg & sub-paisa rounding boundary stress cases
            q_kg = Decimal(rng.randint(1, 2500)) / Decimal("1000")
            p_min = Decimal(rng.randint(0, 1500)) / Decimal("100")
            v_fb = Decimal(rng.randint(0, 1200)) / Decimal("100")
        else:
            q_kg = Decimal(rng.randint(1000, 120000)) / Decimal("1000")
            p_min = Decimal(rng.randint(0, 7000)) / Decimal("100")
            v_fb = Decimal(rng.randint(0, 4500)) / Decimal("100")

        lot = HarvestLotInput(
            harvest_lot_id=uuid.UUID(int=1000 + case_idx),
            flower_type=FlowerType.MARIGOLD,
            unallocated_kg=q_kg,
            min_acceptable_price_per_kg=p_min,
            fallback_net_per_kg=v_fb,
        )

        buyers: list[BuyerCandidate] = []
        # Every 5th case deliberately clones buyers to stress symmetry breaking
        clone_mode = (case_idx % 5 == 0)
        for b_idx in range(1, n_buyers + 1):
            if clone_mode and b_idx > 1 and rng.random() < 0.65:
                src = buyers[0]
                buyers.append(
                    BuyerCandidate(
                        buyer_id=uuid.UUID(int=b_idx),
                        name=f"CloneBuyer-{b_idx}",
                        buyer_type=src.buyer_type,
                        flower_type=src.flower_type,
                        price_per_kg=src.price_per_kg,
                        variable_cost_per_kg=src.variable_cost_per_kg,
                        fixed_trip_cost=src.fixed_trip_cost,
                        remaining_capacity_kg=src.remaining_capacity_kg,
                        expires_at=src.expires_at,
                        deadline_at=src.deadline_at,
                        auto_match_authorized=src.auto_match_authorized,
                        is_active=src.is_active,
                    )
                )
                continue

            if case_idx < 40:
                p_val = Decimal(rng.randint(1000, 1205)) / Decimal("100")
                c_val = Decimal(rng.choice([0, 1, 2, 5, 10])) / Decimal("100")
                f_val = Decimal(rng.choice([0, 0, 1, 5, 25])) / Decimal("100")
                cap_val = Decimal(rng.randint(1, 1500)) / Decimal("1000")
            else:
                p_val = Decimal(rng.choice([3000, 4500, 5000, 6000, 6000, 7550, 9025])) / Decimal("100")
                c_val = Decimal(rng.choice([0, 200, 500, 1000])) / Decimal("100")
                f_val = Decimal(rng.choice([0, 5000, 15000, 40000, 120000])) / Decimal("100")
                cap_val = Decimal(rng.randint(0, 60000)) / Decimal("1000")

            b_type = rng.choice(
                [BuyerType.STANDING_PLATFORM, BuyerType.EXTERNAL_FARMER_CONTACT]
            )
            auto_match = (
                False
                if b_type == BuyerType.EXTERNAL_FARMER_CONTACT
                else rng.choice([True, True, True, False])
            )
            buyers.append(
                BuyerCandidate(
                    buyer_id=uuid.UUID(int=b_idx),
                    name=f"RandBuyer-{b_idx}",
                    buyer_type=b_type,
                    flower_type=rng.choice(
                        [FlowerType.MARIGOLD, FlowerType.MARIGOLD, FlowerType.ROSE]
                    ),
                    price_per_kg=p_val,
                    variable_cost_per_kg=c_val,
                    fixed_trip_cost=f_val,
                    remaining_capacity_kg=cap_val,
                    expires_at=NOW + timedelta(minutes=rng.choice([-10, 0, 60, 180])),
                    deadline_at=NOW + timedelta(minutes=rng.choice([-5, 60, 240])),
                    auto_match_authorized=auto_match,
                    is_active=rng.choice([True, True, True, False]),
                )
            )

        oracle_status, oracle_settled, oracle_exact = _independent_rounding_aware_oracle(
            lot, buyers, NOW
        )
        result = optimize_split_lot(lot, buyers, now=NOW)

        assert result.status == oracle_status, f"Status mismatch on case {case_idx}"
        assert result.total_net_inr == oracle_settled, (
            f"Settled net mismatch on case {case_idx}: got {result.total_net_inr}, "
            f"oracle {oracle_settled}"
        )
        assert result.exact_total_net_inr == oracle_exact, (
            f"Exact tie-break mismatch on case {case_idx}: got {result.exact_total_net_inr}, "
            f"oracle {oracle_exact}"
        )

        # Verify ledger & revenue invariants on every single case
        assert result.confirmed_revenue_inr == Decimal("0.00")
        assert result.allocated_kg + result.fallback_remaining_kg == lot.unallocated_kg
        assert (
            result.projected_standing_net_inr + result.unconfirmed_external_offer_net_inr
            == result.allocations_net_inr
        )
        assert (
            sum((a.net_inr for a in result.allocations), Decimal("0.00"))
            + result.fallback_net_inr
            == result.total_net_inr
        )
        if result.is_feasible:
            assert result.net_gain_over_fallback_inr >= Decimal("0.01")
        else:
            assert result.net_gain_over_fallback_inr == Decimal("0.00")

        shuffled = list(buyers)
        rng.shuffle(shuffled)
        shuffled_res = optimize_split_lot(lot, shuffled, now=NOW)
        assert shuffled_res.total_net_inr == result.total_net_inr
        assert shuffled_res.to_allocations_json() == result.to_allocations_json()


def test_zero_unallocated_kg_and_max_eligible_buyers_guard() -> None:
    zero_lot = _lot(q="0.000", p_min="30.00", v_fb="10.00")
    res = optimize_split_lot(zero_lot, [_buyer(1)], now=NOW)
    assert res.status == RecoveryProposalStatus.NO_FEASIBLE_RECOVERY
    assert res.allocated_kg == Decimal("0.000")
    assert res.fallback_remaining_kg == Decimal("0.000")
    assert res.total_net_inr == Decimal("0.00")

    lot = _lot(q="100.000", p_min="30.00", v_fb="10.00")
    sixteen_buyers = [
        _buyer(i + 1, p="60.00", c="2.00", f="50.00", cap="20.000")
        for i in range(16)
    ]
    with pytest.raises(ValueError, match="max_eligible_buyers"):
        optimize_split_lot(lot, sixteen_buyers, now=NOW)


@pytest.mark.parametrize("n_buyers", [5, 10, 15])
def test_benchmark_5_10_15_buyers_latency(n_buyers: int) -> None:
    """Benchmark 5, 10, and 15 active eligible buyers with competing fixed trip costs."""
    rng = random.Random(9000 + n_buyers)
    lot = _lot(q="100.000", p_min="35.00", v_fb="15.00")

    buyers = [
        _buyer(
            i + 1,
            p=f"{68 - i}.{rng.choice(['00', '25', '50', '75'])}",
            c="2.00",
            f=f"{max(30, 340 - i * 18)}.00",
            cap=f"{rng.randint(15, 28)}.000",
        )
        for i in range(n_buyers)
    ]

    warm = optimize_split_lot(lot, buyers, now=NOW)
    assert warm.eligible_buyers_count == n_buyers
    assert warm.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL

    timings_ms: list[float] = []
    for _ in range(50):
        t0 = time.perf_counter_ns()
        optimize_split_lot(lot, buyers, now=NOW)
        timings_ms.append((time.perf_counter_ns() - t0) / 1_000_000.0)

    median_ms = statistics.median(timings_ms)
    mean_ms = statistics.mean(timings_ms)
    p95_ms = sorted(timings_ms)[int(0.95 * len(timings_ms)) - 1]
    print(
        f"\n[BENCHMARK n={n_buyers}] eligible={warm.eligible_buyers_count} "
        f"subsets={warm.evaluated_subsets_count} "
        f"median={median_ms:.3f}ms mean={mean_ms:.3f}ms p95={p95_ms:.3f}ms max={max(timings_ms):.3f}ms"
    )
    assert median_ms >= 0.0


def test_benchmark_adversarial_15_buyers() -> None:
    """Benchmark adversarial 15-buyer scenarios (symmetry ties, Q>sum(cap), tight F, near-tied distinct)."""
    scenarios: list[tuple[str, HarvestLotInput, list[BuyerCandidate]]] = [
        (
            "Adv1_C15_8_identical",
            _lot(q="100.000", p_min="30.00", v_fb="10.00"),
            [_buyer(i + 1, p="62.00", c="2.00", f="100.00", cap="13.000") for i in range(15)],
        ),
        (
            "Adv2_Q_gt_sum_cap",
            _lot(q="500.000", p_min="30.00", v_fb="10.00"),
            [_buyer(i + 1, p="62.00", c="2.00", f="100.00", cap="10.000") for i in range(15)],
        ),
        (
            "Adv3_tight_F",
            _lot(q="100.000", p_min="30.00", v_fb="10.00"),
            [
                _buyer(i + 1, p=f"{60 - i * 0.25:.2f}", c="2.00", f="580.00", cap="13.000")
                for i in range(15)
            ],
        ),
        (
            "Adv4_2way_split",
            _lot(q="60.000", p_min="30.00", v_fb="10.00"),
            [
                _buyer(
                    i + 1,
                    p=f"{60 - i * 0.10:.2f}",
                    c="2.00",
                    f=f"{1500 - i * 45:.2f}",
                    cap="32.000",
                )
                for i in range(15)
            ],
        ),
        (
            "Adv5_near_tied_distinct",
            _lot(q="100.000", p_min="30.00", v_fb="10.00"),
            [
                _buyer(
                    i + 1,
                    p=f"{62 - i * 0.01:.2f}",
                    c="2.00",
                    f="100.00",
                    cap="13.000",
                )
                for i in range(15)
            ],
        ),
        (
            "Adv6_heterogeneous_non_dominated",
            _lot(q="100.000", p_min="30.00", v_fb="10.00"),
            [
                _buyer(
                    i + 1,
                    p=f"{62 - i * 0.02:.2f}",
                    c="2.00",
                    f=f"{180 - i * 8:.2f}",
                    cap=f"{11.0 + i * 0.5:.3f}",
                )
                for i in range(15)
            ],
        ),
    ]

    for name, lot, buyers in scenarios:
        warm = optimize_split_lot(lot, buyers, now=NOW)
        assert warm.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
        timings_ms: list[float] = []
        for _ in range(25):
            t0 = time.perf_counter_ns()
            optimize_split_lot(lot, buyers, now=NOW)
            timings_ms.append((time.perf_counter_ns() - t0) / 1_000_000.0)
        med = statistics.median(timings_ms)
        p95 = sorted(timings_ms)[int(0.95 * len(timings_ms)) - 1]
        print(
            f"\n[ADVERSARIAL {name}] eligible={warm.eligible_buyers_count} "
            f"subsets={warm.evaluated_subsets_count} net={warm.total_net_inr} "
            f"median={med:.3f}ms p95={p95:.3f}ms max={max(timings_ms):.3f}ms"
        )
        assert med >= 0.0
