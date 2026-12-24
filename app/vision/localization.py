"""Controlled English and Bengali localization for BR02 observational vision notes.

Eliminates model translation hallucinations (such as `marigold -> গোলাপ` instead of `গাঁদা`)
and prevents untrusted image text, invented remaining shelf-life hours/days, commercial grades,
or price predictions from ever entering farmer-facing visual notes.
"""

from __future__ import annotations

import re

from app.db.models import FlowerType, ObservedCondition, VisionClarity

FLOWER_NAME_EN: dict[FlowerType, str] = {
    FlowerType.MARIGOLD: "marigold",
    FlowerType.ROSE: "rose",
    FlowerType.TUBEROSE: "tuberose",
    FlowerType.JASMINE: "jasmine",
    FlowerType.OTHER: "flower",
}

FLOWER_NAME_BN: dict[FlowerType, str] = {
    FlowerType.MARIGOLD: "গাঁদা ফুল",
    FlowerType.ROSE: "গোলাপ ফুল",
    FlowerType.TUBEROSE: "রজনীগন্ধা ফুল",
    FlowerType.JASMINE: "জুঁই ফুল",
    FlowerType.OTHER: "ফুল",
}

# Controlled observational visual cues mapped to deterministic (EN, BN) phrases.
CONTROLLED_VISUAL_CUES: dict[str, tuple[str, str]] = {
    "intact_petals": ("intact petals", "অক্ষত পাপড়ি"),
    "vibrant_color": ("vibrant natural color", "উজ্জ্বল স্বাভাবিক রঙ"),
    "firm_bloom_heads": ("firm bloom structure", "টানটান ও সতেজ ফুলের গঠন"),
    "drooping_petals": ("drooping petals", "নুয়ে পড়া পাপড়ি"),
    "shriveled_edges": ("shriveled petal edges", "কুঁচকে যাওয়া পাপড়ির কিনারা"),
    "dull_faded_color": ("faded petal color", "ফ্যাকাশে পাপড়ির রঙ"),
    "brown_discoloration": ("brown petal discoloration", "পাপড়িতে বাদামি দাগ"),
    "mixed_fresh_and_wilted": (
        "mix of fresh and wilted blooms",
        "সতেজ ও নেতিয়ে পড়া ফুলের মিশ্রণ",
    ),
    "crushed_or_torn_petals": ("crushed or torn petals", "থেঁতলে বা ছিঁড়ে যাওয়া পাপড়ি"),
    "dark_rot_or_mold": ("dark rot or mold spots", "কালচে পচন বা ছত্রাকের দাগ"),
    "water_soaked_decay": ("water-soaked decaying petals", "ভেজা ও পচনধরা পাপড়ি"),
    "motion_or_focus_blur": ("blurry or out-of-focus image", "ঝাপসা বা অস্পষ্ট ছবি"),
    "poor_lighting_or_occlusion": (
        "low lighting or obstructed view",
        "কম আলো বা আংশিক ঢাকা দৃশ্য",
    ),
    "non_flower_subject": ("non-flower subject detected", "ফুলের বদলে অন্য বস্তু দেখা যাচ্ছে"),
}

POSITIVE_FRESH_CUES = frozenset(
    {"intact_petals", "vibrant_color", "firm_bloom_heads"}
)
DEGRADATION_CUES = frozenset(
    {
        "drooping_petals",
        "shriveled_edges",
        "dull_faded_color",
        "brown_discoloration",
        "mixed_fresh_and_wilted",
        "crushed_or_torn_petals",
        "dark_rot_or_mold",
        "water_soaked_decay",
    }
)
CLARITY_ISSUE_CUES = frozenset(
    {"motion_or_focus_blur", "poor_lighting_or_occlusion"}
)
FLOWER_SPECIFIC_CUES = POSITIVE_FRESH_CUES | DEGRADATION_CUES

