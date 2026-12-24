/**
 * Pure buyer-order eligibility, quantity-limit validation, structured 409 conflict
 * formatting, and unambiguous order-to-harvest identity helpers (P3-06, P3-10).
 *
 * Security boundary: Never reconstructs or exposes private farmer reserve/fallback pricing.
 */
import { fmtKg, hasMaxDecimals, isDecimalPositive } from "./format.js";
import { tFlower } from "./i18n.js";

/**
 * Parse a decimal kg string/number into exact integer milli-kg (1/1000 kg) without float drift.
 * Returns null if invalid or negative.
 */
export function parseDecimalToMilli(raw) {
  if (raw === null || raw === undefined || typeof raw === "boolean") return null;
  const s = String(raw).trim();
  if (!/^\d+(?:\.\d{1,3})?$/.test(s)) return null;
  const [whole, frac = ""] = s.split(".");
  const padded = (frac + "000").slice(0, 3);
  const val = Number(whole) * 1000 + Number(padded);
  return Number.isSafeInteger(val) ? val : null;
}

export function formatMilliKg(milli) {
  if (!Number.isFinite(milli) || milli <= 0) return "0";
  const whole = Math.floor(milli / 1000);
  const frac = milli % 1000;
  if (frac === 0) return String(whole);
  return `${whole}.${String(frac).padStart(3, "0").replace(/0+$/, "")}`;
}

/**
 * Authoritative client-side buyer eligibility filter (P3-06):
 * requires standing_platform, active, matching flower, positive remaining capacity,
 * and valid future expires_at and deadline_at timestamps.
 */
export function isBuyerEligibleForLot(buyer, lot, nowMs = Date.now()) {
  if (!buyer || !lot) return false;
  if (buyer.buyer_type !== "standing_platform") return false;
  if (!buyer.is_active) return false;
  if (buyer.flower_type !== lot.flower_type) return false;
  const remMilli = parseDecimalToMilli(buyer.remaining_capacity_kg);
  if (remMilli === null || remMilli <= 0) return false;
  const expMs = buyer.expires_at ? Date.parse(buyer.expires_at) : NaN;
  const dlMs = buyer.deadline_at ? Date.parse(buyer.deadline_at) : NaN;
  if (!Number.isFinite(expMs) || expMs <= nowMs) return false;
  if (!Number.isFinite(dlMs) || dlMs <= nowMs) return false;
  return true;
}

export function getEligibleBuyersForLot(buyers, lot, nowMs = Date.now()) {
  return (Array.isArray(buyers) ? buyers : []).filter((b) => isBuyerEligibleForLot(b, lot, nowMs));
}

/**
 * Compute max order quantity = min(availableHarvestQuantity, remainingBuyerCapacity)
 * and initial default quantity = min(40, maxQty).
 */
export function computeOrderLimits(lot, buyer) {
  const availMilli = parseDecimalToMilli(lot && lot.available_kg) ?? 0;
  const capMilli = parseDecimalToMilli(buyer && buyer.remaining_capacity_kg) ?? 0;
  const maxMilli = Math.max(0, Math.min(availMilli, capMilli));
  const defaultMilli = Math.min(40000, maxMilli);
  return {
    maxMilli,
    maxStr: formatMilliKg(maxMilli),
    defaultStr: formatMilliKg(defaultMilli),
  };
}

/**
 * Validate an entered order quantity against maxMilli without silently mutating user input.
 */
export function validateOrderQuantity(rawQty, maxMilli, dict) {
  const s = String(rawQty ?? "").trim();
  const maxStr = formatMilliKg(maxMilli);
  if (maxMilli <= 0) {
    return { valid: false, error: dict.orderNoCapacity };
  }
  if (!isDecimalPositive(s) || !hasMaxDecimals(s, 3)) {
    return {
      valid: false,
      error: dict.orderQtyInvalid(maxStr),
    };
  }
  const qtyMilli = parseDecimalToMilli(s);
  if (qtyMilli === null || qtyMilli <= 0 || qtyMilli > maxMilli) {
    return {
      valid: false,
      error: dict.orderQtyExceedsMax(maxStr),
    };
  }
  return { valid: true, error: null };
}

/**
 * Map structured backend 409 ConflictOperationError `{ message, reasons }` into distinct,
 * actionable localized messages while strictly preserving private farmer pricing.
 */
export function formatStructuredOrderConflict(err, dict) {
  const rawDetail = err && err.detail;
  const reasons =
    rawDetail && typeof rawDetail === "object" && Array.isArray(rawDetail.reasons)
      ? rawDetail.reasons
      : [];

  const reasonMap = {
    insufficient_buyer_capacity: dict.conflictInsufficientCapacity,
    insufficient_available_inventory: dict.conflictInsufficientInventory,
    buyer_demand_expired: dict.conflictDemandExpired,
    buyer_deadline_passed: dict.conflictDeadlinePassed,
    buyer_inactive: dict.conflictBuyerInactive,
    lot_version_mismatch: dict.conflictStaleLotVersion,
    buyer_version_mismatch: dict.conflictStaleBuyerVersion,
    below_min_acceptable_price: dict.conflictCommercialConstraint,
    order_not_profitable_over_fallback: dict.conflictCommercialConstraint,
    flower_type_mismatch: dict.conflictFlowerMismatch,
  };

  const mapped = [];
  for (const r of reasons) {
    const msg = reasonMap[r];
    if (msg && !mapped.includes(msg)) mapped.push(msg);
  }
  if (mapped.length > 0) {
    return mapped.join(" ");
  }
  if (rawDetail && typeof rawDetail === "object" && typeof rawDetail.message === "string" && rawDetail.message.trim()) {
    return rawDetail.message.trim();
  }
  if (typeof rawDetail === "string" && rawDetail.trim()) {
    return rawDetail.trim();
  }
  return (err && err.message) || dict.conflictGenericOrder;
}

/**
 * Join an order strictly by `order.harvest_lot_id` (never list position) to build
 * unambiguous role-authorized harvest identity for cards and cancellation confirmation (P3-10).
 */
export function formatOrderHarvestIdentity(order, lotsById, lang) {
  const lotId = order && order.harvest_lot_id ? String(order.harvest_lot_id) : "";
  const orderId = order && order.id ? String(order.id) : "";
  const lot = lotId && lotsById && Object.prototype.hasOwnProperty.call(lotsById, lotId) ? lotsById[lotId] : null;
  const shortLotRef = lotId ? `#${lotId.slice(0, 8)}` : "#unknown";
  const shortOrderRef = orderId ? `#${orderId.slice(0, 8)}` : "#unknown";
  const flowerLabel = lot && lot.flower_type ? tFlower(lang, lot.flower_type) : "—";
  const district = lot && lot.district ? String(lot.district) : "—";
  const qtyText = order && order.quantity_kg !== undefined ? fmtKg(order.quantity_kg) : "—";
  return {
    lotId,
    fullLotId: lotId || "unknown",
    orderId,
    fullOrderId: orderId || "unknown",
    shortLotRef,
    shortOrderRef,
    flowerLabel,
    district,
    qtyText,
    summary: `${flowerLabel} • ${district} • Lot ${shortLotRef}`,
    confirmTarget: `${qtyText} — ${flowerLabel} (${district}, Lot ${shortLotRef})`,
  };
}
