"""Tests for Phase 1.3 Exact Net-Profit Split-Lot Optimizer (BR06, BR09).

Includes:
- Exact fixed-trip-cost split-lot vs single-buyer trade-offs
- Farmer minimum price floor, fallback revenue, expiry, deadline, capacity, and auth checks
- Honest `no_feasible_recovery` and per-buyer traceable rejection reasons
- Decimal precision, input-order determinism, and ORM model round-trip into `RecoveryProposal`
- Independent exhaustive brute-force oracle verification across 150 randomized instances
- Latency benchmarks for 5, 10, and 15 active eligible buyers
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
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


def _independent_exhaustive_oracle(
    lot: HarvestLotInput,
    buyers: list[BuyerCandidate],
    now: datetime,
) -> tuple[RecoveryProposalStatus, Decimal]:
    """Completely independent brute-force exhaustive oracle over all subsets & permutations.

    Uses zero pre-pruning and zero branch-and-bound: directly enumerates every
    non-empty subset S of eligible buyers and evaluates TECHNICAL_SPEC.md rules 1-6.
    """
    q_total = lot.unallocated_kg
    p_min = lot.min_acceptable_price_per_kg
    v_fb = lot.fallback_net_per_kg
    baseline = max(q_total * v_fb, Decimal("0"))

    if q_total <= Decimal("0"):
        return RecoveryProposalStatus.NO_FEASIBLE_RECOVERY, baseline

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
        if b.price_per_kg < p_min:
            continue
        elig.append(b)

    best_total_net = baseline
    found = False

    for r in range(1, len(elig) + 1):
        for subset in itertools.combinations(elig, r):
            # Also check all tie-orderings among equal-(p_i - c_i) buyers
            # by sorting primarily by descending (p_i - c_i), trying every permutation
            # that respects descending (p_i - c_i).
            margins = [b.price_per_kg - b.variable_cost_per_kg for b in subset]
            if any(m <= v_fb for m in margins):
                continue

            for perm in itertools.permutations(subset):
                perm_margins = [b.price_per_kg - b.variable_cost_per_kg for b in perm]
                if any(
                    perm_margins[i] < perm_margins[i + 1]
                    for i in range(len(perm_margins) - 1)
                ):
                    continue

                rem = q_total
                alloc_net = Decimal("0")
                valid_subset = True
                for b in perm:
                    q_i = min(rem, b.remaining_capacity_kg)
                    dest_net = q_i * (b.price_per_kg - b.variable_cost_per_kg) - b.fixed_trip_cost
                    if q_i <= Decimal("0") or dest_net <= q_i * v_fb:
                        valid_subset = False
                        break
                    alloc_net += dest_net
                    rem -= q_i

                if not valid_subset:
                    continue

                total_net = alloc_net + rem * v_fb
                if total_net > best_total_net:
                    best_total_net = total_net
                    found = True

    if not found:
        return RecoveryProposalStatus.NO_FEASIBLE_RECOVERY, baseline
    return RecoveryProposalStatus.AWAITING_FARMER_APPROVAL, best_total_net


def test_fixed_trip_cost_makes_split_beat_high_unit_price_trap() -> None:
    """Naive highest-price greedy picks Buyer 1, but fixed trip cost makes Buyer 2+3 optimal."""
    lot = _lot(q="40.000", p_min="40.00", v_fb="10.00")
    # Buyer 1: highest margin (80 - 0 = 80), cap 40, huge trip cost F=1500 -> net = 3200 - 1500 = 1700
    b1 = _buyer(1, p="80.00", c="0.00", f="1500.00", cap="40.000")
    # Buyer 2: margin 62, cap 25, low trip cost F=80 -> 25*62 - 80 = 1470
    b2 = _buyer(2, p="64.00", c="2.00", f="80.00", cap="25.000")
    # Buyer 3: margin 60, cap 20, low trip cost F=70 -> 15*60 - 70 = 830
    # Combined B2 + B3 net = 1470 + 830 = 2300 > 1700!
    b3 = _buyer(3, p="61.00", c="1.00", f="70.00", cap="20.000")

    res = optimize_split_lot(lot, [b1, b2, b3], now=NOW)
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert res.is_feasible is True
    assert [a.buyer_id for a in res.allocations] == [b2.buyer_id, b3.buyer_id]
    assert [a.quantity_kg for a in res.allocations] == [
        Decimal("25.000"),
        Decimal("15.000"),
    ]
    assert res.exact_total_net_inr == Decimal("2300.00")
    assert res.total_net_inr == Decimal("2300.00")
    assert res.fallback_remaining_kg == Decimal("0.000")
    assert res.exact_baseline_fallback_net_inr == Decimal("400.00")
    assert res.exact_net_gain_over_fallback_inr == Decimal("1900.00")

    eval_by_id = {ev.buyer_id: ev for ev in res.buyer_evaluations}
    assert eval_by_id[b1.buyer_id].disposition == BuyerDisposition.OUTCOMPETED_BY_OPTIMAL_PLAN


def test_single_lower_price_buyer_beats_two_high_fixed_cost_trips() -> None:
    """Saving a second fixed trip cost makes single Buyer 3 beat splitting across Buyer 1 + 2."""
    lot = _lot(q="50.000", p_min="45.00", v_fb="10.00")
    # B1 (cap 30, margin 65, F=400 -> 1550) + B2 (cap 30, margin 64, F=400 -> 20*64 - 400 = 880) => 2430
    b1 = _buyer(1, p="65.00", c="0.00", f="400.00", cap="30.000")
    b2 = _buyer(2, p="64.00", c="0.00", f="400.00", cap="30.000")
    # B3 alone: cap 50, margin 60, F=150 -> 50*60 - 150 = 2850 > 2430!
    b3 = _buyer(3, p="60.00", c="0.00", f="150.00", cap="50.000")

    res = optimize_split_lot(lot, [b1, b2, b3], now=NOW)
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert len(res.allocations) == 1
    assert res.allocations[0].buyer_id == b3.buyer_id
    assert res.allocations[0].quantity_kg == Decimal("50.000")
    assert res.exact_total_net_inr == Decimal("2850.00")


def test_residual_fallback_beats_unprofitable_second_leg() -> None:
    """Step 4: Second leg with positive gross net is skipped if it fails to beat fallback for q_2."""
    lot = _lot(q="100.000", p_min="30.00", v_fb="20.00")
    # B1 takes 60 kg: 60*(55-5) - 200 = 2800 (> 60*20 = 1200)
    b1 = _buyer(1, p="55.00", c="5.00", f="200.00", cap="60.000")
    # B2 for remaining 40 kg: 40*(32-2) - 450 = 750 > 0, BUT 40*v_fb = 800 > 750!
    # Must leave remaining 40 kg in fallback (2800 + 800 = 3600 > 2800 + 750 = 3550).
    b2 = _buyer(2, p="32.00", c="2.00", f="450.00", cap="50.000")

    res = optimize_split_lot(lot, [b1, b2], now=NOW)
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert [a.buyer_id for a in res.allocations] == [b1.buyer_id]
    assert res.allocated_kg == Decimal("60.000")
    assert res.fallback_remaining_kg == Decimal("40.000")
    assert res.exact_allocations_net_inr == Decimal("2800.00")
    assert res.exact_fallback_net_inr == Decimal("800.00")
    assert res.exact_total_net_inr == Decimal("3600.00")


def test_all_buyer_rejection_reasons_and_no_feasible_recovery() -> None:
    """Every rejection reason is recorded accurately and unprofitable scenarios return no_feasible_recovery."""
    lot = _lot(q="30.000", p_min="50.00", v_fb="25.00", flower=FlowerType.MARIGOLD)

    buyers = [
        _buyer(1, is_active=False),
        _buyer(2, flower=FlowerType.ROSE),
        _buyer(3, cap="0.000"),
        _buyer(4, exp_offset_min=0),  # expires_at == now -> expired
        _buyer(5, ddl_offset_min=-5),  # deadline_at < now -> passed
        _buyer(6, buyer_type=BuyerType.STANDING_PLATFORM, auto_match=False),
        # High net profit if allowed, but p_i = 49.99 < p_min = 50.00 -> rejected!
        _buyer(7, p="49.99", c="0.00", f="0.00", cap="30.000"),
        # p_i >= p_min, but unit margin 55 - 30 = 25 <= v_fb (25) -> rejected!
        _buyer(8, p="55.00", c="30.00", f="0.00", cap="30.000"),
        # unit margin 55 - 20 = 35 > 25 (gain 10/kg), max_q=30 -> gain 300, but F=300 (ties fallback, not >) -> rejected!
        _buyer(9, p="55.00", c="20.00", f="300.00", cap="30.000"),
    ]

    res = optimize_split_lot(lot, buyers, now=NOW)
    assert res.status == RecoveryProposalStatus.NO_FEASIBLE_RECOVERY
    assert res.is_feasible is False
    assert res.allocations == ()
    assert res.allocated_kg == Decimal("0.000")
    assert res.fallback_remaining_kg == Decimal("30.000")
    assert res.exact_total_net_inr == Decimal("750.00")  # 30 * 25 fallback preserved
    assert res.exact_net_gain_over_fallback_inr == Decimal("0.00")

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


def test_external_farmer_contact_without_auto_match_is_eligible() -> None:
    """External farmer contacts have auto_match_authorized=False by schema rule and are eligible for proposals."""
    lot = _lot(q="25.000", p_min="50.00", v_fb="10.00")
    ext_buyer = _buyer(
        1,
        p="50.00",  # exact boundary p_i == p_min
        c="2.00",
        f="50.00",
        cap="30.000",
        buyer_type=BuyerType.EXTERNAL_FARMER_CONTACT,
        auto_match=False,
        version=4,
    )
    res = optimize_split_lot(lot, [ext_buyer], now=NOW)
    assert res.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert len(res.allocations) == 1
    spec_json = res.to_allocations_json()
    assert spec_json[0]["buyer_type"] == "external_farmer_contact"
    assert spec_json[0]["buyer_version_snapshot"] == 4
    assert spec_json[0]["lot_version_snapshot"] == 2
    assert spec_json[0]["q_i"] == "25.000"
    assert spec_json[0]["net_inr"] == "1150.00"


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

    # Fractional kg * fractional INR (5 decimal exact product -> clean 2-decimal DB persistence)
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
    # 10.000 * (55.75 - 1.50) - 25.00 = 542.50 - 25.00 = 517.50
    # fallback: 2.345 * 10.25 = 24.03625 -> exact total = 541.53625, rounded = 541.54
    assert res.exact_total_net_inr == Decimal("541.53625")
    assert res.total_net_inr == Decimal("541.54")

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
    assert trace["exact_rupee_math"]["total_net_inr"] == "541.53625"
    assert trace["rounded_rupee_math"]["total_net_inr"] == "541.54"


def test_optimality_against_independent_exhaustive_oracle_and_permutation_invariance() -> None:
    """Verify exact optimality against brute-force oracle across 150 randomized instances."""
    rng = random.Random(20261224)

    for case_idx in range(150):
        n_buyers = rng.randint(1, 7)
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
        for b_idx in range(1, n_buyers + 1):
            # Include deliberate margin ties, expired buyers, external contacts, and high trip costs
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

        oracle_status, oracle_exact_net = _independent_exhaustive_oracle(lot, buyers, NOW)
        result = optimize_split_lot(lot, buyers, now=NOW)

        assert result.status == oracle_status, f"Status mismatch on case {case_idx}"
        assert result.exact_total_net_inr == oracle_exact_net, (
            f"Net mismatch on case {case_idx}: got {result.exact_total_net_inr}, "
            f"oracle {oracle_exact_net}"
        )

        # Verify allocation invariants & input-permutation determinism
        assert result.allocated_kg + result.fallback_remaining_kg == lot.unallocated_kg
        for alloc in result.allocations:
            assert alloc.quantity_kg > Decimal("0")
            assert alloc.price_per_kg >= lot.min_acceptable_price_per_kg
            assert alloc.exact_net_inr > alloc.quantity_kg * lot.fallback_net_per_kg

        shuffled = list(buyers)
        rng.shuffle(shuffled)
        shuffled_res = optimize_split_lot(lot, shuffled, now=NOW)
        assert shuffled_res.exact_total_net_inr == result.exact_total_net_inr
        assert shuffled_res.to_allocations_json() == result.to_allocations_json()


def test_zero_unallocated_kg_and_max_eligible_buyers_guard() -> None:
    zero_lot = _lot(q="0.000", p_min="30.00", v_fb="10.00")
    res = optimize_split_lot(zero_lot, [_buyer(1)], now=NOW)
    assert res.status == RecoveryProposalStatus.NO_FEASIBLE_RECOVERY
    assert res.allocated_kg == Decimal("0.000")
    assert res.fallback_remaining_kg == Decimal("0.000")
    assert res.exact_total_net_inr == Decimal("0.00")

    lot = _lot(q="100.000", p_min="30.00", v_fb="10.00")
    sixteen_buyers = [
        _buyer(i + 1, p="60.00", c="2.00", f="50.00", cap="20.000")
        for i in range(16)
    ]
    with pytest.raises(ValueError, match="max_eligible_buyers"):
        optimize_split_lot(lot, sixteen_buyers, now=NOW)


@pytest.mark.parametrize("n_buyers", [5, 10, 15])
def test_benchmark_5_10_15_buyers_latency(n_buyers: int) -> None:
    """Benchmark 5, 10, and 15 active eligible buyers with tightly competing fixed trip costs."""
    rng = random.Random(9000 + n_buyers)
    lot = _lot(q="100.000", p_min="35.00", v_fb="15.00")

    # Construct n_buyers where ALL n_buyers are strictly eligible (standalone gain > 0)
    # and higher unit-margin buyers have higher fixed trip costs so subsets actively compete.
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

    # Warm-up run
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
    assert median_ms < 5.0
