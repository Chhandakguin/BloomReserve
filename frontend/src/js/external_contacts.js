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
  const name = String(input.name || "").trim();
  if (!name) return { ok: false, error: "Contact name is required." };

  const phoneNorm = normalizeWhatsAppPhone(input.phone);
  if (!phoneNorm.valid) {
    return { ok: false, error: "Enter a valid 10-digit mobile number (or include country code)." };
  }

  const flowerType = String(input.flower_type || "").trim();
  if (!["marigold", "rose", "tuberose", "jasmine", "other"].includes(flowerType)) {
    return { ok: false, error: "Select a valid flower type." };
  }

  const maxCap = String(input.max_capacity_kg || "").trim();
  if (!isDecimalPositive(maxCap) || !hasMaxDecimals(maxCap, 3)) {
    return { ok: false, error: "Capacity must be greater than 0 kg (up to 3 decimals)." };
  }

  const price = String(input.price_per_kg || "").trim();
  if (!isDecimalNonNegative(price) || !hasMaxDecimals(price, 2)) {
    return { ok: false, error: "Offer price must be ₹0 or more (up to 2 decimals)." };
  }

  const varCost = String(input.variable_cost_per_kg ?? "0.00").trim() || "0.00";
  if (!isDecimalNonNegative(varCost) || !hasMaxDecimals(varCost, 2)) {
    return { ok: false, error: "Variable cost must be ₹0 or more (up to 2 decimals)." };
  }

  const fixedCost = String(input.fixed_trip_cost ?? "0.00").trim() || "0.00";
  if (!isDecimalNonNegative(fixedCost) || !hasMaxDecimals(fixedCost, 2)) {
    return { ok: false, error: "Fixed trip cost must be ₹0 or more (up to 2 decimals)." };
  }

  const deadlineIso = localDatetimeToIso(input.deadline_at);
  const expiresIso = localDatetimeToIso(input.expires_at);
  const nowMs = Date.now();
  if (!deadlineIso || !expiresIso || Date.parse(deadlineIso) <= nowMs || Date.parse(expiresIso) <= nowMs) {
    return { ok: false, error: "Delivery deadline and offer expiry must be valid future times." };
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
 */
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
  const priceText = fmtInr(fields.unitPriceInr);
  const buyerName = fields.buyerName || buyer.name || "";

  let text;
  if (lang === "en") {
    text = `Hello ${buyerName}, I have ${qtyText} of fresh ${flowerName} available for collection in ${district} at ${priceText}/kg. Please reply to confirm if you can take this lot. (Awaiting buyer confirmation)`;
  } else if (lang === "hi") {
    text = `नमस्ते ${buyerName}, ${district} में ${qtyText} ताज़ा ${flowerName} ${priceText}/किग्रा की दर से उपलब्ध है। कृपया पुष्टि करें कि क्या आप यह खेप ले सकते हैं। (खरीदार की पुष्टि बाकी)`;
  } else {
    text = `নমস্কার ${buyerName}, ${district} এলাকা থেকে ${qtyText} তাজা ${flowerName} প্রতি কেজি ${priceText} দরে সংগ্রহের জন্য উপলব্ধ আছে। অনুগ্রহ করে জানাবেন আপনি এটি নিতে পারবেন কি না। (ক্রেতার সম্মতির অপেক্ষায়)`;
  }

  return {
    phone: phoneNorm.digits,
    text,
    url: `https://wa.me/${phoneNorm.digits}?text=${encodeURIComponent(text)}`,
  };
}
