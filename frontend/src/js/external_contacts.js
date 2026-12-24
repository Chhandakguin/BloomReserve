/**
 * Farmer-only external local buyer contacts (BR04) and WhatsApp offer sharing (BR08 / P3-15).
 *
 * Security & Accounting Boundary:
 * - External contacts ALWAYS use `buyer_type = "external_farmer_contact"` and
 *   `auto_match_authorized = false`.
 * - Sharing a WhatsApp message NEVER creates confirmed revenue, simulates buyer acceptance,
 *   or alters platform order status.
 */
import { fmtInr, fmtKg, hasMaxDecimals, isDecimalNonNegative, isDecimalPositive, localDatetimeToIso } from "./format.js";
import { tFlower } from "./i18n.js";
import { getAllocationFields } from "./recovery.js";

/**
 * Normalize a phone number to international digits suitable for wa.me links.
 * 10-digit Indian mobile numbers (starting with 6-9) are prefixed with 91.
 */
export function normalizeWhatsAppPhone(raw) {
  const digits = String(raw || "").replace(/[^\d]/g, "");
  if (digits.length === 10 && /^[6-9]\d{9}$/.test(digits)) {
    return { valid: true, digits: `91${digits}`, display: `+91 ${digits}` };
  }
  if (digits.length === 12 && /^91[6-9]\d{9}$/.test(digits)) {
    return { valid: true, digits, display: `+${digits.slice(0, 2)} ${digits.slice(2)}` };
  }
  if (digits.length >= 10 && digits.length <= 15) {
    return { valid: true, digits, display: `+${digits}` };
  }
  return { valid: false, digits: "", display: "" };
}

/**
 * Validate and construct a frozen-contract `BuyerCreateRequest` payload for an external contact.
 */
export function buildExternalContactPayload(input) {
  const fieldErrors = {};

  const name = String(input.name || "").trim();
  if (!name) fieldErrors.name = "contactErrNameRequired";

  const phoneNorm = normalizeWhatsAppPhone(input.phone);
  if (!phoneNorm.valid) fieldErrors.phone = "contactErrPhoneInvalid";

  const flowerType = String(input.flower_type || "").trim();
  if (!["marigold", "rose", "tuberose", "jasmine", "other"].includes(flowerType)) {
    fieldErrors.flower_type = "contactErrFlowerInvalid";
  }

  const maxCap = String(input.max_capacity_kg || "").trim();
  if (!isDecimalPositive(maxCap) || !hasMaxDecimals(maxCap, 3)) {
    fieldErrors.max_capacity_kg = "contactErrCapInvalid";
  }

  const price = String(input.price_per_kg || "").trim();
  if (!isDecimalNonNegative(price) || !hasMaxDecimals(price, 2)) {
    fieldErrors.price_per_kg = "contactErrPriceInvalid";
  }

  const varCost = String(input.variable_cost_per_kg ?? "0.00").trim() || "0.00";
  if (!isDecimalNonNegative(varCost) || !hasMaxDecimals(varCost, 2)) {
    fieldErrors.variable_cost_per_kg = "contactErrVarCostInvalid";
  }

  const fixedCost = String(input.fixed_trip_cost ?? "0.00").trim() || "0.00";
  if (!isDecimalNonNegative(fixedCost) || !hasMaxDecimals(fixedCost, 2)) {
    fieldErrors.fixed_trip_cost = "contactErrFixedCostInvalid";
  }

  const deadlineIso = localDatetimeToIso(input.deadline_at);
  const expiresIso = localDatetimeToIso(input.expires_at);
  const nowMs = Date.now();
  if (!deadlineIso || Date.parse(deadlineIso) <= nowMs) {
    fieldErrors.deadline_at = "contactErrDatesInvalid";
  }
  if (!expiresIso || Date.parse(expiresIso) <= nowMs) {
    fieldErrors.expires_at = "contactErrDatesInvalid";
  }

  const errorEntries = Object.entries(fieldErrors);
  if (errorEntries.length > 0) {
    const [firstField, firstErrorKey] = errorEntries[0];
    return {
      ok: false,
      errorKey: firstErrorKey,
      field: firstField,
      fieldErrors,
    };
  }

  return {
    ok: true,
    payload: {
      name,
      buyer_type: "external_farmer_contact",
      phone: `+${phoneNorm.digits}`,
      flower_type: flowerType,
      price_per_kg: price,
      variable_cost_per_kg: varCost,
      fixed_trip_cost: fixedCost,
      max_capacity_kg: maxCap,
      deadline_at: deadlineIso,
      expires_at: expiresIso,
      auto_match_authorized: false,
      is_active: true,
    },
  };
}

/**
 * Construct a localized, URL-encoded WhatsApp `wa.me` share link from an authoritative
 * server allocation for an external farmer contact.
 *
 * Truthfulness invariant (P3-15): Never claims freshness, guaranteed quality, or a confirmed sale.
 */
function stripTrailingZeroDecimals(decimalStr) {
  const s = String(decimalStr || "").trim();
  if (!s.includes(".")) return s;
  return s.replace(/\.?0+$/, "");
}

export function buildWhatsAppOfferLink({ buyer, allocation, lot, lang = "bn" }) {
  if (!buyer || !allocation) return null;
  const phoneNorm = normalizeWhatsAppPhone(buyer.phone);
  if (!phoneNorm.valid) return null;

  const fields = getAllocationFields(allocation);
  if (fields.quantityKg === null || fields.unitPriceInr === null) return null;

  const flowerCode = (lot && lot.flower_type) || buyer.flower_type || "other";
  const flowerName = tFlower(lang, flowerCode);
  const district = (lot && lot.district) || "—";
  const qtyText = fmtKg(fields.quantityKg);
  const qtyNum = stripTrailingZeroDecimals(fields.quantityKg);
  const priceText = fmtInr(fields.unitPriceInr);
  const priceNum = Number(fields.unitPriceInr).toFixed(2);

  let text;
  if (lang === "en") {
    text = `I have ${qtyText} of ${flowerName} available in ${district} at ${priceText}/kg. Please confirm if you are interested. (Awaiting buyer confirmation)`;
  } else if (lang === "hi") {
    text = `${district} में मेरे पास ${qtyNum} किलो ${flowerName} उपलब्ध हैं। कीमत ${priceText} प्रति किलो है। खरीदने में रुचि हो तो कृपया बताएं। (खरीदार की पुष्टि बाकी)`;
  } else {
    text = `${district}-এ আমার কাছে ${qtyNum} কেজি ${flowerName} রয়েছে। প্রতি কেজির দাম ${priceNum} টাকা। কিনতে আগ্রহী হলে অনুগ্রহ করে জানান। (ক্রেতার সম্মতির অপেক্ষায়)`;
  }

  return {
    phone: phoneNorm.digits,
    text,
    url: `https://wa.me/${phoneNorm.digits}?text=${encodeURIComponent(text)}`,
  };
}
