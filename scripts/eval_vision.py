"""Reproducible 20-image benchmark evaluator for the Phase 2.2 2-Gate Vision Guard (BR02).

Evaluates unseen images declared in a predefined ground-truth manifest against the live
production Vision pipeline (`validate_and_normalize_image` + `inspect_validated_image`
using Groq `qwen/qwen3.8-27b`) and reports Gate 1 accuracy, Gate 2 clarity/abstention
accuracy, exact condition agreement, failures, and latency percentiles.

Never logs or writes credentials.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.config import get_settings  # noqa: E402
from app.db.models import FlowerType  # noqa: E402
from app.vision import (  # noqa: E402
    GroqVisionClient,
    VisionOperationError,
    contains_forbidden_claim,
    inspect_validated_image,
    validate_and_normalize_image,
)


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = rank - lo
    return round(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]), 2)


def run_benchmark(
    manifest_path: Path,
    output_path: Path,
    *,
    pause_seconds: float = 12.0,
) -> dict[str, Any]:
    settings = get_settings()
    client = GroqVisionClient.from_settings(settings)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    items: list[dict[str, Any]] = manifest["images"]
    base_dir = manifest_path.parent

    records: list[dict[str, Any]] = []
    latencies_ms: list[float] = []

    gate1_matches = 0
    gate1_total = 0
    gate2_matches = 0
    gate2_total = 0
    exact_condition_matches = 0
    acceptable_condition_matches = 0
    provider_or_schema_failures = 0
    forbidden_claim_violations = 0

    for idx, item in enumerate(items):
        img_path = base_dir / item["filename"]
        raw_bytes = img_path.read_bytes()
        lot_flower = FlowerType(item.get("lot_flower_type", "marigold"))

        expected_gate1: bool | None = item.get("expected_gate1_is_flower")
        expected_gate2: str | None = item.get("expected_gate2_clarity")
        expected_cond: str = item["expected_condition"]
        acceptable_conds: list[str] = item.get(
            "acceptable_conditions", [expected_cond]
        )

        record: dict[str, Any] = {
            "id": item["id"],
            "category": item["category"],
            "filename": item["filename"],
            "description": item.get("description", ""),
            "lot_flower_type": lot_flower.value,
            "expected_gate1_is_flower": expected_gate1,
            "expected_gate2_clarity": expected_gate2,
            "expected_condition": expected_cond,
            "acceptable_conditions": acceptable_conds,
        }

        try:
            validated = validate_and_normalize_image(
                raw_bytes,
                max_bytes=settings.vision_max_image_bytes,
                min_dimension_px=settings.vision_min_dimension_px,
                max_dimension_px=settings.vision_max_dimension_px,
                max_pixels=settings.vision_max_pixels,
            )
            assessment = None
            for attempt in range(3):
                try:
                    assessment = inspect_validated_image(
                        validated,
                        lot_flower_type=lot_flower,
                        vision_client=client,
                        model=settings.groq_vision_model,
                        timeout_seconds=settings.groq_vision_timeout_seconds,
                    )
                    break
                except VisionOperationError as retry_exc:
                    if "rate limit" in str(retry_exc).lower() and attempt < 2:
                        time.sleep(15.0 * (attempt + 1))
                        continue
                    raise
            assert assessment is not None
            latencies_ms.append(assessment.provider_latency_ms)

            has_forbidden = contains_forbidden_claim(
                assessment.visual_notes_en
            ) or contains_forbidden_claim(assessment.visual_notes_bn)
            if has_forbidden:
                forbidden_claim_violations += 1

            g1_ok: bool | None = None
            if expected_gate1 is not None:
                gate1_total += 1
                if expected_gate1 is False:
                    # For unrelated non-flower images, Gate 1 passes if rejected (never accepted as a clear flower condition)
                    g1_ok = assessment.vision_gate1_is_flower is False
                else:
                    g1_ok = assessment.vision_gate1_is_flower is True
                if g1_ok:
                    gate1_matches += 1

            g2_ok: bool | None = None
            if expected_gate2 is not None:
                gate2_total += 1
                g2_ok = assessment.vision_gate2_clarity.value == expected_gate2
                if g2_ok:
                    gate2_matches += 1

            exact_ok = assessment.observed_condition.value == expected_cond
            accept_ok = assessment.observed_condition.value in acceptable_conds
            if exact_ok:
                exact_condition_matches += 1
            if accept_ok:
                acceptable_condition_matches += 1

            record.update(
                {
                    "status": "ok",
                    "actual_gate1_is_flower": assessment.vision_gate1_is_flower,
                    "actual_gate2_clarity": assessment.vision_gate2_clarity.value,
                    "actual_condition": assessment.observed_condition.value,
                    "detected_flower_type": (
                        assessment.detected_flower_type.value
                        if assessment.detected_flower_type is not None
                        else None
                    ),
                    "flower_name_bn": assessment.flower_name_bn,
                    "abstained": assessment.abstained,
                    "abstention_reason": assessment.abstention_reason,
                    "visual_cues": assessment.sanitized_cues,
                    "visual_notes_en": assessment.visual_notes_en,
                    "visual_notes_bn": assessment.visual_notes_bn,
                    "latency_ms": assessment.provider_latency_ms,
                    "gate1_match": g1_ok,
                    "gate2_match": g2_ok,
                    "exact_condition_match": exact_ok,
                    "acceptable_condition_match": accept_ok,
                    "forbidden_claim_detected": has_forbidden,
                }
            )
        except VisionOperationError as exc:
            provider_or_schema_failures += 1
            record.update(
                {
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                    "gate1_match": False if expected_gate1 is not None else None,
                    "gate2_match": False if expected_gate2 is not None else None,
                    "exact_condition_match": False,
                    "acceptable_condition_match": False,
                }
            )
            if expected_gate1 is not None:
                gate1_total += 1
            if expected_gate2 is not None:
                gate2_total += 1

        records.append(record)
        if idx + 1 < len(items) and pause_seconds > 0 and record.get("status") == "ok":
            time.sleep(pause_seconds)

    sorted_lat = sorted(latencies_ms)
    total_images = len(items)
    summary: dict[str, Any] = {
        "model": settings.groq_vision_model,
        "total_images": total_images,
        "provider_or_schema_failures": provider_or_schema_failures,
        "forbidden_claim_violations": forbidden_claim_violations,
        "gate1_accuracy": {
            "matched": gate1_matches,
            "total": gate1_total,
            "rate": round(gate1_matches / gate1_total, 4) if gate1_total else 0.0,
        },
        "gate2_clarity_accuracy": {
            "matched": gate2_matches,
            "total": gate2_total,
            "rate": round(gate2_matches / gate2_total, 4) if gate2_total else 0.0,
        },
        "exact_condition_agreement": {
            "matched": exact_condition_matches,
            "total": total_images,
            "rate": round(exact_condition_matches / total_images, 4)
            if total_images
            else 0.0,
        },
        "acceptable_condition_agreement": {
            "matched": acceptable_condition_matches,
            "total": total_images,
            "rate": round(acceptable_condition_matches / total_images, 4)
            if total_images
            else 0.0,
        },
        "latency_ms": {
            "count": len(sorted_lat),
            "min": round(sorted_lat[0], 2) if sorted_lat else 0.0,
            "median": round(statistics.median(sorted_lat), 2) if sorted_lat else 0.0,
            "mean": round(statistics.mean(sorted_lat), 2) if sorted_lat else 0.0,
            "p95": _percentile(sorted_lat, 95.0),
            "max": round(sorted_lat[-1], 2) if sorted_lat else 0.0,
        },
        "results": records,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Evaluate 2-Gate Vision Guard (BR02) on 20 unseen images."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=REPO_ROOT / "private_docs" / "vision_benchmark_20" / "manifest.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "private_docs" / "vision_benchmark_20" / "results.json",
    )
    parser.add_argument(
        "--pause-seconds",
        type=float,
        default=12.0,
    )
    args = parser.parse_args()
    summary = run_benchmark(
        args.manifest,
        args.output,
        pause_seconds=args.pause_seconds,
    )
    print(
        json.dumps(
            {k: v for k, v in summary.items() if k != "results"},
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
