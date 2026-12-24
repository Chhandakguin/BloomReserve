/**
 * Entity-Keyed Recovery Proposal Finite State Machine & In-Memory Authoritative Store.
 *
 * Architectural principles (Phase A–D):
 * 1. Single in-memory source of truth per (workspaceId, lotId) for the latest verified
 *    proposal reference; sessionStorage is strictly optional write-through persistence.
 * 2. Per-proposal entity FSM keyed by (workspaceId, lotId, proposalId), completely
 *    independent of the currently selected harvest or active route.
 * 3. Explicit mutually-exclusive phases:
 *    - "ready"             : synchronized with server snapshot; actionable iff awaiting & unexpired
 *    - "mutating"          : approve/reject POST in flight (survives A -> B -> A navigation)
 *    - "reconciling"       : authoritative GET /api/recovery/{id} in flight
 *    - "unresolved_locked" : ambiguous mutation failure or failed refresh with terminal/expiry evidence
 *    - "terminal_verified" : verified terminal server status (monotonic — stale awaiting reads cannot reverse)
 * 4. Audio playback lifecycle is separated from proposal status evidence so cancelled
 *    audio never discards useful terminal TTS status evidence, while newer successful
 *    authoritative GETs always take precedence.
 */

import { isProposalClientExpired } from "./recovery.js";
import {
  isSafeStorageKey,
  persistDecisionMarker,
  persistProposalRef,
  readDecisionMarker,
  readPersistedProposalRef,
  removeDecisionMarker,
  removePersistedProposalRef,
  removePersistedWorkspaceProposals,
} from "./store.js";

export const TERMINAL_PROPOSAL_STATUSES = new Set([
  "approved_executed",
  "rejected_by_farmer",
  "stale_rejected",
  "no_feasible_recovery",
  "expired",
]);

export function isTerminalProposalStatus(status) {
  return TERMINAL_PROPOSAL_STATUSES.has(status);
}

function lotKey(wsId, lotId) {
  return `${wsId}::${lotId}`;
}

function entityKey(wsId, lotId, proposalId) {
  return `${wsId}::${lotId}::${proposalId}`;
}

