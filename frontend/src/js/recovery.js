/**
 * Pure recovery-proposal binding, expiry, allocation parsing, and status helpers.
 * Zero DOM/network side effects. Shared across app.js, home.js, and explainability.js.
 */

const DECIMAL_RE = /^-?\d+(?:\.\d+)?$/;

export const HISTORICAL_PROPOSAL_STATUSES = new Set([
  "rejected_by_farmer",
  "stale_rejected",
  "no_feasible_recovery",
  "expired",
]);

export function isValidDecimalString(raw) {
  if (raw === null || raw === undefined || typeof raw === "boolean") return false;
  const s = String(raw).trim();
  return s.length > 0 && DECIMAL_RE.test(s);
}

/**
 * Strict binding check (P3-01): proposal must belong to the active farmer session's
 * verified workspace AND the currently selected harvest lot.
 */
export function isProposalBoundToContext(proposal, session, selectedLotId) {
  if (!proposal || typeof proposal !== "object") return false;
  if (!session || typeof session !== "object") return false;
  if (session.role !== "farmer") return false;
  if (!proposal.id || !proposal.workspace_id || !proposal.harvest_lot_id) return false;
  if (!session.workspace_id || !selectedLotId) return false;
  return (
    String(proposal.workspace_id) === String(session.workspace_id) &&
    String(proposal.harvest_lot_id) === String(selectedLotId)
  );
}

export function isHistoricalProposalStatus(status) {
  return HISTORICAL_PROPOSAL_STATUSES.has(status);
}

/**
 * Returns true if an awaiting proposal has passed `expires_at` (or has an unparseable
 * `expires_at` timestamp, failing closed until reconciled with the server).
 */
export function isProposalClientExpired(proposal, nowMs = Date.now()) {
  if (!proposal || proposal.status !== "awaiting_farmer_approval") return false;
  if (!proposal.expires_at) return true;
  const expiresMs = Date.parse(proposal.expires_at);
  if (!Number.isFinite(expiresMs)) return true;
  return nowMs >= expiresMs;
}

/**
 * Determine whether Approve / Reject controls may be enabled for a proposal.
 */
export function isProposalActionable(
  proposal,
  session,
  selectedLotId,
  { needsReconcile = false, refreshing = false, decisionBusy = false, recoveryBusy = false, nowMs = Date.now() } = {}
) {
  if (!isProposalBoundToContext(proposal, session, selectedLotId)) return false;
  if (proposal.status !== "awaiting_farmer_approval") return false;
  if (needsReconcile || refreshing || decisionBusy || recoveryBusy) return false;
  if (isProposalClientExpired(proposal, nowMs)) return false;
  return true;
}

/**
 * Extract canonical allocation fields (`q_i`, `p_i`, `net_inr`) from backend JSON.
 * Never falls back to stale/non-existent keys or coerces missing values to zero.
 */
export function getAllocationFields(alloc) {
  const row = alloc && typeof alloc === "object" ? alloc : {};
  return {
    buyerName: row.buyer_name || row.buyer_id || null,
    buyerType: row.buyer_type || null,
    revenueClassification: row.revenue_classification || null,
    quantityKg: isValidDecimalString(row.q_i) ? String(row.q_i).trim() : null,
    unitPriceInr: isValidDecimalString(row.p_i) ? String(row.p_i).trim() : null,
    netInr: isValidDecimalString(row.net_inr) ? String(row.net_inr).trim() : null,
  };
}

/**
 * Return the i18n label key describing an allocation row based on BOTH
 * authoritative proposal status and buyer/revenue classification (P3-02).
 * Never labels pending demand as confirmed.
 */
export function classifyAllocationLabelKey(alloc, proposalStatus) {
  const row = alloc && typeof alloc === "object" ? alloc : {};
  const isStanding =
    row.buyer_type === "standing_platform" ||
    row.revenue_classification === "projected_standing_unapproved";

  if (isHistoricalProposalStatus(proposalStatus)) {
    return isStanding ? "historicalStandingLabel" : "historicalExternalLabel";
  }
  if (proposalStatus === "approved_executed") {
    return isStanding ? "confirmedPlatform" : "unconfirmedExternal";
  }
  if (proposalStatus === "awaiting_farmer_approval") {
    return isStanding ? "projectedStanding" : "unconfirmedExternal";
  }
  return isStanding ? "historicalStandingLabel" : "historicalExternalLabel";
}

/**
 * Choose authoritative explanation text for a proposal (P3-09).
 * Prefers a TTS-returned authoritative text only when it matches the proposal ID,
 * current reconciled status, and active language; otherwise uses the proposal's own
 * status-aware localized explanation.
 */
