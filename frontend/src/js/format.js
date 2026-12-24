/**
 * Shared formatting, safe HTML escaping, and exact Decimal display helpers.
 * Never performs financial optimization or floating-point recalculation.
 */

export function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** Format a server-supplied Decimal string as INR without rounding or re-deriving math. */
export function fmtInr(raw) {
  if (raw === null || raw === undefined || raw === "") return "₹0.00";
  const str = String(raw).trim();
  const neg = str.startsWith("-");
  const unsigned = neg ? str.slice(1) : str;
  const [intPartRaw, fracPartRaw = "00"] = unsigned.split(".");
  const intPart = intPartRaw.replace(/[^0-9]/g, "") || "0";
  const fracPart = (fracPartRaw.replace(/[^0-9]/g, "") + "00").slice(0, 2);
  // Indian numbering system grouping (e.g., 1,23,456.00)
  let grouped = intPart;
  if (intPart.length > 3) {
    const last3 = intPart.slice(-3);
    const rest = intPart.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",");
    grouped = `${rest},${last3}`;
  }
  return `${neg ? "- " : ""}₹${grouped}.${fracPart}`;
}

/** Format a server-supplied kg Decimal string cleanly (trim trailing zeros if whole). */
export function fmtKg(raw) {
  if (raw === null || raw === undefined || raw === "") return "0 kg";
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
