"""Deterministic multilingual financial explanations from optimizer trace (BR12).

Security & Accounting Invariants:
1. All numbers are derived strictly from trusted `Decimal` `OptimizationResult` fields.
2. External AI never computes, edits, or approximates quantities, prices, costs, or revenue.
3. Explicitly separates pre-approval `confirmed_revenue_inr` (`0.00`),
   `projected_standing_net_inr` (pending approval), `unconfirmed_external_offer_net_inr`
   (pending external reply), and residual fallback value.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from app.db.models import BuyerType, FlowerType, RecoveryProposal, RecoveryProposalStatus
from app.optimizer.solver import (
    BuyerDisposition,
    BuyerEvaluation,
    BuyerRejectionReason,
    OptimizationResult,
)

_INR_QUANTUM = Decimal("0.01")
_KG_QUANTUM = Decimal("0.001")

_FLOWER_NAMES_BN: dict[FlowerType, str] = {
    FlowerType.MARIGOLD: "গাঁদা ফুল",
    FlowerType.ROSE: "গোলাপ ফুল",
    FlowerType.TUBEROSE: "রজনীগন্ধা ফুল",
    FlowerType.JASMINE: "জুঁই ফুল",
    FlowerType.OTHER: "অন্যান্য ফুল",
}

_FLOWER_NAMES_HI: dict[FlowerType, str] = {
    FlowerType.MARIGOLD: "गेंदा फूल",
    FlowerType.ROSE: "गुलाब फूल",
    FlowerType.TUBEROSE: "रजनीगंधा फूल",
    FlowerType.JASMINE: "चमेली फूल",
    FlowerType.OTHER: "अन्य फूल",
}

_REJECTION_LABELS_EN: dict[BuyerRejectionReason, str] = {
    BuyerRejectionReason.INACTIVE: "inactive",
    BuyerRejectionReason.FLOWER_TYPE_MISMATCH: "flower type mismatch",
    BuyerRejectionReason.NO_REMAINING_CAPACITY: "no remaining capacity",
    BuyerRejectionReason.DEMAND_EXPIRED: "demand expired",
    BuyerRejectionReason.DEADLINE_PASSED: "delivery deadline passed",
    BuyerRejectionReason.STANDING_DEMAND_NOT_AUTHORIZED: "standing buyer not auto-match authorized",
    BuyerRejectionReason.EXTERNAL_CONTACTS_EXCLUDED: "external contacts excluded",
    BuyerRejectionReason.BELOW_MIN_ACCEPTABLE_PRICE: "unit price below farmer floor",
    BuyerRejectionReason.UNIT_MARGIN_NOT_ABOVE_FALLBACK: "unit margin does not beat fallback",
    BuyerRejectionReason.FIXED_TRIP_COST_EXCEEDS_GAIN: "fixed trip cost exceeds fallback gain",
    BuyerRejectionReason.ZERO_REALIZABLE_PAISA_GAIN: "no realizable gain after paisa rounding",
}

_REJECTION_LABELS_BN: dict[BuyerRejectionReason, str] = {
    BuyerRejectionReason.INACTIVE: "নিষ্ক্রিয়",
    BuyerRejectionReason.FLOWER_TYPE_MISMATCH: "ফুলের ধরন মেলে না",
    BuyerRejectionReason.NO_REMAINING_CAPACITY: "ধারণক্ষমতা নেই",
    BuyerRejectionReason.DEMAND_EXPIRED: "চাহিদার মেয়াদ শেষ",
    BuyerRejectionReason.DEADLINE_PASSED: "ডেলিভারির সময়সীমা পেরিয়ে গেছে",
    BuyerRejectionReason.STANDING_DEMAND_NOT_AUTHORIZED: "স্বয়ংক্রিয় ম্যাচিং অনুমোদিত নয়",
    BuyerRejectionReason.EXTERNAL_CONTACTS_EXCLUDED: "বাহ্যিক যোগাযোগ বাদ দেওয়া হয়েছে",
    BuyerRejectionReason.BELOW_MIN_ACCEPTABLE_PRICE: "দর ন্যূনতম গ্রহণযোগ্য দামের নিচে",
    BuyerRejectionReason.UNIT_MARGIN_NOT_ABOVE_FALLBACK: "একক নিট লাভ বিকল্প আয়ের চেয়ে বেশি নয়",
    BuyerRejectionReason.FIXED_TRIP_COST_EXCEEDS_GAIN: "নির্দিষ্ট পরিবহণ খরচ অতিরিক্ত লাভকে ছাড়িয়ে গেছে",
    BuyerRejectionReason.ZERO_REALIZABLE_PAISA_GAIN: "পয়সা হিসাবের পরে প্রকৃত বাড়তি লাভ শূন্য",
}

_REJECTION_LABELS_HI: dict[BuyerRejectionReason, str] = {
    BuyerRejectionReason.INACTIVE: "निष्क्रिय",
    BuyerRejectionReason.FLOWER_TYPE_MISMATCH: "फूल का प्रकार मेल नहीं खाता",
    BuyerRejectionReason.NO_REMAINING_CAPACITY: "शेष क्षमता उपलब्ध नहीं",
    BuyerRejectionReason.DEMAND_EXPIRED: "मांग की समय-सीमा समाप्त",
    BuyerRejectionReason.DEADLINE_PASSED: "डिलीवरी समय-सीमा निकल चुकी है",
    BuyerRejectionReason.STANDING_DEMAND_NOT_AUTHORIZED: "ऑटो-मैच के लिए अधिकृत नहीं",
    BuyerRejectionReason.EXTERNAL_CONTACTS_EXCLUDED: "बाहरी संपर्क शामिल नहीं",
    BuyerRejectionReason.BELOW_MIN_ACCEPTABLE_PRICE: "दाम किसान की न्यूनतम कीमत से कम",
    BuyerRejectionReason.UNIT_MARGIN_NOT_ABOVE_FALLBACK: "प्रति किलो शुद्ध लाभ वैकल्पिक आय से अधिक नहीं",
    BuyerRejectionReason.FIXED_TRIP_COST_EXCEEDS_GAIN: "निश्चित परिवहन खर्च अतिरिक्त लाभ से अधिक है",
    BuyerRejectionReason.ZERO_REALIZABLE_PAISA_GAIN: "पैसा राउंडिंग के बाद वास्तविक अतिरिक्त लाभ शून्य है",
}


@dataclass(frozen=True)
class LocalizedExplanations:
    """Deterministic trilingual explanations generated from exact optimizer outputs."""

    explanation_en: str
    explanation_bn: str
    explanation_hi: str


def _fmt_kg(value: Decimal) -> str:
    return format(value.quantize(_KG_QUANTUM), "f")


def _fmt_inr(value: Decimal) -> str:
    return format(value.quantize(_INR_QUANTUM), "f")


def _summarize_rejections(
    evals: tuple[BuyerEvaluation, ...],
    labels: dict[BuyerRejectionReason, str],
    *,
    limit: int = 3,
) -> list[str]:
    counts: Counter[BuyerRejectionReason] = Counter()
    names_by_reason: dict[BuyerRejectionReason, list[str]] = {}
    for ev in evals:
        if ev.disposition != BuyerDisposition.REJECTED_INELIGIBLE:
            continue
        for reason in ev.rejection_reasons:
            counts[reason] += 1
            names_by_reason.setdefault(reason, [])
            if len(names_by_reason[reason]) < 2 and ev.buyer_name not in names_by_reason[reason]:
                names_by_reason[reason].append(ev.buyer_name)
    summaries: list[str] = []
    for reason, cnt in counts.most_common(limit):
        lbl = labels[reason]
        sample = ", ".join(names_by_reason[reason])
        summaries.append(f"{lbl} ({cnt}: {sample})")
    return summaries


def build_deterministic_explanations(opt: OptimizationResult) -> LocalizedExplanations:
    """Generate exact-Decimal EN, BN, and HI explanations directly from `OptimizationResult`."""
    unalloc = _fmt_kg(opt.unallocated_kg)
    alloc_kg = _fmt_kg(opt.allocated_kg)
    rem_kg = _fmt_kg(opt.fallback_remaining_kg)
    total_net = _fmt_inr(opt.total_net_inr)
    baseline_fb = _fmt_inr(opt.baseline_fallback_net_inr)
    gain = _fmt_inr(opt.net_gain_over_fallback_inr)
    v_fb = _fmt_inr(opt.fallback_net_per_kg)
    p_min = _fmt_inr(opt.min_acceptable_price_per_kg)
    confirmed_inr = _fmt_inr(opt.confirmed_revenue_inr)
    proj_standing_inr = _fmt_inr(opt.projected_standing_net_inr)
    proj_standing_kg = _fmt_kg(opt.projected_standing_kg)
    ext_pending_inr = _fmt_inr(opt.unconfirmed_external_offer_net_inr)
    ext_pending_kg = _fmt_kg(opt.unconfirmed_external_offer_kg)
    fb_rem_inr = _fmt_inr(opt.fallback_net_inr)

    flower_en = opt.flower_type.value
    flower_bn = _FLOWER_NAMES_BN.get(opt.flower_type, "ফুল")
    flower_hi = _FLOWER_NAMES_HI.get(opt.flower_type, "फूल")

    outcompeted = [
        ev for ev in opt.buyer_evaluations if ev.disposition == BuyerDisposition.OUTCOMPETED_BY_OPTIMAL_PLAN
    ]

    if not opt.is_feasible:
        rej_en = _summarize_rejections(opt.buyer_evaluations, _REJECTION_LABELS_EN)
        rej_bn = _summarize_rejections(opt.buyer_evaluations, _REJECTION_LABELS_BN)
        rej_hi = _summarize_rejections(opt.buyer_evaluations, _REJECTION_LABELS_HI)

        reason_en = "; ".join(rej_en) if rej_en else "no eligible matching buyers available"
        reason_bn = "; ".join(rej_bn) if rej_bn else "উপযুক্ত কোনো সক্রিয় ক্রেতা পাওয়া যায়নি"
        reason_hi = "; ".join(rej_hi) if rej_hi else "कोई उपयुक्त सक्रिय खरीदार उपलब्ध नहीं है"

        explanation_en = (
            f"No feasible recovery plan beats the Rs {baseline_fb} fallback baseline "
            f"({unalloc} kg of {flower_en} at Rs {v_fb}/kg fallback, farmer floor Rs {p_min}/kg). "
            f"Why infeasible: {reason_en}. "
            f"Confirmed revenue: Rs {confirmed_inr}; projected standing revenue: Rs 0.00; "
            f"unconfirmed external offers: Rs 0.00."
        )
        explanation_bn = (
            f"{unalloc} কেজি {flower_bn}-এর জন্য কোনো লাভজনক পুনরুদ্ধার পরিকল্পনা বিকল্প আয়ের "
            f"(₹{baseline_fb}, প্রতি কেজি ₹{v_fb} বিকল্প দর; ন্যূনতম দাম ₹{p_min}/কেজি) চেয়ে বেশি নিট লাভ দেয় না। "
            f"অসম্ভব হওয়ার কারণ: {reason_bn}। "
            f"নিশ্চিত আয়: ₹{confirmed_inr}; অনুমোদন-অপেক্ষমাণ স্থায়ী ক্রেতা আয়: ₹0.00; "
            f"বাহ্যিক অনিশ্চিত অফার: ₹0.00।"
        )
        explanation_hi = (
            f"{unalloc} किलो {flower_hi} के लिए कोई भी लाभकारी रिकवरी योजना वैकल्पिक आधार आय "
            f"(₹{baseline_fb}, ₹{v_fb}/किलो विकल्प पर; न्यूनतम सीमा ₹{p_min}/किलो) से अधिक शुद्ध आय नहीं देती। "
            f"असंभव होने का कारण: {reason_hi}। "
            f"पुष्ट आय: ₹{confirmed_inr}; अनुमोदन-लंबित स्थायी आय: ₹0.00; "
            f"अपुष्ट बाहरी ऑफ़र: ₹0.00।"
        )
        return LocalizedExplanations(
            explanation_en=explanation_en,
            explanation_bn=explanation_bn,
            explanation_hi=explanation_hi,
        )

    legs_en: list[str] = []
    legs_bn: list[str] = []
    legs_hi: list[str] = []
    for a in opt.allocations:
        q_s = _fmt_kg(a.quantity_kg)
        p_s = _fmt_inr(a.price_per_kg)
        c_s = _fmt_inr(a.variable_cost_per_kg)
        f_s = _fmt_inr(a.fixed_trip_cost)
        net_s = _fmt_inr(a.net_inr)
        gain_s = _fmt_inr(a.gain_over_fallback_inr)

        is_standing = a.buyer_type == BuyerType.STANDING_PLATFORM
        tag_en = "standing" if is_standing else "external"
        tag_bn = "স্থায়ী ক্রেতা" if is_standing else "বাহ্যিক যোগাযোগ"
        tag_hi = "स्थायी खरीदार" if is_standing else "बाहरी संपर्क"

        legs_en.append(
            f"{a.buyer_name} ({tag_en}): {q_s} kg x (Rs {p_s} - Rs {c_s}) - Rs {f_s} trip = Rs {net_s} net (+Rs {gain_s} vs fallback)"
        )
        legs_bn.append(
            f"{a.buyer_name} ({tag_bn}): {q_s} কেজি x (₹{p_s} - ₹{c_s}) - ₹{f_s} ভাড়া = ₹{net_s} নিট (বিকল্পের চেয়ে +₹{gain_s})"
        )
        legs_hi.append(
            f"{a.buyer_name} ({tag_hi}): {q_s} किलो x (₹{p_s} - ₹{c_s}) - ₹{f_s} भाड़ा = ₹{net_s} शुद्ध (विकल्प से +₹{gain_s})"
        )

    why_en_parts: list[str] = [
        f"Selected subset maximizes exact total net minus fixed trip costs (+Rs {gain} over Rs {baseline_fb} fallback)"
    ]
    why_bn_parts: list[str] = [
        f"নির্বাচিত ভাগ নির্দিষ্ট পরিবহণ খরচ বাদে বিকল্প আয়ের (₹{baseline_fb}) চেয়ে মোট +₹{gain} বেশি নিট আয় দেয়"
    ]
    why_hi_parts: list[str] = [
        f"चयनित विभाजन निश्चित परिवहन खर्च घटाने के बाद वैकल्पिक आय (₹{baseline_fb}) से कुल +₹{gain} अधिक शुद्ध लाभ देता है"
    ]

    if outcompeted:
        out_names = ", ".join(ev.buyer_name for ev in outcompeted[:3])
        why_en_parts.append(f"outcompeted {len(outcompeted)} alternative buyer(s) ({out_names})")
        why_bn_parts.append(f"{len(outcompeted)}টি বিকল্প ক্রেতার ({out_names}) চেয়ে নিট লাভ বেশি")
        why_hi_parts.append(f"{len(outcompeted)} वैकल्पिक खरीदारों ({out_names}) से अधिक शुद्ध लाभ")

    rej_en = _summarize_rejections(opt.buyer_evaluations, _REJECTION_LABELS_EN, limit=2)
    rej_bn = _summarize_rejections(opt.buyer_evaluations, _REJECTION_LABELS_BN, limit=2)
    rej_hi = _summarize_rejections(opt.buyer_evaluations, _REJECTION_LABELS_HI, limit=2)
    if rej_en:
        why_en_parts.append(f"filtered ineligible: {'; '.join(rej_en)}")
        why_bn_parts.append(f"অযোগ্য ক্রেতা বাদ: {'; '.join(rej_bn)}")
        why_hi_parts.append(f"अयोग्य खरीदार हटाए: {'; '.join(rej_hi)}")

    explanation_en = (
        f"Proposed split across {len(opt.allocations)} destination(s) for {alloc_kg}/{unalloc} kg of {flower_en}: "
        f"total settled net Rs {total_net} (gain +Rs {gain} over Rs {baseline_fb} fallback). "
        f"Plan legs: {'; '.join(legs_en)}. "
        f"Why this wins: {'; '.join(why_en_parts)}. "
        f"Projected standing demand (pending approval, {proj_standing_kg} kg): Rs {proj_standing_inr}; "
        f"unconfirmed external offers (pending WhatsApp reply, {ext_pending_kg} kg): Rs {ext_pending_inr}; "
        f"residual fallback ({rem_kg} kg): Rs {fb_rem_inr}; "
        f"confirmed revenue prior to approval: Rs {confirmed_inr}."
    )

    explanation_bn = (
        f"{unalloc} কেজি {flower_bn}-এর মধ্যে {alloc_kg} কেজি {len(opt.allocations)}টি গন্তব্যে ভাগ করার প্রস্তাব: "
        f"মোট নিট আয় ₹{total_net} (₹{baseline_fb} বিকল্পের চেয়ে +₹{gain} লাভ)। "
        f"বণ্টন: {'; '.join(legs_bn)}। "
        f"কেন এই পরিকল্পনা সেরা: {'; '.join(why_bn_parts)}। "
        f"সম্ভাব্য স্থায়ী চাহিদা আয় (অনুমোদন-সাপেক্ষ, {proj_standing_kg} কেজি): ₹{proj_standing_inr}; "
        f"অনিশ্চিত বাহ্যিক অফার (হোয়াটসঅ্যাপ উত্তরের অপেক্ষায়, {ext_pending_kg} কেজি): ₹{ext_pending_inr}; "
        f"অবশিষ্ট বিকল্প ({rem_kg} কেজি): ₹{fb_rem_inr}; "
        f"অনুমোদনের আগে নিশ্চিত আয়: ₹{confirmed_inr}।"
    )

    explanation_hi = (
        f"{unalloc} किलो {flower_hi} में से {alloc_kg} किलो {len(opt.allocations)} खरीदारों में बांटने का प्रस्ताव: "
        f"कुल शुद्ध आय ₹{total_net} (₹{baseline_fb} विकल्प से +₹{gain} अधिक)। "
        f"विवरण: {'; '.join(legs_hi)}। "
        f"यह योजना क्यों बेहतर है: {'; '.join(why_hi_parts)}। "
        f"अनुमानित स्थायी मांग आय (अनुमोदन-लंबित, {proj_standing_kg} किलो): ₹{proj_standing_inr}; "
        f"अपुष्ट बाहरी ऑफ़र (व्हाट्सऐप उत्तर प्रतीक्षित, {ext_pending_kg} किलो): ₹{ext_pending_inr}; "
        f"शेष विकल्प ({rem_kg} किलो): ₹{fb_rem_inr}; "
        f"अनुमोदन से पहले पुष्ट आय: ₹{confirmed_inr}।"
    )

    return LocalizedExplanations(
        explanation_en=explanation_en,
        explanation_bn=explanation_bn,
        explanation_hi=explanation_hi,
    )


def build_solver_limit_explanations(
    *,
    unallocated_kg: Decimal,
    fallback_net_inr: Decimal,
    detail: str,
) -> LocalizedExplanations:
    """Deterministic trilingual explanation when solver pool exceeds exact candidate limit."""
    q_s = _fmt_kg(unallocated_kg)
    fb_s = _fmt_inr(fallback_net_inr)
    return LocalizedExplanations(
        explanation_en=(
            f"Automatic recovery skipped because candidate pool exceeded exact solver limit: {detail}. "
            f"Fallback baseline ({q_s} kg): Rs {fb_s}; confirmed revenue: Rs 0.00."
        ),
        explanation_bn=(
            f"যোগ্য ক্রেতার সংখ্যা নির্ধারিত সীমা ছাড়িয়ে যাওয়ায় স্বয়ংক্রিয় পুনরুদ্ধার স্থগিত করা হয়েছে। "
            f"বিকল্প আয় ({q_s} কেজি): ₹{fb_s}; নিশ্চিত আয়: ₹0.00।"
        ),
        explanation_hi=(
            f"पात्र खरीदारों की संख्या निर्धारित सीमा से अधिक होने के कारण स्वचालित रिकवरी रोकी गई। "
            f"वैकल्पिक आधार आय ({q_s} किलो): ₹{fb_s}; पुष्ट आय: ₹0.00।"
        ),
    )


def _clean_spoken_dec(value: Decimal) -> str:
    txt = format(value, "f")
    if "." in txt:
        txt = txt.rstrip("0").rstrip(".")
    return txt


def build_spoken_explanation_for_proposal(
    proposal: RecoveryProposal,
    *,
    language: str = "bn-IN",
) -> str:
    """Build a concise, Slow-3G-friendly exact-Decimal spoken summary from a `RecoveryProposal`."""
    allocs = proposal.allocations_json if isinstance(proposal.allocations_json, list) else []
    standing_net = Decimal("0.00")
    external_net = Decimal("0.00")
    alloc_kg = Decimal("0.000")
    for item in allocs:
        if not isinstance(item, dict):
            continue
        q_i = Decimal(str(item.get("q_i", "0.000")))
        net_i = Decimal(str(item.get("net_inr", "0.00")))
        alloc_kg += q_i
        if item.get("buyer_type") == BuyerType.STANDING_PLATFORM.value:
            standing_net += net_i
        else:
            external_net += net_i

    total_s = _clean_spoken_dec(proposal.total_net_inr)
    alloc_s = _clean_spoken_dec(alloc_kg)
    unalloc_s = _clean_spoken_dec(proposal.unallocated_kg)
    fb_s = _clean_spoken_dec(proposal.fallback_net_inr)
    standing_s = _clean_spoken_dec(standing_net)
    ext_s = _clean_spoken_dec(external_net)

    is_hi = language == "hi-IN"
    if proposal.status == RecoveryProposalStatus.NO_FEASIBLE_RECOVERY.value or not allocs:
        if is_hi:
            return (
                f"{unalloc_s} किलो फूल के लिए कोई लाभकारी खरीदार योजना नहीं मिली। "
                f"वैकल्पिक आधार आय {total_s} रुपये है, और पुष्ट आय 0 रुपये है।"
            )
        return (
            f"{unalloc_s} কেজি ফুলের জন্য কোনো লাভজনক ক্রেতা পরিকল্পনা মেলেনি। "
            f"বিকল্প আয় {total_s} টাকা, আর নিশ্চিত আয় 0 টাকা।"
        )

    is_approved = proposal.status == RecoveryProposalStatus.APPROVED_EXECUTED.value
    if is_hi:
        conf_phrase = (
            f"स्थायी आय {standing_s} रुपये पुष्ट हुई"
            if is_approved
            else f"अनुमोदन से पहले पुष्ट आय 0 रुपये है, और संभावित स्थायी आय {standing_s} रुपये है"
        )
        ext_phrase = (
            f", बाहरी अपुष्ट ऑफ़र {ext_s} रुपये हैं" if external_net > Decimal("0") else ""
        )
        return (
            f"{unalloc_s} में से {alloc_s} किलो {len(allocs)} खरीदारों में बांटने पर कुल शुद्ध आय {total_s} रुपये है, "
            f"शेष विकल्प {fb_s} रुपये। {conf_phrase}{ext_phrase}।"
        )

    conf_phrase_bn = (
        f"স্থায়ী আয় {standing_s} টাকা নিশ্চিত হয়েছে"
        if is_approved
        else f"অনুমোদনের আগে নিশ্চিত আয় 0 টাকা, আর সম্ভাব্য স্থায়ী আয় {standing_s} টাকা"
    )
    ext_phrase_bn = (
        f", আর বাহ্যিক অনিশ্চিত অফার {ext_s} টাকা" if external_net > Decimal("0") else ""
    )
    return (
        f"{unalloc_s} কেজির মধ্যে {alloc_s} কেজি {len(allocs)}টি গন্তব্যে দিলে মোট নিট আয় {total_s} টাকা, "
        f"বাকি বিকল্প {fb_s} টাকা। {conf_phrase_bn}{ext_phrase_bn}।"
    )
