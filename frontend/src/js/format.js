/**
 * Shared formatting, safe HTML escaping, and exact Decimal display helpers.
 * Never performs financial optimization or floating-point recalculation.
 */

import { isValidDecimalString } from "./recovery.js";

export function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** Format a server-supplied Decimal string as INR without rounding or coercing missing values to zero. */
export function fmtInr(raw) {
  if (!isValidDecimalString(raw)) return "—";
  const str = String(raw).trim();
  const neg = str.startsWith("-");
  const unsigned = neg ? str.slice(1) : str;
  const [intPartRaw, fracPartRaw = "00"] = unsigned.split(".");
  const intPart = intPartRaw || "0";
  const fracPart = (fracPartRaw + "00").slice(0, 2);
  // Indian numbering system grouping (e.g., 1,23,456.00)
  let grouped = intPart;
  if (intPart.length > 3) {
    const last3 = intPart.slice(-3);
    const rest = intPart.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",");
    grouped = `${rest},${last3}`;
  }
  return `${neg ? "- " : ""}₹${grouped}.${fracPart}`;
}

/** Format a server-supplied kg Decimal string cleanly without coercing missing values to zero. */
export function fmtKg(raw) {
  if (!isValidDecimalString(raw)) return "—";
  const str = String(raw).trim();
  if (!str.includes(".")) return `${str} kg`;
  const trimmed = str.replace(/0+$/, "").replace(/\.$/, "");
  return `${trimmed || "0"} kg`;
}

export function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString(undefined, {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function toLocalDatetimeInputValue(dateObj) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${dateObj.getFullYear()}-${pad(dateObj.getMonth() + 1)}-${pad(dateObj.getDate())}T${pad(
    dateObj.getHours()
  )}:${pad(dateObj.getMinutes())}`;
}

export function localDatetimeToIso(val) {
  if (!val) return null;
  const d = new Date(val);
  if (Number.isNaN(d.getTime())) return null;
  return d.toISOString();
}

export function flowerImage(flowerType) {
  return flowerType === "tuberose" || flowerType === "jasmine"
    ? "./assets/flowers-alt.webp"
    : "./assets/marigold.webp";
}

export function riskBadgeClass(risk) {
  if (risk === "lower_risk") {
    return "bg-risk-low-container text-on-risk-low-container border border-risk-low";
  }
  if (risk === "elevated_risk") {
    return "bg-risk-high-container text-on-risk-high-container border border-risk-high";
  }
  return "bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain";
}

export function orderBadgeClass(status) {
  if (status === "platform_verified_confirmed" || status === "farmer_reported_external_accepted") {
    return "bg-risk-low-container text-on-risk-low-container border border-risk-low";
  }
  if (status === "cancelled") {
    return "bg-risk-high-container text-on-risk-high-container border border-risk-high";
  }
  return "bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain";
}

export function proposalBadgeClass(status) {
  if (status === "approved_executed") {
    return "bg-risk-low-container text-on-risk-low-container border border-risk-low";
  }
  if (status === "no_feasible_recovery" || status === "rejected_by_farmer") {
    return "bg-risk-high-container text-on-risk-high-container border border-risk-high";
  }
  return "bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain";
}

export function isDecimalPositive(raw) {
  const n = Number(raw);
  return Number.isFinite(n) && n > 0;
}

export function isDecimalNonNegative(raw) {
  const n = Number(raw);
  return Number.isFinite(n) && n >= 0;
}

/** Check decimal places without converting to floating point. */
export function hasMaxDecimals(raw, maxDecimals) {
  const s = String(raw ?? "").trim();
  if (!/^\d+(?:\.\d+)?$/.test(s)) return false;
  const parts = s.split(".");
  return parts.length < 2 || parts[1].length <= maxDecimals;
}

/** Exact integer scaling helpers (zero IEEE-754 rounding drift). */
export function decimalToScaledBigInt(raw, scaleDigits) {
  if (!isValidDecimalString(raw)) return null;
  const s = String(raw).trim();
  const neg = s.startsWith("-");
  const unsigned = neg ? s.slice(1) : s;
  const [intPart = "0", fracPart = ""] = unsigned.split(".");
  const padded = (fracPart + "0".repeat(scaleDigits)).slice(0, scaleDigits);
  const val = BigInt(intPart || "0") * 10n ** BigInt(scaleDigits) + BigInt(padded || "0");
  return neg ? -val : val;
}

export function formatScaledBigInt(val, scaleDigits) {
  const neg = val < 0n;
  const abs = neg ? -val : val;
  const divisor = 10n ** BigInt(scaleDigits);
  const intPart = abs / divisor;
  const fracPart = String(abs % divisor).padStart(scaleDigits, "0");
  return `${neg ? "-" : ""}${intPart}.${fracPart}`;
}

export function sumKgDecimals(...values) {
  let total = 0n;
  let seen = false;
  for (const v of values) {
    const milli = decimalToScaledBigInt(v, 3);
    if (milli !== null) {
      total += milli;
      seen = true;
    }
  }
  return seen ? formatScaledBigInt(total, 3) : null;
}

/**
 * Compute exact gross confirmed platform order value (quantity_kg * unit_price)
 * for a given harvest lot using BigInt scaled arithmetic (half-up to paise).
 * Never implies payment has been received.
 */
export function computeGrossOrderValueInr(orders, lotId) {
  if (!Array.isArray(orders) || !lotId) return "0.00";
  let totalMilliPaise = 0n;
  for (const o of orders) {
    if (!o || o.status !== "platform_verified_confirmed") continue;
    if (String(o.harvest_lot_id) !== String(lotId)) continue;
    const qMilli = decimalToScaledBigInt(o.quantity_kg, 3);
    const pPaise = decimalToScaledBigInt(o.unit_price, 2);
    if (qMilli !== null && pPaise !== null && qMilli > 0n && pPaise >= 0n) {
      totalMilliPaise += qMilli * pPaise;
    }
  }
  const roundedPaise = (totalMilliPaise + 500n) / 1000n;
  return formatScaledBigInt(roundedPaise, 2);
}