# Defense-in-depth patterns banning invented shelf-life hours/days, commercial grades, and prices.
_FORBIDDEN_CLAIM_RE = re.compile(
    r"(?i)(\b\d+\s*(?:hours?|hrs?|days?|mins?|minutes?)\b"
    r"|shelf[\s-]*life"
    r"|\bgrade\s*[a-d1-3]\b"
    r"|export[\s-]*grade"
    r"|first[\s-]*quality"
    r"|₹|\brs\.?\s*\d|\binr\s*\d"
    r"|ঘণ্টা|দিন\s*টিকবে|গ্রেড|টাকা)"
)


def contains_forbidden_claim(text: str) -> bool:
    """Return True if text contains remaining-hours/days, commercial grades, or prices."""
    return bool(_FORBIDDEN_CLAIM_RE.search(text))


def assert_no_forbidden_claims(text: str) -> None:
    """Assert that rendered farmer-facing notes contain zero unsupported predictions."""
    if contains_forbidden_claim(text):
        raise ValueError("Rendered visual notes violated forbidden-claim policy")


def _subject_labels(
    lot_flower_type: FlowerType,
    detected_flower_type: FlowerType | None,
) -> tuple[str, str, str, bool]:
    """Return `(subject_en, subject_bn, primary_flower_bn, lot_flower_mismatch)`."""
    lot_en = FLOWER_NAME_EN[lot_flower_type]
    lot_bn = FLOWER_NAME_BN[lot_flower_type]

    mismatch = (
        detected_flower_type is not None
        and detected_flower_type != FlowerType.OTHER
        and lot_flower_type != FlowerType.OTHER
        and detected_flower_type != lot_flower_type
    )
    if mismatch and detected_flower_type is not None:
        det_en = FLOWER_NAME_EN[detected_flower_type]
        det_bn = FLOWER_NAME_BN[detected_flower_type]
        return (
            f"{det_en} blooms (lot registered as {lot_en})",
            f"{det_bn} (লটে {lot_bn} নথিভুক্ত)",
            det_bn,
            True,
        )

    effective_type = (
        lot_flower_type
        if lot_flower_type != FlowerType.OTHER
        else (detected_flower_type or FlowerType.OTHER)
    )
    eff_en = FLOWER_NAME_EN[effective_type]
    eff_bn = FLOWER_NAME_BN[effective_type]
    en_noun = "flower blooms" if effective_type == FlowerType.OTHER else f"{eff_en} blooms"
    return en_noun, eff_bn, eff_bn, False