export function createRecoveryStore() {
  /** @type {Map<string, { workspaceId: string, lotId: string, proposalId: string, trace: any, revision: number, persisted: boolean, storageError: string | null }>} */
  const lotRefs = new Map();
  /** @type {Set<string>} */
  const clearedWorkspaces = new Set();
  /** @type {Set<string>} */
  const clearedLots = new Set();
  /** @type {Map<string, any>} */
  const entities = new Map();
  /** @type {Map<string, number>} */
  const proposeSeqByLot = new Map();
  /** @type {Map<string, boolean>} */
  const proposingByLot = new Map();
  /** @type {Map<string, number>} */
  const lotGenerationByLot = new Map();
  /** @type {Map<string, string>} */
  const storageUnreadableByLot = new Map();

  let clock = 0;
  let refRevision = 0;

  function nextTick() {
    clock += 1;
    return clock;
  }

  function getLotGeneration(wsId, lotId) {
    if (!isSafeStorageKey(wsId) || !isSafeStorageKey(lotId)) return 0;
    return lotGenerationByLot.get(lotKey(wsId, lotId)) || 0;
  }

  function bumpLotGeneration(wsId, lotId) {
    const lKey = lotKey(wsId, lotId);
    const next = (lotGenerationByLot.get(lKey) || 0) + 1;
    lotGenerationByLot.set(lKey, next);
    return next;
  }

  function matchesIdentity(proposal, wsId, lotId, proposalId = null) {
    if (!proposal || typeof proposal !== "object") return false;
    if (!isSafeStorageKey(wsId) || !isSafeStorageKey(lotId)) return false;
    if (!isSafeStorageKey(proposal.id)) return false;
    if (String(proposal.workspace_id) !== String(wsId)) return false;
    if (String(proposal.harvest_lot_id) !== String(lotId)) return false;
    if (proposalId !== null && String(proposal.id) !== String(proposalId)) return false;
    return true;
  }

  function ensureEntity(wsId, lotId, proposalId, trace = null) {
    const key = entityKey(wsId, lotId, proposalId);
    let ent = entities.get(key);
    if (!ent) {
      ent = {
        workspaceId: wsId,
        lotId,
        proposalId,
        phase: "reconciling",
        snapshot: null,
        trace: trace || null,
        pendingDecision: null,
        decisionUnresolved: false,
        unresolvedDecision: null,
        activeRefreshSeq: 0,
        lastAuthoritativeSuccessSeq: 0,
        terminalEvidence: null,
        authoritativeTts: null,
        lastError: null,
        ttsNotice: null,
        storageError: null,
      };
      entities.set(key, ent);
    } else if (trace && !ent.trace) {
      ent.trace = trace;
    }
    return ent;
  }

  function getEntity(wsId, lotId, proposalId) {
    if (!isSafeStorageKey(wsId) || !isSafeStorageKey(lotId) || !isSafeStorageKey(proposalId)) {
      return null;
    }
    return entities.get(entityKey(wsId, lotId, proposalId)) || null;
  }

  /**
   * Authoritatively set the latest verified proposal reference for (wsId, lotId).
   * Always updates in-memory truth first; sessionStorage write errors are captured
   * explicitly and can never roll back in-memory state.
   */
  function setLotRef(wsId, lotId, proposalId, trace = null) {
    if (!isSafeStorageKey(wsId) || !isSafeStorageKey(lotId) || !isSafeStorageKey(proposalId)) {
      return null;
    }
    const lKey = lotKey(wsId, lotId);
    clearedLots.delete(lKey);
    const persistRes = persistProposalRef(wsId, lotId, proposalId, trace);
    const ref = {
      workspaceId: wsId,
      lotId,
      proposalId,
      trace: trace || null,
      revision: ++refRevision,
      persisted: persistRes.ok,
      storageError: persistRes.error,
    };
    lotRefs.set(lKey, ref);
    const ent = ensureEntity(wsId, lotId, proposalId, trace);
    ent.storageError = persistRes.error;
    return ref;
  }

  /**
   * Return the latest authoritative proposal ref for (wsId, lotId).
   * Reads sessionStorage ONLY if in-memory has no entry and neither the workspace
   * nor lot was cleared in memory during this session.
   */
  function getLotRef(wsId, lotId) {
    if (!isSafeStorageKey(wsId) || !isSafeStorageKey(lotId)) return null;
    const lKey = lotKey(wsId, lotId);
    if (lotRefs.has(lKey)) {
      return lotRefs.get(lKey);
    }
    if (clearedWorkspaces.has(wsId) || clearedLots.has(lKey)) {
      return null;
    }
    const { ref, error } = readPersistedProposalRef(wsId, lotId);
    if (!ref) return null;
    const hydrated = {
      workspaceId: wsId,
      lotId,
      proposalId: ref.proposalId,
      trace: ref.trace || null,
      revision: ++refRevision,
      persisted: true,
      storageError: error,
    };
    lotRefs.set(lKey, hydrated);
    return hydrated;
  }

  function getActiveEntityForLot(wsId, lotId) {
    const ref = getLotRef(wsId, lotId);
    if (!ref) return null;
    return getEntity(wsId, lotId, ref.proposalId);
  }

  function hasActiveMutationForLot(wsId, lotId) {
    const ent = getActiveEntityForLot(wsId, lotId);
    return Boolean(ent && ent.phase === "mutating");
  }

  function hasUnresolvedDecisionForLot(wsId, lotId) {
    const ent = getActiveEntityForLot(wsId, lotId);
    return Boolean(ent && (ent.phase === "mutating" || ent.decisionUnresolved));
  }

  function isProposingForLot(wsId, lotId) {
    return Boolean(proposingByLot.get(lotKey(wsId, lotId)));
  }

  function isStorageUnreadableForLot(wsId, lotId) {
    if (!isSafeStorageKey(wsId) || !isSafeStorageKey(lotId)) return false;
    return storageUnreadableByLot.has(lotKey(wsId, lotId));
  }

  function restoreUnresolvedMarkerForLot(wsId, lotId, uncertainMsg = null) {
    if (!isSafeStorageKey(wsId) || !isSafeStorageKey(lotId)) {
      return { status: "none" };
    }
    const lKey = lotKey(wsId, lotId);
    const { marker, error } = readDecisionMarker(wsId, lotId);
    if (error) {
      storageUnreadableByLot.set(lKey, error);
      return { status: "storage_unreadable", error };
    }
    storageUnreadableByLot.delete(lKey);
    if (!marker) {
      return { status: "none" };
    }
    clearedLots.delete(lKey);
    const existingRef = lotRefs.get(lKey);
    if (!existingRef || String(existingRef.proposalId) !== String(marker.proposalId)) {
      lotRefs.set(lKey, {
        workspaceId: wsId,
        lotId,
        proposalId: marker.proposalId,
        trace: null,
        revision: ++refRevision,
        persisted: true,
        storageError: null,
      });
    }
    const ent = ensureEntity(wsId, lotId, marker.proposalId, null);
    if (ent.phase !== "mutating" && ent.phase !== "terminal_verified") {
      ent.phase = "unresolved_locked";
      ent.decisionUnresolved = true;
      ent.unresolvedDecision = {
        workspaceId: wsId,
        lotId,
        proposalId: marker.proposalId,
        kind: marker.action,
      };
      if (uncertainMsg) ent.lastError = uncertainMsg;
    }
    return { status: "restored", marker, entity: ent };
  }

  function beginPropose(wsId, lotId) {
    if (!isSafeStorageKey(wsId) || !isSafeStorageKey(lotId)) return null;
    const lKey = lotKey(wsId, lotId);
    // P3-01 / P3-09: Block recomputation while a decision is in flight, unresolved, or storage is unreadable.
    if (hasUnresolvedDecisionForLot(wsId, lotId) || isStorageUnreadableForLot(wsId, lotId)) return null;
    const markerCheck = readDecisionMarker(wsId, lotId);
    if (markerCheck.error) {
      storageUnreadableByLot.set(lKey, markerCheck.error);
      return { ok: false, storageError: markerCheck.error };
    }
    if (markerCheck.marker) {
      restoreUnresolvedMarkerForLot(wsId, lotId);
      return { ok: false, blockedByMarker: true };
    }
    // P3-01 Step 2-3: Synchronously remove persisted proposal ref before sending recompute POST.
    const rm = removePersistedProposalRef(wsId, lotId);
    if (!rm.ok) {
      return { ok: false, storageError: rm.error };
    }
    // P3-01 Step 4: Increment lot generation and invalidate outstanding reads.
    const lotGeneration = bumpLotGeneration(wsId, lotId);
    const seq = (proposeSeqByLot.get(lKey) || 0) + 1;
    proposeSeqByLot.set(lKey, seq);
    proposingByLot.set(lKey, true);
    lotRefs.delete(lKey);
    clearedLots.add(lKey);
    return { ok: true, seq, lotGeneration };
  }

  function completeProposeSuccess(wsId, lotId, seqOrHandle, proposal) {
    const lKey = lotKey(wsId, lotId);
    const seq = typeof seqOrHandle === "object" && seqOrHandle !== null ? seqOrHandle.seq : seqOrHandle;
    const expectedGen = typeof seqOrHandle === "object" && seqOrHandle !== null ? seqOrHandle.lotGeneration : null;
    if (proposeSeqByLot.get(lKey) !== seq) return null;
    if (expectedGen !== null && getLotGeneration(wsId, lotId) !== expectedGen) return null;
    proposingByLot.set(lKey, false);
    if (!matchesIdentity(proposal, wsId, lotId)) {
      return { ok: false, error: "Server returned a proposal for a different harvest lot." };
    }
    const trace = proposal.trace || null;
    setLotRef(wsId, lotId, proposal.id, trace);
    const ent = ensureEntity(wsId, lotId, proposal.id, trace);
    ent.snapshot = proposal;
    ent.trace = trace;
    ent.pendingDecision = null;
    ent.decisionUnresolved = false;
    ent.unresolvedDecision = null;
    ent.terminalEvidence = null;
    ent.authoritativeTts = null;
    ent.lastError = null;
    ent.ttsNotice = null;
    ent.lastAuthoritativeSuccessSeq = nextTick();
    if (isTerminalProposalStatus(proposal.status)) {
      ent.phase = "terminal_verified";
    } else if (isProposalClientExpired(proposal)) {
      ent.phase = "unresolved_locked";
      ent.terminalEvidence = { status: "expired", text: null, language: null, source: "expiry" };
    } else {
      ent.phase = "ready";
    }
    return { ok: true, entity: ent };
  }

  function completeProposeFailure(wsId, lotId, seqOrHandle, errorMessage) {
    const lKey = lotKey(wsId, lotId);
    const seq = typeof seqOrHandle === "object" && seqOrHandle !== null ? seqOrHandle.seq : seqOrHandle;
    const expectedGen = typeof seqOrHandle === "object" && seqOrHandle !== null ? seqOrHandle.lotGeneration : null;
    if (proposeSeqByLot.get(lKey) !== seq) return false;
    if (expectedGen !== null && getLotGeneration(wsId, lotId) !== expectedGen) return false;
    proposingByLot.set(lKey, false);
    // Preserve incremented generation and invalidated reference.
    lotRefs.delete(lKey);
    clearedLots.add(lKey);
    return true;
  }

  function beginRefresh(wsId, lotId, proposalId, { reason = "manual" } = {}) {
    if (!isSafeStorageKey(wsId) || !isSafeStorageKey(lotId) || !isSafeStorageKey(proposalId)) {
      return null;
    }
    const ref = getLotRef(wsId, lotId);
    if (!ref || String(ref.proposalId) !== String(proposalId)) return null;
    const existing = getEntity(wsId, lotId, proposalId);
    if (existing && existing.phase === "mutating") return null;
    if (isProposingForLot(wsId, lotId)) return null;

    const ent = ensureEntity(wsId, lotId, proposalId, ref.trace || null);
    const seq = nextTick();
    const lotGeneration = getLotGeneration(wsId, lotId);
    ent.activeRefreshSeq = seq;
    if (ent.phase !== "terminal_verified") {
      ent.phase = "reconciling";
    }
    // Starting a GET must NEVER clear ent.decisionUnresolved.
    if (reason !== "expired" && reason !== "tts_status_disagreement" && !ent.decisionUnresolved) {
      ent.lastError = null;
    }
    return {
      seq,
      workspaceId: wsId,
      lotId,
      proposalId,
      lotGeneration,
      entity: ent,
    };
  }

  function completeRefreshSuccess(
    wsId,
    lotId,
    proposalId,
    seq,
    proposal,
    { reconcileFailedMsg, decisionUncertainMsg = null, lotGeneration = null } = {}
  ) {
    // A1: Generation & authoritative reference guards — absent ref can NEVER be recreated by an old read.
    if (lotGeneration !== null && lotGeneration !== getLotGeneration(wsId, lotId)) {
      return { applied: false, invalidated: true, entity: null };
    }
    const currentRef = getLotRef(wsId, lotId);
    if (!currentRef || String(currentRef.proposalId) !== String(proposalId)) {
      return { applied: false, invalidated: true, entity: null };
    }
    const ent = getEntity(wsId, lotId, proposalId);
    if (!ent || ent.activeRefreshSeq !== seq) return { applied: false, entity: ent };
    if (ent.phase === "mutating") return { applied: false, entity: ent };

    if (!matchesIdentity(proposal, wsId, lotId, proposalId)) {
      // Mismatched server response: fail closed without reversing an already-verified terminal outcome.
      if (ent.phase !== "terminal_verified") {
        ent.phase = "unresolved_locked";
        if (!ent.decisionUnresolved) {
          ent.snapshot = null;
          ent.trace = null;
        }
      }
      ent.lastError = "Blocked mismatched recovery proposal from server.";
      return { applied: true, mismatched: true, entity: ent };
    }

    // Monotonicity guard (Phase C & D):
    // 1. A late `awaiting_farmer_approval` read cannot reverse a verified terminal decision.
    if (ent.phase === "terminal_verified" && proposal.status === "awaiting_farmer_approval") {
      return { applied: true, ignoredStale: true, entity: ent };
    }
    // 2. A2: If an ambiguous decision is unresolved and GET still returns awaiting_farmer_approval,
    // remain unresolved because the original POST may still commit on the server.
    if (ent.decisionUnresolved && proposal.status === "awaiting_farmer_approval") {
      ent.snapshot = proposal;
      ent.phase = "unresolved_locked";
      ent.lastError = decisionUncertainMsg || reconcileFailedMsg;
      return { applied: true, stillUnresolved: true, entity: ent };
    }
    // 3. A late `awaiting_farmer_approval` read cannot clear unconfirmed terminal TTS evidence.
    if (ent.terminalEvidence && proposal.status === "awaiting_farmer_approval") {
      ent.phase = "unresolved_locked";
      ent.lastError = reconcileFailedMsg;
      return { applied: true, blockedByTerminalEvidence: true, entity: ent };
    }

    // Newer authoritative read takes precedence over older terminal evidence.
    ent.snapshot = proposal;
    ent.lastAuthoritativeSuccessSeq = nextTick();
    ent.lastError = null;
    if (isTerminalProposalStatus(proposal.status)) {
      const rmMarker = removeDecisionMarker(wsId, lotId, proposalId);
      if (!rmMarker.ok) {
        // P3-09: If marker removal fails, remain conservatively locked until reconciliation succeeds.
        ent.phase = "unresolved_locked";
        ent.decisionUnresolved = true;
        ent.lastError = decisionUncertainMsg || reconcileFailedMsg;
        return { applied: true, markerRemoveFailed: true, entity: ent };
      }
      ent.phase = "terminal_verified";
      ent.decisionUnresolved = false;
      ent.unresolvedDecision = null;
      ent.terminalEvidence = null;
      ent.ttsNotice = null;
    } else if (isProposalClientExpired(proposal)) {
      ent.phase = "unresolved_locked";
      ent.terminalEvidence = { status: "expired", text: null, language: null, source: "expiry" };
    } else {
      ent.phase = "ready";
      ent.decisionUnresolved = false;
      ent.unresolvedDecision = null;
      ent.terminalEvidence = null;
      ent.ttsNotice = null;
    }
    // Keep authoritative lot ref synchronized strictly for the matching current ref.
    setLotRef(wsId, lotId, proposalId, ent.trace);
    return { applied: true, entity: ent };
  }

  function completeRefreshFailure(
    wsId,
    lotId,
    proposalId,
    seq,
    errorMessage,
    { reason = "manual", lotGeneration = null } = {}
  ) {
    if (lotGeneration !== null && lotGeneration !== getLotGeneration(wsId, lotId)) {
      return { applied: false, invalidated: true, entity: null };
    }
    const currentRef = getLotRef(wsId, lotId);
    if (!currentRef || String(currentRef.proposalId) !== String(proposalId)) {
      return { applied: false, invalidated: true, entity: null };
    }
    const ent = getEntity(wsId, lotId, proposalId);
    if (!ent || ent.activeRefreshSeq !== seq) return { applied: false, entity: ent };
    if (ent.phase === "mutating") return { applied: false, entity: ent };

    // On a failed workspace read of an unverified cached awaiting plan (with no
    // terminal evidence, no unresolved decision, and no verified outcome), clear
    // the snapshot so we fail closed.
    if (
      reason === "workspace" &&
      !ent.terminalEvidence &&
      !ent.decisionUnresolved &&
      ent.phase !== "terminal_verified" &&
      (!ent.snapshot || ent.snapshot.status === "awaiting_farmer_approval")
    ) {
      ent.snapshot = null;
      ent.trace = null;
      ent.phase = "unresolved_locked";
      ent.lastError = errorMessage;
      return { applied: true, clearedSnapshot: true, entity: ent };
    }

    if (ent.phase !== "terminal_verified") {
      ent.phase = "unresolved_locked";
    }
    ent.lastError = errorMessage;
    return { applied: true, entity: ent };
  }

  function beginDecision(wsId, lotId, proposalId, kind) {
    const lKey = lotKey(wsId, lotId);
    const ref = getLotRef(wsId, lotId);
    if (!ref || ref.proposalId !== proposalId) return null;
    const ent = getEntity(wsId, lotId, proposalId);
    if (!ent || !ent.snapshot) return null;
    if (ent.phase !== "ready" || ent.decisionUnresolved) return null;
    if (ent.snapshot.status !== "awaiting_farmer_approval") return null;
    if (ent.terminalEvidence || isProposalClientExpired(ent.snapshot)) return null;
    if (isProposingForLot(wsId, lotId)) return null;

    if (isStorageUnreadableForLot(wsId, lotId)) return { ok: false, storageError: "storage_unreadable" };
    const markerCheck = readDecisionMarker(wsId, lotId);
    if (markerCheck.error) {
      storageUnreadableByLot.set(lKey, markerCheck.error);
      return { ok: false, storageError: markerCheck.error };
    }
    if (markerCheck.marker) {
      restoreUnresolvedMarkerForLot(wsId, lotId);
      return null;
    }

    // P3-09: Persist write-ahead decision marker BEFORE sending approve/reject POST.
    const persisted = persistDecisionMarker(wsId, lotId, proposalId, kind);
    if (!persisted.ok) {
      return { ok: false, storageError: persisted.error };
    }

    const mutationSeq = nextTick();
    ent.phase = "mutating";
    ent.pendingDecision = { kind, mutationSeq };
    ent.activeRefreshSeq = nextTick(); // Supersede any in-flight GET for this proposal
    ent.lastError = null;
    ent.ttsNotice = null;
    return { ok: true, mutationSeq, entity: ent };
  }

  function completeDecisionSuccess(wsId, lotId, proposalId, mutationSeq, kind, updatedProposal, { reconcileFailedMsg }) {
    const ent = getEntity(wsId, lotId, proposalId);
    if (!ent || !ent.pendingDecision || ent.pendingDecision.mutationSeq !== mutationSeq) {
      return { applied: false, needsReconcile: false, entity: ent };
    }
    const expectedStatus = kind === "approve" ? "approved_executed" : "rejected_by_farmer";
    if (!matchesIdentity(updatedProposal, wsId, lotId, proposalId) || updatedProposal.status !== expectedStatus) {
      ent.phase = "unresolved_locked";
      ent.decisionUnresolved = true;
      ent.unresolvedDecision = { workspaceId: wsId, lotId, proposalId, kind };
      ent.pendingDecision = null;
      ent.lastError = reconcileFailedMsg;
      return { applied: true, needsReconcile: true, entity: ent };
    }
    const rmMarker = removeDecisionMarker(wsId, lotId, proposalId);
    if (!rmMarker.ok) {
      // P3-09: If marker removal fails, remain conservatively locked until reconciliation succeeds.
      ent.phase = "unresolved_locked";
      ent.decisionUnresolved = true;
      ent.unresolvedDecision = { workspaceId: wsId, lotId, proposalId, kind };
      ent.pendingDecision = null;
      ent.snapshot = updatedProposal;
      ent.lastError = reconcileFailedMsg;
      return { applied: true, needsReconcile: false, markerRemoveFailed: true, entity: ent };
    }
    ent.phase = "terminal_verified";
    ent.decisionUnresolved = false;
    ent.unresolvedDecision = null;
    ent.pendingDecision = null;
    ent.snapshot = updatedProposal;
    ent.terminalEvidence = null;
    ent.authoritativeTts = null;
    ent.lastError = null;
    ent.ttsNotice = null;
    ent.lastAuthoritativeSuccessSeq = nextTick();
    const currentRef = getLotRef(wsId, lotId);
    if (!currentRef || currentRef.proposalId === proposalId) {
      setLotRef(wsId, lotId, proposalId, ent.trace);
    }
    return { applied: true, needsReconcile: false, entity: ent };
  }

  function completeDecisionAmbiguous(wsId, lotId, proposalId, mutationSeq, errorMessage) {
    const ent = getEntity(wsId, lotId, proposalId);
    if (!ent || !ent.pendingDecision || ent.pendingDecision.mutationSeq !== mutationSeq) {
      return { applied: false, entity: ent };
    }
    const kind = ent.pendingDecision.kind;
    ent.phase = "unresolved_locked";
    ent.decisionUnresolved = true;
    ent.unresolvedDecision = { workspaceId: wsId, lotId, proposalId, kind };
    ent.pendingDecision = null;
    ent.lastError = errorMessage;
    return { applied: true, entity: ent };
  }

  /**
   * Phase D: Record useful terminal status evidence from a TTS response independently
   * of whether audio playback was cancelled. A newer successful authoritative GET
   * always takes precedence over older TTS evidence.
   */
  function applyTtsStatusEvidence(
    wsId,
    lotId,
    proposalId,
    { ttsStartAuthSeq, proposalStatus, text, spokenText, language, mismatchNotice }
  ) {
    const ent = getEntity(wsId, lotId, proposalId);
    if (!ent) return { recorded: false, shouldReconcile: false, entity: null };
    if (!proposalStatus || !isTerminalProposalStatus(proposalStatus)) {
      return { recorded: false, shouldReconcile: false, entity: ent };
    }
    // If a newer authoritative GET or mutation already verified a terminal outcome
    // after this TTS started, the newer authoritative read takes precedence.
    if (ent.phase === "terminal_verified" && ent.lastAuthoritativeSuccessSeq > ttsStartAuthSeq) {
      return { recorded: false, shouldReconcile: false, entity: ent };
    }
    if (ent.phase === "mutating") {
      return { recorded: false, shouldReconcile: false, entity: ent };
    }

    const authoritativeText = text || spokenText || null;
    ent.authoritativeTts = authoritativeText
      ? {
          proposalId,
          status: proposalStatus,
          language: language || "bn-IN",
          text: authoritativeText,
          spokenText: spokenText || authoritativeText,
        }
      : ent.authoritativeTts;

    if (ent.phase !== "terminal_verified") {
      ent.terminalEvidence = {
        status: proposalStatus,
        text: authoritativeText,
        language: language || "bn-IN",
        source: "tts",
      };
      ent.ttsNotice = [mismatchNotice, authoritativeText].filter(Boolean).join(" ");
      ent.phase = "unresolved_locked";
      return { recorded: true, shouldReconcile: true, entity: ent };
    }
    return { recorded: true, shouldReconcile: false, entity: ent };
  }

  function markClientExpired(wsId, lotId, proposalId, expiredNotice) {
    const ent = getEntity(wsId, lotId, proposalId);
    if (!ent || ent.phase === "terminal_verified" || ent.phase === "mutating") return false;
    ent.terminalEvidence = ent.terminalEvidence || {
      status: "expired",
      text: null,
      language: null,
      source: "expiry",
    };
    ent.ttsNotice = expiredNotice;
    ent.phase = "unresolved_locked";
    return true;
  }

  function clearWorkspace(wsId) {
    if (!isSafeStorageKey(wsId)) return;
    clearedWorkspaces.add(wsId);
    const prefix = `${wsId}::`;
    for (const k of Array.from(lotRefs.keys())) {
      if (k.startsWith(prefix)) lotRefs.delete(k);
    }
    for (const k of Array.from(clearedLots.values())) {
      if (k.startsWith(prefix)) clearedLots.delete(k);
    }
    for (const k of Array.from(entities.keys())) {
      if (k.startsWith(prefix)) entities.delete(k);
    }
    for (const k of Array.from(proposeSeqByLot.keys())) {
      if (k.startsWith(prefix)) proposeSeqByLot.delete(k);
    }
    for (const k of Array.from(proposingByLot.keys())) {
      if (k.startsWith(prefix)) proposingByLot.delete(k);
    }
    for (const k of Array.from(lotGenerationByLot.keys())) {
      if (k.startsWith(prefix)) lotGenerationByLot.delete(k);
    }
    for (const k of Array.from(storageUnreadableByLot.keys())) {
      if (k.startsWith(prefix)) storageUnreadableByLot.delete(k);
    }
    removePersistedWorkspaceProposals(wsId);
  }

  return {
    getEntity,
    ensureEntity,
    setLotRef,
    getLotRef,
    getLotGeneration,
    isStorageUnreadableForLot,
    restoreUnresolvedMarkerForLot,
    getActiveEntityForLot,
    hasActiveMutationForLot,
    hasUnresolvedDecisionForLot,
    isProposingForLot,
    beginPropose,
    completeProposeSuccess,
    completeProposeFailure,
    beginRefresh,
    completeRefreshSuccess,
    completeRefreshFailure,
    beginDecision,
    completeDecisionSuccess,
    completeDecisionAmbiguous,
    applyTtsStatusEvidence,
    markClientExpired,
    clearWorkspace,
  };
}
