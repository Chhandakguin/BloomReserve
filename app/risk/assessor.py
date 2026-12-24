"""Deterministic Scientific Qualitative Freshness Risk Engine (BR03).

Grounded strictly in verified ICAR post-harvest floriculture research:
- Citation: Myadam Naveen Kumar, Ritu Jain, M. C. Singh, A. K. Tiwari, Babita Singh,
  Shruti Sethi, Lekshmy Sathee, Khajanchi Lal, Amrender Kumar, and K. Madhavi (2024),
  "Evaluation of packaging materials for enhancing the storage life of marigold flowers
  (Tagetes erecta)", Indian Journal of Agricultural Sciences 94(2): 192-197.
  DOI: https://doi.org/10.56093/ijas.v94i2.142634
- Scope & Non-Threshold Safeguard:
  * Experimental regime compared shrink-wrap/polymeric packaging at 6±2°C vs ambient 27±2°C
    in loose marigold (Pusa Basanti Gainda).
  * NEVER uses numeric spoilage temperature cutoffs, decay coefficients, or remaining-hours
    predictions.
  * NEVER equates Open-Meteo outdoor macro weather with in-room storage temperature.
  * Abstains (`uncertain`) whenever vision rejected/abstained, weather is unavailable/stale,
    or location cannot be resolved.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.db.models import (
    FlowerType,
    FreshnessRisk,
    ObservedCondition,
    StorageCondition,
    VisionClarity,
)
from app.risk.weather import WeatherFetchResult
from app.vision.guard import VisionAssessment
from app.vision.localization import assert_no_forbidden_claims

ICAR_RESEARCH_REFERENCE: dict[str, str] = {
    "doi": "10.56093/ijas.v94i2.142634",
    "url": "https://doi.org/10.56093/ijas.v94i2.142634",
    "citation": (
        "Kumar et al. (2024), Evaluation of packaging materials for enhancing the storage life "
        "of marigold flowers (Tagetes erecta), Indian Journal of Agricultural Sciences 94(2): 192-197"
    ),
    "experimental_scope": (
        "2021-2022 ICAR-IARI study on loose marigold (Tagetes erecta var. Pusa Basanti Gainda) "
        "comparing shrink-wrap and film packaging under 6±2°C refrigerated vs 27±2°C ambient storage."
    ),
}

_SCIENTIFIC_LIMITATIONS: list[str] = [
    "Qualitative urgency classification only; no remaining shelf-life hours, decay coefficients, or numeric spoilage cutoffs are predicted.",
    "ICAR reference experiments (6±2°C cold vs 27±2°C ambient) studied packaged marigold var. Pusa Basanti Gainda and are not universal temperature thresholds across species, cultivars, or farm handling.",
    "Open-Meteo reports outdoor macro-level 2m air temperature, humidity, and precipitation estimates, which are not direct measurements inside the farmer's storage space or cold room.",
]


@dataclass(frozen=True)
class FreshnessRiskAssessment:
    """Complete BR03 qualitative risk assessment and auditable metadata."""

    freshness_risk: FreshnessRisk
    abstained: bool
    weather_temp_c: float | None
    weather_humidity_pct: float | None
    weather_rain_mm: float | None
    risk_summary_en: str
    risk_summary_bn: str
    risk_assumptions_json: dict[str, Any]


def assess_freshness_risk(
    *,
    flower_type: FlowerType,
    storage_condition: StorageCondition,
    vision: VisionAssessment,
    weather_result: WeatherFetchResult,
) -> FreshnessRiskAssessment:
    """Compute qualitative freshness risk deterministically from verified evidence."""
    obs = weather_result.observation
    is_weather_usable = weather_result.status == "ok" and obs is not None

    weather_temp_c = obs.temperature_c if is_weather_usable and obs else None
    weather_humidity_pct = obs.humidity_pct if is_weather_usable and obs else None
    weather_rain_mm = obs.precipitation_mm if is_weather_usable and obs else None

    assumptions: list[str] = [
        f"Reported storage condition ('{storage_condition.value}') is farmer-reported and not sensor-verified.",
        "Open-Meteo outdoor measurements reflect ambient district macro-weather, never actual indoor/cold-storage temperature.",
    ]
    if flower_type != FlowerType.MARIGOLD:
        assumptions.append(
            f"ICAR 2024 baseline evaluated marigold (Tagetes erecta); applied qualitatively as general post-harvest cooling vs ambient principle for '{flower_type.value}'."
        )

    risk: FreshnessRisk
    abstained = False

    # 1. Abstain on rejected or uncertain vision evidence
    if (
        vision.observed_condition in (ObservedCondition.REJECTED, ObservedCondition.UNCERTAIN)
        or vision.vision_gate1_is_flower is not True
        or vision.vision_gate2_clarity != VisionClarity.SUFFICIENT
    ):
        risk = FreshnessRisk.UNCERTAIN
        abstained = True
        assumptions.append(
            f"Risk engine abstained because visual inspection did not establish a clear flower condition (observed_condition='{vision.observed_condition.value}', clarity='{vision.vision_gate2_clarity.value}')."
        )
        summary_en = (
            "Freshness risk is uncertain because visual inspection did not confirm a clear flower harvest state. "
            "Upload a clear photograph to complete risk evaluation."
        )
        summary_bn = (
            "সতেজতার ঝুঁকি অনিশ্চিত কারণ ছবি থেকে ফুলের স্পষ্ট দৃশ্যমান অবস্থা নিশ্চিত করা যায়নি। "
            "অনুগ্রহ করে স্পষ্ট ছবি আপলোড করুন।"
        )

    # 2. Abstain when live Open-Meteo evidence is missing, errored, or stale
    elif not is_weather_usable:
        risk = FreshnessRisk.UNCERTAIN
        abstained = True
        if vision.observed_condition in (
            ObservedCondition.DAMAGED,
            ObservedCondition.VISIBLY_WILTED,
            ObservedCondition.MIXED_QUALITY,
        ):
            assumptions.append(
                f"Vision observed '{vision.observed_condition.value}', but combined risk abstained to 'uncertain' because live Open-Meteo weather evidence status was '{weather_result.status}'. Prioritize physical inspection and prompt handling."
            )
            summary_en = (
                f"Visual signs of {vision.observed_condition.value.replace('_', ' ')} were seen, "
                f"but combined freshness risk abstained to uncertain because live weather evidence is unavailable ({weather_result.status})."
            )
            summary_bn = (
                "ছবিতে ফুলের ক্ষয় বা নেতিয়ে পড়ার লক্ষণ দেখা গেছে, তবে লাইভ আবহাওয়ার তথ্য না থাকায় "
                "সামগ্রিক ঝুঁকি অনিশ্চিত হিসেবে রাখা হয়েছে। দ্রুত ফসল পরীক্ষা ও বিক্রির ব্যবস্থা নিন।"
            )
        else:
            assumptions.append(
                f"Risk engine abstained to 'uncertain' because live Open-Meteo weather evidence status was '{weather_result.status}'."
            )
            summary_en = (
                f"Freshness risk is uncertain because live outdoor weather evidence is unavailable ({weather_result.status}). "
                "Visual condition appears fresh, but physical check and location coordinates are recommended."
            )
            summary_bn = (
                "লাইভ আবহাওয়ার তথ্য না থাকায় সতেজতার ঝুঁকি অনিশ্চিত। "
                "ছবিতে ফুল সতেজ দেখালেও সংরক্ষণের অবস্থা নিজে যাচাই করুন।"
            )

    # 3. Passing Vision + Valid Fresh Open-Meteo Weather -> Deterministic Qualitative Rules
    elif vision.observed_condition in (
        ObservedCondition.DAMAGED,
        ObservedCondition.VISIBLY_WILTED,
        ObservedCondition.MIXED_QUALITY,
    ):
        assert obs is not None
        risk = FreshnessRisk.ELEVATED_RISK
        assumptions.append(
            f"Elevated risk driven by visible petal deterioration ('{vision.observed_condition.value}') observed by Gate 1/2 inspection."
        )
        assumptions.append(
            f"Outdoor Open-Meteo context at {obs.observed_at.isoformat()}: {obs.temperature_c}°C, {obs.humidity_pct}% RH, {obs.precipitation_mm} mm rain (outdoor estimate only)."
        )
        summary_en = (
            f"Elevated post-harvest risk: visual check observed {vision.observed_condition.value.replace('_', ' ')} under '{storage_condition.value}' storage. "
            f"Outdoor Open-Meteo context: {obs.temperature_c}°C, {obs.humidity_pct}% RH, {obs.precipitation_mm} mm rain."
        )
        summary_bn = (
            f"উচ্চ সতেজতা ঝুঁকি: ছবিতে ফুলের অবস্থার অবনতি দেখা গেছে এবং সংরক্ষণ পদ্ধতি '{storage_condition.value}'। "
            f"বাইরের আবহাওয়া ({obs.observed_at.strftime('%H:%M')} UTC): {obs.temperature_c}°C, আর্দ্রতা {obs.humidity_pct}%, বৃষ্টি {obs.precipitation_mm} মিমি (সংরক্ষণ ঘরের তাপমাত্রা নয়)।"
        )

    elif storage_condition == StorageCondition.AMBIENT:
        assert obs is not None
        risk = FreshnessRisk.ELEVATED_RISK
        assumptions.append(
            "Elevated risk: unrefrigerated ambient storage exposes cut blooms to faster physiological moisture loss and senescence compared with cooled storage (ICAR Kumar et al., 2024 qualitative baseline)."
        )
        assumptions.append(
            f"Outdoor Open-Meteo context at {obs.observed_at.isoformat()}: {obs.temperature_c}°C, {obs.humidity_pct}% RH, {obs.precipitation_mm} mm rain (outdoor estimate only; no numeric cutoff applied)."
        )
        summary_en = (
            f"Elevated post-harvest risk: blooms look visually fresh, but unrefrigerated 'ambient' storage accelerates quality decline per ICAR post-harvest principles. "
            f"Outdoor Open-Meteo reading: {obs.temperature_c}°C, {obs.humidity_pct}% RH, {obs.precipitation_mm} mm rain."
        )
        summary_bn = (
            f"উচ্চ সতেজতা ঝুঁকি: ছবিতে ফুল সতেজ দেখালেও খোলা/সাধারণ ('ambient') সংরক্ষণে দ্রুত সতেজতা হ্রাসের ঝুঁকি থাকে। "
            f"বাইরের আবহাওয়া: {obs.temperature_c}°C, আর্দ্রতা {obs.humidity_pct}%, বৃষ্টি {obs.precipitation_mm} মিমি।"
        )

    elif storage_condition == StorageCondition.SHADED and obs is not None and obs.precipitation_mm > 0.0:
        risk = FreshnessRisk.ELEVATED_RISK
        assumptions.append(
            f"Elevated risk: shaded storage lacks active cooling/sealing while outdoor Open-Meteo reports active rainfall ({obs.precipitation_mm} mm), raising ambient moisture/spoilage pressure during handling."
        )
        assumptions.append(
            f"Outdoor Open-Meteo context at {obs.observed_at.isoformat()}: {obs.temperature_c}°C, {obs.humidity_pct}% RH, {obs.precipitation_mm} mm rain."
        )
        summary_en = (
            f"Elevated post-harvest risk: blooms look visually fresh in shaded storage, but active outdoor precipitation ({obs.precipitation_mm} mm) raises moisture-handling pressure without active cooling."
        )
        summary_bn = (
            f"উচ্চ সতেজতা ঝুঁকি: ফুল সতেজ ও ছায়ায় থাকলেও বাইরে বৃষ্টিপাত ({obs.precipitation_mm} মিমি) রেকর্ড হয়েছে, যা আর্দ্রতাজনিত ঝুঁকি বাড়াতে পারে।"
        )

    elif storage_condition == StorageCondition.SHADED:
        assert obs is not None
        risk = FreshnessRisk.LOWER_RISK
        assumptions.append(
            "Lower relative risk: blooms look visibly fresh and reported shaded storage shields from direct solar load without active outdoor precipitation; passive shade is not cold storage and actual shed microclimate is unmeasured."
        )
        assumptions.append(
            f"Outdoor Open-Meteo context at {obs.observed_at.isoformat()}: {obs.temperature_c}°C, {obs.humidity_pct}% RH, {obs.precipitation_mm} mm rain (outdoor estimate only)."
        )
        summary_en = (
            f"Lower qualitative risk: blooms look visibly fresh and shaded storage reduces direct sun exposure with dry outdoor weather ({obs.precipitation_mm} mm rain). "
            "Shade is not cold storage; continue monitoring physically."
        )
        summary_bn = (
            f"তুলনামূলক কম ঝুঁকি: ছবিতে ফুল সতেজ ও ছায়ায় সংরক্ষিত এবং বাইরে বৃষ্টি নেই ({obs.precipitation_mm} মিমি)। "
            "তবে ছায়া হিমঘর নয়—বাইরের আবহাওয়া ({0}°C) কেবল আনুমানিক তথ্য।"
        ).format(obs.temperature_c)

    else:  # StorageCondition.REFRIGERATED + FRESH + usable weather
        assert obs is not None
        risk = FreshnessRisk.LOWER_RISK
        assumptions.append(
            "Lower qualitative risk: visibly fresh blooms paired with reported refrigerated storage align with ICAR low-temperature post-harvest cooling principles (Kumar et al., 2024); assumes active cold storage maintains cool conditions independently of outdoor weather."
        )
        assumptions.append(
            f"Outdoor Open-Meteo context for transport/dispatch awareness at {obs.observed_at.isoformat()}: {obs.temperature_c}°C, {obs.humidity_pct}% RH, {obs.precipitation_mm} mm rain."
        )
        summary_en = (
            f"Lower qualitative risk: blooms appear visibly fresh under reported refrigerated storage. "
            f"Outdoor dispatch weather ({obs.temperature_c}°C, {obs.humidity_pct}% RH) is recorded only for transit context."
        )
        summary_bn = (
            f"তুলনামূলক কম ঝুঁকি: ছবিতে ফুল সতেজ দেখাচ্ছে এবং হিমঘরে সংরক্ষিত। "
            f"বাইরের আবহাওয়া ({obs.temperature_c}°C, আর্দ্রতা {obs.humidity_pct}%) কেবল পরিবহন সতর্কতার জন্য সংরক্ষিত।"
        )

    assert_no_forbidden_claims(summary_en)
    assert_no_forbidden_claims(summary_bn)

    assumptions_json: dict[str, Any] = {
        "qualitative_risk": risk.value,
        "abstained": abstained,
        "evidence_inputs": {
            "flower_type": flower_type.value,
            "storage_condition": storage_condition.value,
            "observed_condition": vision.observed_condition.value,
            "vision_gate1_is_flower": vision.vision_gate1_is_flower,
            "vision_gate2_clarity": vision.vision_gate2_clarity.value,
        },
        "weather_source": {
            "provider": "open-meteo" if weather_result.status != "skipped_vision_abstained" else None,
            "status": weather_result.status,
            "coordinate_source": weather_result.coordinate_source,
            "latitude": weather_result.latitude,
            "longitude": weather_result.longitude,
            "weather_observed_at": obs.observed_at.isoformat() if obs else None,
            "fetched_at": obs.fetched_at.isoformat() if obs else None,
            "temperature_2m_c": obs.temperature_c if is_weather_usable and obs else None,
            "relative_humidity_2m_pct": obs.humidity_pct if is_weather_usable and obs else None,
            "precipitation_mm": obs.precipitation_mm if is_weather_usable and obs else None,
            "stale_temperature_2m_c": obs.temperature_c if weather_result.status == "stale_weather" and obs else None,
            "detail": weather_result.detail,
            "weather_is_outdoor_macro_estimate": True,
        },
        "research_reference": ICAR_RESEARCH_REFERENCE,
        "assumptions": assumptions,
        "scientific_limitations": _SCIENTIFIC_LIMITATIONS,
    }

    return FreshnessRiskAssessment(
        freshness_risk=risk,
        abstained=abstained,
        weather_temp_c=weather_temp_c,
        weather_humidity_pct=weather_humidity_pct,
        weather_rain_mm=weather_rain_mm,
        risk_summary_en=summary_en,
        risk_summary_bn=summary_bn,
        risk_assumptions_json=assumptions_json,
    )