def render_visual_notes(
    *,
    lot_flower_type: FlowerType,
    detected_flower_type: FlowerType | None,
    observed_condition: ObservedCondition,
    vision_gate1_is_flower: bool | None,
    vision_gate2_clarity: VisionClarity,
    cues: list[str],
    abstention_reason: str | None = None,
) -> tuple[str, str, str, bool]:
    """Deterministically build `(visual_notes_en, visual_notes_bn, flower_name_bn, lot_flower_mismatch)`."""
    valid_cues = [c for c in cues if c in CONTROLLED_VISUAL_CUES]

    if observed_condition == ObservedCondition.REJECTED or vision_gate1_is_flower is False:
        notes_en = (
            "Image rejected by Gate 1: no flower harvest detected. "
            "Please upload a clear photograph of the harvested flowers."
        )
        notes_bn = (
            f"ছবিটি গ্রহণযোগ্য নয়: এখানে {FLOWER_NAME_BN[lot_flower_type]} বা কোনো ফুলের ফসল দেখা যাচ্ছে না। "
            "অনুগ্রহ করে তোলা ফুলের স্পষ্ট ছবি আপলোড করুন।"
        )
        assert_no_forbidden_claims(notes_en)
        assert_no_forbidden_claims(notes_bn)
        return notes_en, notes_bn, FLOWER_NAME_BN[lot_flower_type], False

    subject_en, subject_bn, flower_bn, mismatch = _subject_labels(
        lot_flower_type, detected_flower_type
    )

    if observed_condition == ObservedCondition.UNCERTAIN:
        if abstention_reason == "insufficient_clarity_unreliable_identification":
            clarity_cues_en = [
                CONTROLLED_VISUAL_CUES[c][0]
                for c in valid_cues
                if c in CLARITY_ISSUE_CUES
            ]
            clarity_cues_bn = [
                CONTROLLED_VISUAL_CUES[c][1]
                for c in valid_cues
                if c in CLARITY_ISSUE_CUES
            ]
            cue_suffix_en = (
                f" ({', '.join(clarity_cues_en)})" if clarity_cues_en else ""
            )
            cue_suffix_bn = (
                f" ({', '.join(clarity_cues_bn)})" if clarity_cues_bn else ""
            )
            notes_en = (
                f"Inspection abstained for {subject_en}: image clarity is insufficient"
                f"{cue_suffix_en} to confirm the subject or visible flower condition. "
                "Please retake a steady, well-lit photograph."
            )
            notes_bn = (
                f"{subject_bn}-এর ছবির স্পষ্টতা অপর্যাপ্ত{cue_suffix_bn} হওয়ায় ফসল বা এর অবস্থা নিশ্চিত করা যায়নি। "
                "অনুগ্রহ করে পর্যাপ্ত আলোতে স্থির ও স্পষ্ট ছবি তুলুন।"
            )
        elif abstention_reason and abstention_reason.startswith("contradictory_"):
            notes_en = (
                f"Inspection abstained conservatively for {subject_en}: conflicting visual signals "
                "prevented a reliable assessment. Please upload a clear, well-lit close-up photo."
            )
            notes_bn = (
                f"{subject_bn}-এর দৃশ্যমান অবস্থা নিশ্চিতভাবে নির্ণয় করা যায়নি (অস্পষ্ট বা পরস্পরবিরোধী সংকেত)। "
                "অনুগ্রহ করে পর্যাপ্ত আলোতে কাছ থেকে তোলা স্পষ্ট ছবি দিন।"
            )
        elif vision_gate2_clarity == VisionClarity.INSUFFICIENT:
            clarity_cues_en = [
                CONTROLLED_VISUAL_CUES[c][0]
                for c in valid_cues
                if c in CLARITY_ISSUE_CUES
            ]
            clarity_cues_bn = [
                CONTROLLED_VISUAL_CUES[c][1]
                for c in valid_cues
                if c in CLARITY_ISSUE_CUES
            ]
            cue_suffix_en = (
                f" ({', '.join(clarity_cues_en)})" if clarity_cues_en else ""
            )
            cue_suffix_bn = (
                f" ({', '.join(clarity_cues_bn)})" if clarity_cues_bn else ""
            )
            notes_en = (
                f"Inspection abstained by Gate 2 for {subject_en}: image clarity is insufficient"
                f"{cue_suffix_en}. Please retake a steady, well-lit photograph."
            )
            notes_bn = (
                f"{subject_bn}-এর ছবির স্পষ্টতা অপর্যাপ্ত{cue_suffix_bn}, তাই দৃশ্যমান অবস্থা অনুমান করা হয়নি। "
                "অনুগ্রহ করে পর্যাপ্ত আলোতে স্থির ও স্পষ্ট ছবি তুলুন।"
            )
        else:
            notes_en = (
                f"Inspection abstained for {subject_en}: visible petal condition is ambiguous. "
                "Please upload a closer, clearer photograph."
            )
            notes_bn = (
                f"{subject_bn}-এর পাপড়ির দৃশ্যমান অবস্থা ছবিতে স্পষ্টভাবে বোঝা যাচ্ছে না। "
                "অনুগ্রহ করে কাছ থেকে তোলা স্পষ্ট ছবি দিন।"
            )
        assert_no_forbidden_claims(notes_en)
        assert_no_forbidden_claims(notes_bn)
        return notes_en, notes_bn, flower_bn, mismatch

    # Passing Gate 1 & Gate 2 observational states (never grades or shelf-life predictions)
    cue_list_en = [
        CONTROLLED_VISUAL_CUES[c][0]
        for c in valid_cues
        if c in FLOWER_SPECIFIC_CUES
    ][:3]
    cue_list_bn = [
        CONTROLLED_VISUAL_CUES[c][1]
        for c in valid_cues
        if c in FLOWER_SPECIFIC_CUES
    ][:3]

    if observed_condition == ObservedCondition.FRESH:
        cues_en = ", ".join(cue_list_en or ["intact petals", "vibrant natural color"])
        cues_bn = ", ".join(cue_list_bn or ["অক্ষত পাপড়ি", "উজ্জ্বল স্বাভাবিক রঙ"])
        notes_en = (
            f"Observational check on {subject_en}: visibly fresh appearance ({cues_en}). "
            "Visual observation only; not a commercial grade."
        )
        notes_bn = (
            f"দৃশ্যমান পর্যবেক্ষণ ({subject_bn}): ফুলগুলো আপাতদৃষ্টিতে সতেজ দেখাচ্ছে ({cues_bn})। "
            "এটি কেবল ছবির দৃশ্যমান পর্যবেক্ষণ, কোনো বাণিজ্যিক মানের নিশ্চয়তা নয়।"
        )
    elif observed_condition == ObservedCondition.VISIBLY_WILTED:
        cues_en = ", ".join(cue_list_en or ["drooping petals", "shriveled petal edges"])
        cues_bn = ", ".join(cue_list_bn or ["নুয়ে পড়া পাপড়ি", "কুঁচকে যাওয়া পাপড়ির কিনারা"])
        notes_en = (
            f"Observational check on {subject_en}: signs of visible wilting ({cues_en}). "
            "Visual observation only; inspect blooms physically."
        )
        notes_bn = (
            f"দৃশ্যমান পর্যবেক্ষণ ({subject_bn}): ফুলে নেতিয়ে পড়ার লক্ষণ দেখা যাচ্ছে ({cues_bn})। "
            "এটি কেবল ছবির দৃশ্যমান পর্যবেক্ষণ।"
        )
    elif observed_condition == ObservedCondition.MIXED_QUALITY:
        cues_en = ", ".join(
            cue_list_en or ["mix of fresh and wilted blooms"]
        )
        cues_bn = ", ".join(
            cue_list_bn or ["সতেজ ও নেতিয়ে পড়া ফুলের মিশ্রণ"]
        )
        notes_en = (
            f"Observational check on {subject_en}: mixed visible condition across the lot ({cues_en}). "
            "Visual observation only; sorting may be helpful."
        )
        notes_bn = (
            f"দৃশ্যমান পর্যবেক্ষণ ({subject_bn}): লটে মিশ্র অবস্থা দেখা যাচ্ছে ({cues_bn})। "
            "এটি কেবল ছবির দৃশ্যমান পর্যবেক্ষণ।"
        )
    else:  # ObservedCondition.DAMAGED
        cues_en = ", ".join(
            cue_list_en or ["brown petal discoloration", "crushed or torn petals"]
        )
        cues_bn = ", ".join(
            cue_list_bn or ["পাপড়িতে বাদামি দাগ", "থেঁতলে বা ছিঁড়ে যাওয়া পাপড়ি"]
        )
        notes_en = (
            f"Observational check on {subject_en}: visible petal damage or decay cues ({cues_en}). "
            "Visual observation only; inspect affected blooms physically."
        )
        notes_bn = (
            f"দৃশ্যমান পর্যবেক্ষণ ({subject_bn}): পাপড়িতে ক্ষতি বা পচনের দৃশ্যমান লক্ষণ রয়েছে ({cues_bn})। "
            "এটি কেবল ছবির দৃশ্যমান পর্যবেক্ষণ; ক্ষতিগ্রস্ত ফুল আলাদাভাবে পরীক্ষা করুন।"
        )

    assert_no_forbidden_claims(notes_en)
    assert_no_forbidden_claims(notes_bn)
    return notes_en, notes_bn, flower_bn, mismatch