export function selectAuthoritativeExplanation(
  proposal,
  lang,
  authoritativeTts = null,
  { allowStatusOverride = false } = {}
) {
  if (!proposal) return null;
  if (
    authoritativeTts &&
    authoritativeTts.proposalId === proposal.id &&
    (authoritativeTts.status === proposal.status || allowStatusOverride) &&
    authoritativeTts.text
  ) {
    const matchesLang =
      (lang === "hi" && authoritativeTts.language === "hi-IN") ||
      (lang !== "en" && lang !== "hi" && authoritativeTts.language === "bn-IN");
    if (matchesLang) return authoritativeTts.text;
  }
  if (lang === "hi") return proposal.explanation_hi || proposal.explanation_en || null;
  if (lang === "en") return proposal.explanation_en || null;
  return proposal.explanation_bn || proposal.explanation_en || null;
}

/**
 * Build a concise, farmer-facing localized summary for `no_feasible_recovery` using ONLY
 * structured optimizer `buyer_evaluations` rejection reasons (never inventing reasons).
 */
export function buildSimpleInfeasibleSummary(proposal, trace, dict) {
  if (!proposal || !dict) return null;
  const evals =
    trace && Array.isArray(trace.buyer_evaluations)
      ? trace.buyer_evaluations
      : proposal.trace && Array.isArray(proposal.trace.buyer_evaluations)
        ? proposal.trace.buyer_evaluations
        : [];
  const reasonMap = dict.infeasibleReasons || {};
  const counts = new Map();
  for (const ev of evals) {
    if (!ev || ev.disposition !== "rejected_ineligible" || !Array.isArray(ev.rejection_reasons)) continue;
    for (const r of ev.rejection_reasons) {
      if (typeof r === "string" && Object.prototype.hasOwnProperty.call(reasonMap, r)) {
        counts.set(r, (counts.get(r) || 0) + 1);
      }
    }
  }
  if (counts.size === 0) {
    return null;
  }
  const topReason = Array.from(counts.entries()).sort((a, b) => b[1] - a[1])[0][0];
  return dict.infeasibleSummaryBecause(reasonMap[topReason]);
}

// A terminal TTS result is evidence of status, not a replacement financial snapshot.
export function pendingRecoveryStatus(state, prop) {
  if (state.proposalNeedsReconcile && state.reportedTerminalStatus) return state.reportedTerminalStatus;
  return isProposalClientExpired(prop) ? "expired" : null;
}

// Suppress contradictory active financial claims whenever status is terminal-reported,
// client-expired, decision-unresolved, or locked in an unresolved reconciliation state (A2/A3).
export function shouldSuppressActiveFinancialClaims(state, prop) {
  if (!prop) return true;
  if (pendingRecoveryStatus(state, prop)) return true;
  if (isHistoricalProposalStatus(prop.status)) return true;
  if (state.decisionUnresolved || state.proposalUnresolvedLocked || state.recoveryStorageUnreadable) return true;
  return false;
}

/**
 * Centralized rendering and action-availability policy (A3).
 * Shared across Home, Audit, and audio/decision/recompute actions so all views
 * enforce identical visibility and locking rules regardless of FSM phase.
 */
export function deriveRecoveryUiPolicy(state, lotId) {
  const proposal = isProposalBoundToContext(state.activeProposal, state.session, lotId)
    ? state.activeProposal
    : null;
  const reportedStatus = proposal ? pendingRecoveryStatus(state, proposal) : null;
  const clientExpired = proposal ? isProposalClientExpired(proposal) : false;
  const decisionUnresolved = Boolean(state.decisionUnresolved);
  const storageUnreadable = Boolean(state.recoveryStorageUnreadable);
  const busyRecovery = Boolean(state.busy && state.busy.recovery);
  const busyDecision = Boolean(state.busy && state.busy.decision);
  const busyRefresh = Boolean(state.busy && state.busy.proposalRefresh);
  const busyTts = Boolean(state.busy && state.busy.tts);
  const needsReconcile = Boolean(
    state.proposalNeedsReconcile || busyRefresh || clientExpired || decisionUnresolved || storageUnreadable
  );
  const suppressFinancials = shouldSuppressActiveFinancialClaims(state, proposal);
  const suppressDetails = Boolean(
    reportedStatus || decisionUnresolved || storageUnreadable || state.proposalUnresolvedLocked
  );
  const isHistorical = Boolean(
    proposal && (suppressFinancials || isHistoricalProposalStatus(proposal.status))
  );
  const canDecide = !storageUnreadable && isProposalActionable(proposal, state.session, lotId, {
    needsReconcile: needsReconcile || decisionUnresolved,
    refreshing: busyRefresh,
    decisionBusy: busyDecision,
    recoveryBusy: busyRecovery,
  });
  const canRecompute = !busyRecovery && !busyDecision && !decisionUnresolved && !storageUnreadable;
  const canPlayAudio = Boolean(
    proposal && !busyTts && !busyDecision && !needsReconcile && !decisionUnresolved && !storageUnreadable
  );
  const canCheckStatus = Boolean(
    proposal && !busyRefresh && !busyDecision && !busyRecovery
  );

  return {
    proposal,
    reportedStatus,
    displayStatus: proposal ? reportedStatus || proposal.status : null,
    clientExpired,
    decisionUnresolved,
    needsReconcile,
    suppressFinancials,
    suppressDetails,
    isHistorical,
    canDecide,
    canRecompute,
    canPlayAudio,
    canCheckStatus,
  };
}
