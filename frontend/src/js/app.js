/**
 * BloomReserve Phase 3 — Modular Vanilla JS (ES Modules) Frontend Orchestrator.
 * Single shared codebase for BN (default), EN, HI, and experimental Santali text preview.
 * Backend FastAPI API is always the authoritative source of state & financial math.
 */
import { ApiError, api, setSessionExpiredHandler } from "./api.js";
import {
  esc,
  hasMaxDecimals,
  isDecimalNonNegative,
  isDecimalPositive,
  localDatetimeToIso,
} from "./format.js";
import { getDict, tErrorKey } from "./i18n.js";
import { icons, logoSvg } from "./icons.js";
import {
  compressImageToJpeg,
  createThumbnailDataUrl,
  playBase64Audio,
  startAudioRecording,
  stopActiveAudio,
} from "./media.js";
import {
  deleteOfflineDraft,
  listOfflineDrafts,
  loadPrefs,
  persistHarvestConfirmation,
  persistHarvestSubmissionIntent,
  persistLotThumbnail,
  readHarvestConfirmations,
  readHarvestSubmissionIntents,
  readWorkspaceThumbnails,
  removeHarvestConfirmation,
  removeHarvestSubmissionIntent,
  removeLotThumbnail,
  removeWorkspaceThumbnails,
  saveOfflineDraft,
  savePrefs,
} from "./store.js";
import {
  buildExternalContactPayload,
  buildWhatsAppOfferLink,
} from "./external_contacts.js";
import {
  computeOrderLimits,
  formatStructuredOrderConflict,
  isBuyerEligibleForLot,
  validateOrderQuantity,
} from "./orders.js";
import {
  deriveRecoveryUiPolicy,
  isProposalBoundToContext,
  isProposalClientExpired,
} from "./recovery.js";
import {
  createRecoveryStore,
  isTerminalProposalStatus,
} from "./recovery_state.js";
import { renderBuyer } from "./views/buyer.js";
import { renderExplainability } from "./views/explainability.js";
import { renderHarvestsOrders } from "./views/harvests.js";
import { buildNaturalSellingSummary, renderHome } from "./views/home.js";
import { renderInfoPage } from "./views/info.js";
import { renderInspection } from "./views/inspection.js";
import { renderOnboarding } from "./views/onboarding.js";
import { renderSettings } from "./views/settings.js";
import { renderVoice } from "./views/voice.js";
import { renderWelcome } from "./views/welcome.js";

const ROUTES = new Set([
  "welcome",
  "onboarding",
  "home",
  "voice",
  "inspect",
  "harvests",
  "buyer",
  "audit",
  "settings",
  "how-it-works",
  "how-to-use",
  "privacy",
  "terms",
  "cancellation-policy",
]);
const INFO_ROUTES = new Set(["how-it-works", "how-to-use", "privacy", "terms", "cancellation-policy"]);
const FARMER_ONLY_ROUTES = new Set(["home", "voice", "inspect", "audit"]);
const AUTH_REQUIRED_ROUTES = new Set(["home", "voice", "inspect", "harvests", "buyer", "audit"]);

function resolveAllowedRoute(requested) {
  const safe = ROUTES.has(requested) ? requested : "welcome";
  if (!state.session) {
    return AUTH_REQUIRED_ROUTES.has(safe) ? "welcome" : safe;
  }
  if (state.session.role === "buyer" && FARMER_ONLY_ROUTES.has(safe)) {
    return "buyer";
  }
  return safe;
}

function blankHarvestForm() {
  return {
    client_request_id: crypto.randomUUID(),
    flower_type: "marigold",
    total_kg: "",
    storage_condition: "shaded",
    district: "",
    min_acceptable_price_per_kg: "",
    fallback_net_per_kg: "0.00",
  };
}

function blankContactFormDraft() {
  return {
    open: false,
    values: {},
    errors: {},
    summaryErrorKey: null,
  };
}

const prefs = loadPrefs();
const state = {
  route: "welcome",
  lang: prefs.lang,
  speechLang: prefs.speechLang,
  audioEnabled: prefs.audioEnabled,
  onboarded: prefs.onboarded,
  onboardingStep: 0,
  session: null,
  sessionBanner: null,
  harvests: [],
  harvestListSynced: false,
  buyers: [],
  orders: [],
  selectedLotId: null,
  inspectLotId: null,
  inspectImage: null,
  inspectResult: null,
  lotThumbnails: {},
  roleSwitchDialog: null,
  lastCreatedLotId: null,
  lastCancelledByBuyer: false,
  lastCancelledLotId: null,
  confirmCancelOrderId: null,
  hoTab: "harvests",
  harvestForm: blankHarvestForm(),
  editingDraftId: null,
  pendingHarvestSubmission: null,
  orderFormDrafts: {},
  buyerCreateDraft: null,
  buyerEditDrafts: {},
  contactFormDraft: blankContactFormDraft(),
  voiceResult: null,
  voiceRecording: false,
  voiceSeconds: 0,
  activeProposal: null,
  activeProposalTrace: null,
  proposalNeedsReconcile: false,
  proposalUnresolvedLocked: false,
  decisionUnresolved: false,
  recoveryStorageUnreadable: false,
  authoritativeTts: null,
  reportedTerminalStatus: null,
  audioPlayingId: null,
  summaryAudioLotId: null,
  ttsNotice: null,
  offlineDrafts: [],
  busy: {},
  errors: {},
  notices: {},
};

let activeRecorder = null;
let activeRecorderContext = null;
let sessionGeneration = 0;
let recordingReqSeq = 0;
let workspaceReqSeq = 0;
let voiceReqSeq = 0;
let imageSelectGen = 0;
let inspectReqSeq = 0;
let buyerReqSeq = 0;
const confirmedHarvestRequestIds = new Set();
// Audio playback token is strictly separated from per-proposal status evidence & mutations.
let audioPlaySeq = 0;
let summarySpeechSeq = 0;
let proposalExpiryTimer = null;
let lastExpiryRefreshKey = null;
const recoveryStore = createRecoveryStore();
const lotErrors = new Map();
const appEl = document.getElementById("app");

function clearProposalExpiryTimer() {
  if (proposalExpiryTimer !== null) {
    clearTimeout(proposalExpiryTimer);
    proposalExpiryTimer = null;
  }
}

function stopSummarySpeech() {
  summarySpeechSeq += 1;
  state.summaryAudioLotId = null;
  if (typeof window !== "undefined" && window.speechSynthesis && typeof window.speechSynthesis.cancel === "function") {
    try {
      window.speechSynthesis.cancel();
    } catch {
      // Ignore browser speech synthesis cancellation failures.
    }
  }
}

function invalidateProposalAudio() {
  audioPlaySeq += 1;
  state.busy.tts = false;
  stopActiveAudio();
  stopSummarySpeech();
  state.audioPlayingId = null;
}

function matchesRequestedProposal(prop, lotId, proposalId) {
  return isProposalBoundToContext(prop, state.session, lotId) && prop.id === proposalId;
}

function setLotError(wsId, lotId, message) {
  if (!wsId || !lotId) return;
  const k = `${wsId}::${lotId}`;
  if (message) lotErrors.set(k, message);
  else lotErrors.delete(k);
}

function getLotError(wsId, lotId) {
  if (!wsId || !lotId) return null;
  return lotErrors.get(`${wsId}::${lotId}`) || null;
}

function syncActiveProposalView() {
  const wsId = state.session && state.session.workspace_id;
  const lotId = state.selectedLotId;
  if (!state.session || state.session.role !== "farmer" || !wsId || !lotId) {
    state.activeProposal = null;
    state.activeProposalTrace = null;
    state.proposalNeedsReconcile = false;
    state.proposalUnresolvedLocked = false;
    state.decisionUnresolved = false;
    state.recoveryStorageUnreadable = false;
    state.authoritativeTts = null;
    state.reportedTerminalStatus = null;
    state.ttsNotice = null;
    state.errors.recovery = null;
    state.busy.decision = false;
    state.busy.proposalRefresh = false;
    state.busy.recovery = false;
    return;
  }

  state.busy.recovery = recoveryStore.isProposingForLot(wsId, lotId);
  state.recoveryStorageUnreadable = recoveryStore.isStorageUnreadableForLot(wsId, lotId);
  const ent = recoveryStore.getActiveEntityForLot(wsId, lotId);
  const fallbackLotErr = getLotError(wsId, lotId);

  if (!ent) {
    state.activeProposal = null;
    state.activeProposalTrace = null;
    state.proposalNeedsReconcile = false;
    state.proposalUnresolvedLocked = false;
    state.decisionUnresolved = false;
    state.recoveryStorageUnreadable = false;
    state.authoritativeTts = null;
    state.reportedTerminalStatus = null;
    state.ttsNotice = null;
    state.errors.recovery = fallbackLotErr;
    state.busy.decision = false;
    state.busy.proposalRefresh = false;
    return;
  }

  state.activeProposal = ent.snapshot;
  state.activeProposalTrace = ent.trace;
  state.authoritativeTts = ent.authoritativeTts;
  state.reportedTerminalStatus = ent.terminalEvidence ? ent.terminalEvidence.status : null;
  state.busy.decision = ent.phase === "mutating";
  state.busy.proposalRefresh = ent.phase === "reconciling";
  state.proposalUnresolvedLocked = ent.phase === "unresolved_locked";
  state.decisionUnresolved = Boolean(ent.decisionUnresolved);
  state.proposalNeedsReconcile =
    ent.phase === "reconciling" ||
    ent.phase === "unresolved_locked" ||
    Boolean(ent.decisionUnresolved) ||
    Boolean(ent.snapshot && isProposalClientExpired(ent.snapshot));
  state.errors.recovery = ent.lastError || fallbackLotErr;
  state.ttsNotice = ent.ttsNotice;
}

function clearActiveProposalViewOnly({ keepErrors = false } = {}) {
  clearProposalExpiryTimer();
  invalidateProposalAudio();
  if (!keepErrors && state.session && state.selectedLotId) {
    setLotError(state.session.workspace_id, state.selectedLotId, null);
  }
  syncActiveProposalView();
}

function scheduleProposalExpiryWatch(prop) {
  clearProposalExpiryTimer();
  if (!prop || prop.status !== "awaiting_farmer_approval") return;
  if (!isProposalBoundToContext(prop, state.session, state.selectedLotId)) return;

  const wsId = state.session.workspace_id;
  const lotId = prop.harvest_lot_id;
  const expiresMs = prop.expires_at ? Date.parse(prop.expires_at) : NaN;
  const expiryKey = `${wsId}::${prop.id}::${prop.status}::${prop.expires_at || ""}`;

  if (!Number.isFinite(expiresMs) || Date.now() >= expiresMs) {
    recoveryStore.markClientExpired(wsId, lotId, prop.id, getDict(state.lang).proposalExpiredNotice);
    if (lastExpiryRefreshKey !== expiryKey) {
      lastExpiryRefreshKey = expiryKey;
      queueMicrotask(() => {
        if (
          state.session &&
          state.session.role === "farmer" &&
          String(state.session.workspace_id) === String(wsId) &&
          String(state.selectedLotId) === String(lotId)
        ) {
          refreshProposalById(prop.id, {
            reason: "expired",
            expectedLotId: lotId,
            workspaceId: wsId,
          });
        }
      });
    }
    return;
  }

  const delayMs = Math.min(Math.max(10, expiresMs - Date.now()), 2147483647);
  proposalExpiryTimer = setTimeout(() => {
    proposalExpiryTimer = null;
    if (
      !state.session ||
      state.session.role !== "farmer" ||
      String(state.session.workspace_id) !== String(wsId) ||
      String(state.selectedLotId) !== String(lotId)
    ) {
      return;
    }
    recoveryStore.markClientExpired(wsId, lotId, prop.id, getDict(state.lang).proposalExpiredNotice);
    invalidateProposalAudio();
    render();
    refreshProposalById(prop.id, {
      reason: "expired",
      expectedLotId: lotId,
      workspaceId: wsId,
    });
  }, delayMs);
  if (proposalExpiryTimer && typeof proposalExpiryTimer.unref === "function") {
    proposalExpiryTimer.unref();
  }
}

async function refreshProposalById(
  proposalId,
  { reason = "manual", expectedLotId = null, workspaceId = null, allowBackground = false } = {}
) {
  const d = getDict(state.lang);
  const wsId = workspaceId || (state.session && state.session.workspace_id);
  const targetLotId = expectedLotId || state.selectedLotId;
  if (!wsId || !targetLotId || !proposalId) return null;
  if (!allowBackground) {
    if (!state.session || state.session.role !== "farmer" || String(state.session.workspace_id) !== String(wsId)) {
      return null;
    }
    if (String(targetLotId) !== String(state.selectedLotId)) return null;
  }

  const started = recoveryStore.beginRefresh(wsId, targetLotId, proposalId, { reason });
  if (!started) return null;
  const { seq, lotGeneration } = started;

  const isCurrentlyViewing = () =>
    Boolean(
      state.session &&
        state.session.role === "farmer" &&
        String(state.session.workspace_id) === String(wsId) &&
        String(state.selectedLotId) === String(targetLotId)
    );

  if (isCurrentlyViewing()) {
    invalidateProposalAudio();
    render();
  }

  try {
    const prop = await api.getRecovery(proposalId);
    // Drop if session moved to a completely different workspace.
    if (!state.session || String(state.session.workspace_id) !== String(wsId)) {
      return null;
    }
    const res = recoveryStore.completeRefreshSuccess(wsId, targetLotId, proposalId, seq, prop, {
      reconcileFailedMsg: d.reconcileFailed,
      decisionUncertainMsg: d.decisionUncertainGuidance,
      lotGeneration,
    });
    if (!res.applied) return null;
    if (res.mismatched) {
      setLotError(wsId, targetLotId, "Blocked mismatched recovery proposal from server.");
      if (isCurrentlyViewing()) render();
      return null;
    }
    setLotError(wsId, targetLotId, null);
    if (isCurrentlyViewing() && res.entity && res.entity.snapshot && !res.stillUnresolved) {
      scheduleProposalExpiryWatch(res.entity.snapshot);
    }
    return res.entity ? res.entity.snapshot : null;
  } catch (err) {
    if (!state.session || String(state.session.workspace_id) !== String(wsId)) {
      return null;
    }
    const errMsg = err.message || d.reconcileFailed;
    const res = recoveryStore.completeRefreshFailure(wsId, targetLotId, proposalId, seq, errMsg, {
      reason,
      lotGeneration,
    });
    if (res.applied && res.clearedSnapshot) {
      setLotError(wsId, targetLotId, errMsg);
    }
    return null;
  } finally {
    if (isCurrentlyViewing()) {
      render();
    }
  }
}

function setLang(code) {
  if (!["bn", "en", "hi", "sat"].includes(code)) return;
  invalidateProposalAudio();
  if (state.notices) state.notices.summaryAudio = null;
  state.lang = code;
  document.documentElement.lang = code;
  savePrefs({ lang: code });
  render();
}

function isOnline() {
  return navigator.onLine !== false;
}

let focusHeadingNextRender = false;
let pendingFocusSelector = null;

function navigate(route, { pushHash = true } = {}) {
  const safeRoute = resolveAllowedRoute(route);
  if (state.route === "voice" && safeRoute !== "voice") {
    cancelActiveRecorder();
  }
  const routeChanged = state.route !== safeRoute;
  state.route = safeRoute;
  if (pushHash && window.location.hash !== `#${safeRoute}`) {
    window.location.hash = `#${safeRoute}`;
  }
  if (!state.reportedTerminalStatus) state.ttsNotice = null;
  if (routeChanged) {
    state.confirmCancelOrderId = null;
    focusHeadingNextRender = true;
  }
  render();
  window.scrollTo({ top: 0, behavior: "auto" });
}

function clearInspectionMedia({ clearError = false } = {}) {
  imageSelectGen += 1;
  inspectReqSeq += 1;
  const prevUrl = state.inspectImage && state.inspectImage.previewUrl;
  state.inspectImage = null;
  state.inspectResult = null;
  state.busy.compress = false;
  state.busy.inspect = false;
  if (clearError) state.errors.inspect = null;
  if (prevUrl) {
    try {
      URL.revokeObjectURL(prevUrl);
    } catch {
      // Ignore revoke errors.
    }
  }
}

function currentInspectLotId() {
  const lots = state.harvests || [];
  const lot = lots.find((l) => l.id === state.inspectLotId) || lots[0] || null;
  return lot ? lot.id : null;
}

function cancelActiveRecorder() {
  recordingReqSeq += 1;
  activeRecorderContext = null;
  if (activeRecorder) {
    try {
      activeRecorder.cancel();
    } catch {
      // Ignore recorder cleanup errors.
    }
    activeRecorder = null;
  }
  state.voiceRecording = false;
  state.voiceSeconds = 0;
}

function clearRoleScopedMemory({ clearWorkspaceId = null } = {}) {
  sessionGeneration += 1;
  workspaceReqSeq += 1;
  voiceReqSeq += 1;
  inspectReqSeq += 1;
  buyerReqSeq += 1;
  cancelActiveRecorder();
  clearInspectionMedia({ clearError: true });
  state.inspectLotId = null;
  state.lotThumbnails = {};
  state.roleSwitchDialog = null;
  state.voiceResult = null;
  state.harvestForm = blankHarvestForm();
  state.editingDraftId = null;
  state.pendingHarvestSubmission = null;
  state.lastCreatedLotId = null;
  state.offlineDrafts = [];
  state.orderFormDrafts = {};
  state.buyerCreateDraft = null;
  state.buyerEditDrafts = {};
  state.contactFormDraft = blankContactFormDraft();
  state.harvests = [];
  state.harvestListSynced = false;
  state.buyers = [];
  state.orders = [];
  state.selectedLotId = null;
  state.confirmCancelOrderId = null;
  state.errors.voice = null;
  state.errors.harvestForm = null;
  state.errors.externalContact = null;
  state.notices.harvestForm = null;
  state.notices.externalContact = null;
  state.notices.localCleanup = null;
  state.busy.voice = false;
  state.busy.harvestSave = false;
  if (clearWorkspaceId) {
    removeWorkspaceThumbnails(clearWorkspaceId);
    recoveryStore.clearWorkspace(clearWorkspaceId);
    const prefix = `${clearWorkspaceId}::`;
    for (const k of Array.from(lotErrors.keys())) {
      if (k.startsWith(prefix)) lotErrors.delete(k);
    }
  }
  clearActiveProposalViewOnly({ keepErrors: true });
}

async function loadWorkspaceData({ targetLotId = null } = {}) {
  if (!state.session) return;
  const wsSeq = ++workspaceReqSeq;
  const wsId = state.session.workspace_id;
  const role = state.session.role;
  try {
    const [harvests, buyers, orders] = await Promise.all([
      api.listHarvests(),
      api.listBuyers(),
      api.listOrders(),
    ]);
    // Ignore superseded workspace refreshes after role/workspace changes.
    if (
      wsSeq !== workspaceReqSeq ||
      !state.session ||
      String(state.session.workspace_id) !== String(wsId) ||
      state.session.role !== role
    ) {
      return;
    }
    state.harvests = Array.isArray(harvests) ? harvests : [];
    state.harvestListSynced = true;
    state.buyers = Array.isArray(buyers) ? buyers : [];
    state.orders = Array.isArray(orders) ? orders : [];
    if (role === "farmer") {
      state.lotThumbnails = readWorkspaceThumbnails(wsId);
      await refreshDrafts();
    } else {
      state.lotThumbnails = {};
    }

    if (state.harvests.length > 0) {
      if (targetLotId && state.harvests.some((l) => l.id === targetLotId)) {
        state.selectedLotId = targetLotId;
      } else if (!state.selectedLotId || !state.harvests.some((l) => l.id === state.selectedLotId)) {
        state.selectedLotId = state.harvests[0].id;
      }
      if (!state.inspectLotId || !state.harvests.some((l) => l.id === state.inspectLotId)) {
        state.inspectLotId = state.selectedLotId;
      }
    } else {
      state.selectedLotId = null;
      state.inspectLotId = null;
    }

    if (role === "farmer" && state.selectedLotId) {
      const boundLotId = state.selectedLotId;
      const d = getDict(state.lang);
      // P3-09: Restore any write-ahead unresolved decision marker BEFORE rendering actionable controls.
      const markerState = recoveryStore.restoreUnresolvedMarkerForLot(
        wsId,
        boundLotId,
        d.decisionUncertainGuidance
      );
      if (markerState.status === "storage_unreadable") {
        setLotError(wsId, boundLotId, d.recoveryStorageError);
        syncActiveProposalView();
        return;
      }
      if (markerState.status === "restored") {
        setLotError(wsId, boundLotId, d.decisionUncertainGuidance);
        syncActiveProposalView();
        render();
        await refreshProposalById(markerState.marker.proposalId, {
          reason: "startup_marker",
          expectedLotId: boundLotId,
          workspaceId: wsId,
        });
        return;
      }
      if (
        recoveryStore.isProposingForLot(wsId, boundLotId) ||
        recoveryStore.hasActiveMutationForLot(wsId, boundLotId)
      ) {
        return;
      }
      // P3-01: Strictly look up the selected lot's authoritative in-memory (or lazily hydrated) ref.
      const ref = recoveryStore.getLotRef(wsId, boundLotId);
      if (!ref || !ref.proposalId) {
        syncActiveProposalView();
        return;
      }
      const existingEnt = recoveryStore.getEntity(wsId, boundLotId, ref.proposalId);
      if (existingEnt && existingEnt.phase === "reconciling" && existingEnt.activeRefreshSeq > 0) {
        return;
      }
      await refreshProposalById(ref.proposalId, {
        reason: "workspace",
        expectedLotId: boundLotId,
        workspaceId: wsId,
      });
    } else {
      clearActiveProposalViewOnly();
    }
  } catch (err) {
    if (wsSeq !== workspaceReqSeq) return;
    state.harvestListSynced = false;
    if (role === "farmer") {
      state.lotThumbnails = readWorkspaceThumbnails(wsId);
      await refreshDrafts();
    } else {
      state.lotThumbnails = {};
    }
    if (err instanceof ApiError && err.status === 401) return;
    state.errors.global = err.message || "Could not refresh server data.";
  }
}

function isDraftConfirmedForWorkspace(wsId, clientRequestId) {
  if (!wsId || !clientRequestId) return false;
  if (confirmedHarvestRequestIds.has(`${wsId}::${clientRequestId}`)) return true;
  const { map: confirms } = readHarvestConfirmations(wsId);
  if (Object.prototype.hasOwnProperty.call(confirms, clientRequestId)) return true;
  if ((state.harvests || []).some((l) => l && String(l.client_request_id) === String(clientRequestId))) {
    return true;
  }
  return false;
}

function isDraftReconciliationLocked(wsId, clientRequestId) {
  if (!wsId || !clientRequestId || state.harvestListSynced) return false;
  const { map: intents, error } = readHarvestSubmissionIntents(wsId);
  if (error) return true;
  return Object.prototype.hasOwnProperty.call(intents, clientRequestId);
}

async function refreshDrafts() {
  if (!state.session || state.session.role !== "farmer" || !state.session.workspace_id) {
    state.offlineDrafts = [];
    return;
  }
  const wsId = state.session.workspace_id;
  const rows = await listOfflineDrafts(wsId);
  const { map: confirms } = readHarvestConfirmations(wsId);
  const { map: intents, error: intentReadError } = readHarvestSubmissionIntents(wsId);
  const serverReqIds = new Set(
    (state.harvests || []).map((l) => (l && l.client_request_id ? String(l.client_request_id) : "")).filter(Boolean)
  );

  const visible = [];
  const cleanupTasks = [];

  for (const row of rows) {
    if (!row || !row.client_request_id) continue;
    const reqId = String(row.client_request_id);
    const isConfirmed =
      confirmedHarvestRequestIds.has(`${wsId}::${reqId}`) ||
      Object.prototype.hasOwnProperty.call(confirms, reqId) ||
      serverReqIds.has(reqId);

    if (isConfirmed) {
      confirmedHarvestRequestIds.add(`${wsId}::${reqId}`);
      cleanupTasks.push(
        deleteOfflineDraft(wsId, reqId).then((rm) => {
          if (rm && rm.ok) {
            removeHarvestConfirmation(wsId, reqId);
            removeHarvestSubmissionIntent(wsId, reqId);
          }
        })
      );
      continue;
    }

    const intentEntry =
      Object.prototype.hasOwnProperty.call(intents, reqId) && intents[reqId] ? intents[reqId] : null;
    const hasUncertainIntent = Boolean(
      intentReadError || intentEntry || row.sync_status === "ambiguous_unconfirmed"
    );

    if (hasUncertainIntent) {
      const immutablePayload =
        (intentEntry && intentEntry.submitted_payload) ||
        row.submitted_payload || {
          client_request_id: reqId,
          flower_type: row.flower_type || "marigold",
          total_kg: row.total_kg || "",
          storage_condition: row.storage_condition || "shaded",
          district: row.district || "",
          min_acceptable_price_per_kg: row.min_acceptable_price_per_kg || "",
          fallback_net_per_kg: row.fallback_net_per_kg || "0.00",
        };
      if (!state.harvestListSynced) {
        // P3-13: Intent exists, confirmation missing, server list unavailable -> lock submission!
        visible.push({
          ...row,
          sync_status: "reconciliation_required",
          submitted_payload: { ...immutablePayload },
        });
      } else {
        // Authoritative harvest list succeeded and found no matching UUID -> allow explicit exact retry.
        visible.push({
          ...row,
          sync_status: "ambiguous_unconfirmed",
          submitted_payload: { ...immutablePayload },
        });
      }
    } else {
      visible.push({ ...row, sync_status: "local_draft_unconfirmed" });
    }
  }

  state.offlineDrafts = visible;
  if (cleanupTasks.length > 0) {
    await Promise.allSettled(cleanupTasks);
  }
}

function renderShell(innerHtml) {
  const d = getDict(state.lang);
  const online = isOnline();
  const isFarmer = !state.session || state.session.role === "farmer";
  const showNav = !["welcome", "onboarding"].includes(state.route) && !(INFO_ROUTES.has(state.route) && !state.session);

  if (!showNav) return innerHtml;

  const mobileNavBtn = (route, tab, iconHtml, label, active) => `
    <button type="button" data-action="nav-tab" data-route="${route}" data-tab="${tab || ""}" ${active ? 'aria-current="page"' : ""}
      class="min-h-[56px] py-2 flex flex-col items-center justify-center gap-0.5 text-on-surface font-label ${
        active ? "border-t-4 border-primary font-semibold" : ""
      }">
      ${iconHtml}<span class="text-label-sm sm:text-label-md">${esc(label)}</span>
    </button>`;

  const sidebarNavBtn = (route, tab, iconHtml, label, active) => `
    <button type="button" data-action="nav-tab" data-route="${route}" data-tab="${tab || ""}" ${active ? 'aria-current="page"' : ""}
      class="min-h-[48px] w-full px-3.5 py-2.5 rounded-lg flex items-center gap-3 text-left font-label text-label-md transition-colors ${
        active
          ? "bg-primary text-on-primary font-semibold"
          : "text-on-surface hover:bg-surface/60"
      }">
      ${iconHtml}<span>${esc(label)}</span>
    </button>`;

  const navItems = [
    ...(isFarmer ? [["home", "", icons.home(), d.navHome, state.route === "home" || state.route === "audit"]] : []),
    ["harvests", "harvests", icons.flower(), d.navHarvests, state.route === "harvests" && state.hoTab !== "orders"],
    ["harvests", "orders", icons.orders(), d.navOrders, state.route === "harvests" && state.hoTab === "orders"],
    ["buyer", "", icons.shield(), d.navBuyer, state.route === "buyer"],
  ];

  return `<div class="min-h-screen w-full max-w-[1440px] mx-auto flex flex-col lg:grid lg:grid-cols-[260px_minmax(0,1fr)] relative">
    <aside class="hidden lg:flex lg:flex-col lg:sticky lg:top-0 lg:h-screen bg-surface-container border-r border-outline/25 p-5 justify-between gap-6">
      <div class="flex flex-col gap-5">
        <button type="button" data-action="nav" data-route="${isFarmer ? "home" : "buyer"}" class="flex items-center gap-3 text-left min-h-[48px]">
          ${logoSvg("w-9 h-9 text-primary shrink-0", "fill-surface")}
          <span>
            <span class="font-display text-title-md text-primary leading-tight block">${esc(d.brand)}</span>
            <span class="font-label text-label-sm text-on-surface-variant block">${esc(isFarmer ? d.farmerView : d.buyerDemo)}</span>
          </span>
        </button>

        <nav aria-label="${esc(d.primaryNavLabel)}" class="flex flex-col gap-1.5">
          ${navItems.map(([r, tab, ic, lbl, act]) => sidebarNavBtn(r, tab, ic, lbl, act)).join("")}
          <button type="button" data-action="nav" data-route="settings" ${state.route === "settings" ? 'aria-current="page"' : ""}
            class="min-h-[48px] w-full px-3.5 py-2.5 rounded-lg flex items-center gap-3 text-left font-label text-label-md transition-colors ${
              state.route === "settings" ? "bg-primary text-on-primary font-semibold" : "text-on-surface hover:bg-surface/60"
            }">
            ${icons.settings("w-5 h-5")}<span>${esc(d.settings)}</span>
          </button>
        </nav>
      </div>

      <div class="border-t border-outline/20 pt-4 flex flex-col gap-2 font-label text-label-sm text-on-surface-variant">
        ${
          !online
            ? `<span role="status" class="inline-flex items-center gap-1.5 text-risk-uncertain font-medium">
                 <span class="w-2 h-2 rounded-full bg-risk-uncertain"></span>
                 <span>${esc(d.reconnecting)}</span>
               </span>`
            : ""
        }
        <span>${esc(d.lotsCount((state.harvests || []).length))}</span>
        <div class="flex flex-wrap gap-x-3 gap-y-1 pt-1">
          <button type="button" data-action="nav" data-route="how-it-works" class="text-primary underline underline-offset-4 text-left">${esc(d.infoHowItWorks.shortLabel)}</button>
          <button type="button" data-action="nav" data-route="how-to-use" class="text-primary underline underline-offset-4 text-left">${esc(d.infoHowToUse.shortLabel)}</button>
          <button type="button" data-action="nav" data-route="privacy" class="text-primary underline underline-offset-4 text-left">${esc(d.infoPrivacy.shortLabel)}</button>
          <button type="button" data-action="nav" data-route="terms" class="text-primary underline underline-offset-4 text-left">${esc(d.infoTerms.shortLabel)}</button>
          <button type="button" data-action="nav" data-route="cancellation-policy" class="text-primary underline underline-offset-4 text-left">${esc(d.infoCancellation.shortLabel)}</button>
        </div>
      </div>
    </aside>

    <div class="flex flex-col min-w-0 flex-1">
      <header class="sticky top-0 z-20 bg-surface border-b border-outline/25 px-4 md:px-6 lg:px-8 py-3 flex flex-col gap-2">
        <div class="flex items-center justify-between gap-2">
          <button type="button" data-action="nav" data-route="${isFarmer ? "home" : "buyer"}" class="flex lg:hidden items-center gap-2.5 text-left min-h-[48px]">
            ${logoSvg("w-8 h-8 text-primary shrink-0", "fill-surface")}
            <span>
              <span class="font-display text-title-md text-primary leading-tight block">${esc(d.brand)}</span>
              <span class="font-label text-label-sm text-on-surface-variant block">${esc(isFarmer ? d.farmerView : d.buyerDemo)}</span>
            </span>
          </button>
          <div class="hidden lg:flex items-center gap-3 font-label text-label-sm text-on-surface-variant">
            <span class="px-2.5 py-1 rounded-full bg-surface-container text-on-surface font-medium">${esc(isFarmer ? d.farmerView : d.buyerDemo)}</span>
            ${
              !online
                ? `<span role="status" class="px-2.5 py-1 rounded-full bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain font-medium">${esc(d.reconnecting)}</span>`
                : ""
            }
          </div>
          <div class="flex items-center gap-1.5">
            <button type="button" data-action="toggle-lang" class="min-h-[48px] px-3 rounded-lg bg-surface-container border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center">${esc(d.switchLangLabel)}</button>
            <button type="button" data-action="nav" data-route="settings" aria-label="${esc(d.settings)}" class="min-h-[48px] min-w-[48px] lg:hidden rounded-lg bg-surface-container border border-outline/30 flex items-center justify-center text-on-surface">
              ${icons.settings("w-5 h-5")}
            </button>
          </div>
        </div>
        ${
          !online
            ? `<div role="status" class="flex lg:hidden items-center gap-1.5 text-risk-uncertain font-label text-label-sm font-medium">
                 <span class="w-2 h-2 rounded-full bg-risk-uncertain"></span>
                 <span>${esc(d.reconnecting)}</span>
               </div>`
            : ""
        }
        ${
          state.sessionBanner
            ? `<div role="alert" class="rounded-lg bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain px-3 py-2 flex flex-wrap items-center justify-between gap-2 font-label text-label-sm">
                 <span>${esc(state.sessionBanner)}</span>
                 <button type="button" data-action="start-demo-session" class="min-h-[48px] px-3 rounded-md bg-primary text-on-primary font-label text-label-sm">${esc(d.newDemoSession)}</button>
               </div>`
            : ""
        }
        ${
          state.errors.global
            ? `<div role="alert" class="rounded-lg bg-risk-high-container text-on-risk-high-container border border-risk-high px-3 py-2 font-label text-label-sm">${esc(state.errors.global)}</div>`
            : ""
        }
      </header>

      <main id="main-content" class="flex-1 px-4 md:px-6 lg:px-8 pt-5 pb-28 lg:pb-10">
        ${innerHtml}
      </main>
    </div>

    ${
      state.roleSwitchDialog
        ? `<div class="fixed inset-0 z-50 bg-on-surface/50 flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="role-switch-dialog-title">
             <div class="w-full max-w-sm rounded-xl bg-surface border border-outline/40 p-5 flex flex-col gap-4 shadow-lg">
               <h2 id="role-switch-dialog-title" class="font-display text-title-lg text-primary">${esc(d.roleSwitchDialogTitle)}</h2>
               <p class="font-body text-body-md text-on-surface">${esc(d.roleSwitchDialogBody)}</p>
               <div class="flex flex-wrap justify-end gap-2">
                 <button type="button" data-action="role-switch-cancel" class="min-h-[48px] px-4 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-md">${esc(d.roleSwitchCancelBtn)}</button>
                 <button type="button" data-action="role-switch-confirm" ${state.busy.role ? "disabled" : ""} class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-md disabled:opacity-60">${esc(state.busy.role ? d.roleSwitching : d.roleSwitchConfirmBtn)}</button>
               </div>
             </div>
           </div>`
        : ""
    }

    <nav aria-label="${esc(d.primaryNavLabel)}" class="lg:hidden fixed bottom-0 left-0 right-0 z-20 bg-surface-container border-t border-outline/40 grid ${isFarmer ? "grid-cols-4" : "grid-cols-3"}">
      ${navItems.map(([r, tab, ic, lbl, act]) => mobileNavBtn(r, tab, ic, lbl, act)).join("")}
    </nav>
  </div>`;
}

const ctx = { isOnline };

function captureFocusState() {
  try {
    const active = document.activeElement;
    if (!active || !appEl || (typeof appEl.contains === "function" && !appEl.contains(active))) {
      return null;
    }
    const form = typeof active.closest === "function" ? active.closest("form") : null;
    return {
      id: active.id || null,
      name: active.name || null,
      action: typeof active.getAttribute === "function" ? active.getAttribute("data-action") : null,
      formId: form && form.id ? form.id : null,
      formLotId: form && typeof form.getAttribute === "function" ? form.getAttribute("data-lot-id") : null,
      formBuyerId: form && typeof form.getAttribute === "function" ? form.getAttribute("data-buyer-id") : null,
      selectionStart: typeof active.selectionStart === "number" ? active.selectionStart : null,
      selectionEnd: typeof active.selectionEnd === "number" ? active.selectionEnd : null,
    };
  } catch {
    return null;
  }
}

function restoreFocusState(saved, shouldFocusHeading, explicitSelector) {
  try {
    if (explicitSelector && typeof appEl.querySelector === "function") {
      const explicitTarget = appEl.querySelector(explicitSelector);
      if (explicitTarget && typeof explicitTarget.focus === "function") {
        explicitTarget.focus({ preventScroll: true });
        return;
      }
    }
    if (shouldFocusHeading && typeof appEl.querySelector === "function") {
      const h1 = appEl.querySelector("h1");
      if (h1 && typeof h1.focus === "function") {
        if (typeof h1.setAttribute === "function") h1.setAttribute("tabindex", "-1");
        h1.focus({ preventScroll: true });
        return;
      }
    }
    if (!saved || typeof appEl.querySelector !== "function") return;
    let target = null;
    if (saved.id) target = document.getElementById(saved.id);
    if (!target && saved.name) {
      if (saved.formLotId) {
        target = appEl.querySelector(`form[data-lot-id="${saved.formLotId}"] [name="${saved.name}"]`);
      } else if (saved.formBuyerId) {
        target = appEl.querySelector(`form[data-buyer-id="${saved.formBuyerId}"] [name="${saved.name}"]`);
      } else if (saved.formId) {
        target = appEl.querySelector(`#${saved.formId} [name="${saved.name}"]`);
      }
    }
    if (!target && saved.action) {
      target = appEl.querySelector(`[data-action="${saved.action}"]`);
    }
    if (target && typeof target.focus === "function") {
      target.focus({ preventScroll: true });
      if (
        saved.selectionStart !== null &&
        typeof target.setSelectionRange === "function" &&
        (target.type === "text" || target.type === "tel" || target.type === "search")
      ) {
        target.setSelectionRange(saved.selectionStart, saved.selectionEnd ?? saved.selectionStart);
      }
    }
  } catch {
    // Ignore focus restoration errors in non-DOM test environments.
  }
}

function render() {
  const d = getDict(state.lang);
  document.documentElement.lang = state.lang;
  const skipLink = typeof document.getElementById === "function" ? document.getElementById("skip-link") : null;
  if (skipLink) skipLink.textContent = d.skipToContent;
  state.route = resolveAllowedRoute(state.route);
  syncActiveProposalView();
  const shouldFocusHeading = focusHeadingNextRender;
  focusHeadingNextRender = false;
  const explicitFocusSelector = pendingFocusSelector;
  pendingFocusSelector = null;
  const savedFocus = shouldFocusHeading || explicitFocusSelector ? null : captureFocusState();
  let body = "";
  switch (state.route) {
    case "welcome":
      body = renderWelcome(state, ctx);
      break;
    case "onboarding":
      body = renderOnboarding(state);
      break;
    case "home":
      body = renderHome(state);
      break;
    case "voice":
      body = renderVoice(state);
      break;
    case "inspect":
      body = renderInspection(state);
      break;
    case "harvests":
      body = renderHarvestsOrders(state);
      break;
    case "buyer":
      body = renderBuyer(state);
      break;
    case "audit":
      body = renderExplainability(state);
      break;
    case "settings":
      body = renderSettings(state, ctx);
      break;
    case "how-it-works":
    case "how-to-use":
    case "privacy":
    case "terms":
    case "cancellation-policy":
      body = renderInfoPage(state, state.route);
      break;
    default:
      body = renderWelcome(state, ctx);
  }
  appEl.innerHTML = renderShell(body);
  bindDynamicInputs();
  restoreFocusState(savedFocus, shouldFocusHeading, explicitFocusSelector);
}

function bindDynamicInputs() {
  const harvestForm = document.getElementById("harvest-form");
  if (harvestForm) {
    harvestForm.addEventListener("input", (ev) => {
      const target = ev.target;
      if (target && target.name && target.name in state.harvestForm) {
        state.harvestForm[target.name] = target.value;
      }
    });
    harvestForm.addEventListener("change", (ev) => {
      const target = ev.target;
      if (target && target.name && target.name in state.harvestForm) {
        state.harvestForm[target.name] = target.value;
      }
    });
    harvestForm.addEventListener("submit", handleHarvestSubmit);
  }

  const voiceFileInput = document.getElementById("voice-file-input");
  if (voiceFileInput) {
    voiceFileInput.addEventListener("change", (ev) => {
      const file = ev.target.files && ev.target.files[0];
      if (file) handleVoiceUpload(file, file.name);
    });
  }

  const cameraInput = document.getElementById("inspect-camera-input");
  if (cameraInput) cameraInput.addEventListener("change", handleInspectFilePick);
  const galleryInput = document.getElementById("inspect-gallery-input");
  if (galleryInput) galleryInput.addEventListener("change", handleInspectFilePick);

  const externalContactDetails = document.getElementById("external-contact-details");
  if (externalContactDetails) {
    externalContactDetails.addEventListener("toggle", () => {
      if (!state.contactFormDraft) state.contactFormDraft = blankContactFormDraft();
      state.contactFormDraft.open = Boolean(externalContactDetails.open);
    });
  }

  const externalContactForm = document.getElementById("external-contact-form");
  if (externalContactForm) {
    const syncExternalContactDraft = (ev) => {
      const target = ev.target;
      if (!target || !target.name) return;
      if (!state.contactFormDraft) state.contactFormDraft = blankContactFormDraft();
      state.contactFormDraft.open = true;
      state.contactFormDraft.values[target.name] = target.value;
      if (state.contactFormDraft.errors && state.contactFormDraft.errors[target.name]) {
        delete state.contactFormDraft.errors[target.name];
      }
    };
    externalContactForm.addEventListener("input", syncExternalContactDraft);
    externalContactForm.addEventListener("change", syncExternalContactDraft);
    externalContactForm.addEventListener("submit", handleExternalContactCreate);
  }

  const buyerCreateForm = document.getElementById("buyer-create-form");
  if (buyerCreateForm) {
    const syncBuyerCreate = (ev) => {
      const target = ev.target;
      if (!target || !target.name) return;
      if (!state.buyerCreateDraft) state.buyerCreateDraft = {};
      state.buyerCreateDraft[target.name] = target.type === "checkbox" ? Boolean(target.checked) : target.value;
    };
    buyerCreateForm.addEventListener("input", syncBuyerCreate);
    buyerCreateForm.addEventListener("change", syncBuyerCreate);
    buyerCreateForm.addEventListener("submit", handleBuyerCreate);
  }

  document.querySelectorAll(".buyer-edit-form").forEach((form) => {
    const buyerId = form.getAttribute("data-buyer-id");
    const syncBuyerEdit = (ev) => {
      const target = ev.target;
      if (!buyerId || !target || !target.name) return;
      if (!state.buyerEditDrafts[buyerId]) state.buyerEditDrafts[buyerId] = {};
      state.buyerEditDrafts[buyerId][target.name] =
        target.type === "checkbox" ? Boolean(target.checked) : target.value;
    };
    form.addEventListener("input", syncBuyerEdit);
    form.addEventListener("change", syncBuyerEdit);
    form.addEventListener("submit", handleBuyerUpdate);
  });

  document.querySelectorAll(".place-order-form").forEach((form) => {
    const lotId = form.getAttribute("data-lot-id");
    const syncOrderDraft = (ev, { rerender = false } = {}) => {
      const target = ev.target;
      if (!lotId || !target || !target.name) return;
      if (!state.orderFormDrafts[lotId]) state.orderFormDrafts[lotId] = {};
      // Preserve the currently displayed buyer_id when quantity changes so an explicit
      // commercial intent survives subsequent server refreshes even if that buyer becomes ineligible.
      if (target.name === "quantity_kg" && !state.orderFormDrafts[lotId].buyer_id) {
        const sel = form.querySelector("select[name='buyer_id']");
        if (sel && sel.value) state.orderFormDrafts[lotId].buyer_id = sel.value;
      }
      state.orderFormDrafts[lotId][target.name] = target.value;
      if (rerender || target.name === "buyer_id") {
        render();
      }
    };
    form.addEventListener("input", (ev) => syncOrderDraft(ev, { rerender: false }));
    form.addEventListener("change", (ev) => syncOrderDraft(ev, { rerender: true }));
    form.addEventListener("submit", handlePlaceOrder);
  });
}

async function handleStartDemoSession() {
  state.busy.session = true;
  state.errors.session = null;
  state.sessionBanner = null;
  render();
  try {
    const prevWsId = state.session ? state.session.workspace_id : null;
    const res = await api.createDemoSession("farmer");
    if (prevWsId && prevWsId !== res.workspace_id) {
      recoveryStore.clearWorkspace(prevWsId);
    }
    state.session = {
      workspace_id: res.workspace_id,
      role: res.role,
      mode: res.mode,
      expires_at: res.expires_at,
    };
    state.errors = {};
    state.notices = {};
    state.lastCancelledByBuyer = false;
    state.lastCancelledLotId = null;
    clearRoleScopedMemory({ clearWorkspaceId: prevWsId && prevWsId !== res.workspace_id ? prevWsId : null });
    await refreshDrafts();
    await loadWorkspaceData();
    navigate(state.onboarded ? "home" : "onboarding");
  } catch (err) {
    state.errors.session = err.message || "Session creation failed.";
  } finally {
    state.busy.session = false;
    render();
  }
}

async function handleSwitchRole(targetRole, { goHome = false, targetLotId = null, stayOnOrders = false } = {}) {
  if (!state.session || state.busy.role) return;
  state.busy.role = true;
  state.errors.buyer = null;
  state.errors.orders = null;
  state.notices.buyer = null;
  render();
  try {
    const res = await api.switchDemoRole(targetRole);
    const keepCancelledLot = targetLotId || (res.role === "farmer" ? state.lastCancelledLotId : null);
    state.session = {
      workspace_id: res.workspace_id,
      role: res.role,
      mode: res.mode,
      expires_at: res.expires_at,
    };
    clearRoleScopedMemory();
    await refreshDrafts();
    await loadWorkspaceData({ targetLotId: keepCancelledLot });
    if (res.role === "buyer" && stayOnOrders) {
      state.hoTab = "orders";
      state.confirmCancelOrderId = null;
      navigate("harvests");
    } else if (res.role === "buyer") {
      navigate("buyer");
    } else if (goHome) {
      navigate("home");
    } else {
      navigate(resolveAllowedRoute(state.route));
    }
  } catch (err) {
    state.errors.buyer = err.message || "Could not switch role.";
  } finally {
    state.busy.role = false;
    render();
  }
}

async function handleVoiceStart() {
  if (!state.session || state.session.role !== "farmer") return;
  cancelActiveRecorder();
  // P3-03 / P3-04: Capture verified identity, session generation, and recording/voice sequence
  // before requesting microphone permission.
  const recSeq = ++recordingReqSeq;
  voiceReqSeq += 1;
  const capturedWsId = state.session.workspace_id;
  const capturedRole = state.session.role;
  const capturedSessionGen = sessionGeneration;

  state.harvestForm = blankHarvestForm();
  state.editingDraftId = null;
  state.pendingHarvestSubmission = null;
  state.errors.voice = null;
  state.errors.harvestForm = null;
  state.notices.harvestForm = null;
  state.voiceResult = null;
  state.busy.voice = false;

  const isRecordingContextValid = () =>
    Boolean(
      recSeq === recordingReqSeq &&
        sessionGeneration === capturedSessionGen &&
        state.session &&
        state.session.role === "farmer" &&
        state.session.role === capturedRole &&
        String(state.session.workspace_id) === String(capturedWsId)
    );

  try {
    const rec = await startAudioRecording({
      maxSeconds: 25,
      isStillValid: isRecordingContextValid,
      onTick: (sec) => {
        if (!isRecordingContextValid()) return;
        state.voiceSeconds = sec;
        const badge = appEl.querySelector("[data-action='voice-stop']")?.previousElementSibling;
        if (badge) badge.textContent = `${getDict(state.lang).recording} ${sec.toFixed(1)}s`;
      },
      onAutoStop: async () => {
        if (activeRecorder && state.voiceRecording && isRecordingContextValid()) {
          const stopped = await activeRecorder.stop();
          activeRecorder = null;
          activeRecorderContext = null;
          state.voiceRecording = false;
          if (isRecordingContextValid()) {
            await handleVoiceUpload(stopped.blob, stopped.filename);
          }
        }
      },
    });
    if (!rec || !isRecordingContextValid()) {
      if (rec) {
        try {
          rec.cancel();
        } catch {
          // Ignore cleanup errors.
        }
      }
      return;
    }
    activeRecorder = rec;
    activeRecorderContext = {
      recSeq,
      wsId: capturedWsId,
      role: capturedRole,
      sessionGen: capturedSessionGen,
    };
    state.voiceRecording = true;
    state.voiceSeconds = 0;
    render();
  } catch (err) {
    if (!isRecordingContextValid()) return;
    const d = getDict(state.lang);
    const code = err && err.code;
    state.errors.voice =
      code === "unsupported_format"
        ? d.micUnsupportedFormat
        : code === "start_failed"
          ? d.micStartFailed
          : d.micDenied;
    render();
  }
}

async function handleVoiceStop() {
  if (!activeRecorder) return;
  const ctxSnap = activeRecorderContext;
  const rec = await activeRecorder.stop();
  activeRecorder = null;
  activeRecorderContext = null;
  state.voiceRecording = false;
  if (
    !ctxSnap ||
    ctxSnap.recSeq !== recordingReqSeq ||
    ctxSnap.sessionGen !== sessionGeneration ||
    !state.session ||
    state.session.role !== "farmer" ||
    String(state.session.workspace_id) !== String(ctxSnap.wsId)
  ) {
    render();
    return;
  }
  await handleVoiceUpload(rec.blob, rec.filename);
}

async function handleVoiceUpload(blob, filename) {
  if (!state.session || state.session.role !== "farmer") return;
  const vSeq = ++voiceReqSeq;
  const wsId = state.session.workspace_id;
  const capturedRole = state.session.role;
  const capturedSessionGen = sessionGeneration;
  // P3-04: Every new voice extraction starts a fresh, independent draft bound by UUID + voiceReqSeq.
  const targetForm = blankHarvestForm();
  const capturedDraftId = targetForm.client_request_id;
  state.harvestForm = targetForm;
  state.editingDraftId = null;
  state.pendingHarvestSubmission = null;
  state.busy.voice = true;
  state.errors.voice = null;
  state.errors.harvestForm = null;
  state.notices.harvestForm = null;
  state.voiceResult = null;
  render();

  const isExtractionStillBound = () =>
    Boolean(
      vSeq === voiceReqSeq &&
        sessionGeneration === capturedSessionGen &&
        state.session &&
        state.session.role === "farmer" &&
        state.session.role === capturedRole &&
        String(state.session.workspace_id) === String(wsId) &&
        !state.busy.harvestSave &&
        !state.pendingHarvestSubmission &&
        state.harvestForm &&
        String(state.harvestForm.client_request_id) === String(capturedDraftId)
    );

  try {
    const res = await api.voiceSttExtract(blob, filename, {
      languageHint: state.speechLang || "bn",
      includeTts: state.audioEnabled,
      ttsContainer: "mp3",
    });
    if (!isExtractionStillBound()) {
      return;
    }
    state.voiceResult = res;
    const draft = res.draft || {};
    const updated = { ...blankHarvestForm(), client_request_id: capturedDraftId };
    if (draft.flower_type) updated.flower_type = draft.flower_type;
    if (draft.total_kg !== null && draft.total_kg !== undefined && String(draft.total_kg).trim() !== "") {
      updated.total_kg = String(draft.total_kg);
    }
    if (draft.storage_condition) updated.storage_condition = draft.storage_condition;
    if (draft.district !== null && draft.district !== undefined && String(draft.district).trim() !== "") {
      updated.district = String(draft.district);
    }
    if (
      draft.min_acceptable_price_per_kg !== null &&
      draft.min_acceptable_price_per_kg !== undefined &&
      String(draft.min_acceptable_price_per_kg).trim() !== ""
    ) {
      updated.min_acceptable_price_per_kg = String(draft.min_acceptable_price_per_kg);
    }
    if (
      draft.fallback_net_per_kg !== null &&
      draft.fallback_net_per_kg !== undefined &&
      String(draft.fallback_net_per_kg).trim() !== ""
    ) {
      updated.fallback_net_per_kg = String(draft.fallback_net_per_kg);
    }
    state.harvestForm = updated;
  } catch (err) {
    if (!isExtractionStillBound()) return;
    state.errors.voice = err.message || "Voice extraction failed. Fill manually below.";
  } finally {
    if (isExtractionStillBound()) {
      state.busy.voice = false;
      render();
    }
  }
}

function validateHarvestForm(f) {
  const d = getDict(state.lang);
  if (!f.flower_type) return d.valFlowerRequired;
  if (!isDecimalPositive(f.total_kg) || !hasMaxDecimals(f.total_kg, 3)) {
    return d.valQtyInvalid;
  }
  if (!f.storage_condition) return d.valStorageRequired;
  if (!String(f.district || "").trim()) return d.valDistrictRequired;
  if (!isDecimalNonNegative(f.min_acceptable_price_per_kg) || !hasMaxDecimals(f.min_acceptable_price_per_kg, 2)) {
    return d.valMinPriceInvalid;
  }
  const fb = f.fallback_net_per_kg === "" ? "0.00" : f.fallback_net_per_kg;
  if (!isDecimalNonNegative(fb) || !hasMaxDecimals(fb, 2)) {
    return d.valFallbackInvalid;
  }
  return null;
}

async function submitHarvestPayload(payload) {
  const d = getDict(state.lang);
  const wsId = state.session && state.session.workspace_id;
  if (!state.session || state.session.role !== "farmer" || !wsId) return;
  if (!payload || !payload.client_request_id) return;

  // P3-13 Handler-level reconciliation guard: block if confirmed OR unreconciled while server list unsynced.
  if (isDraftConfirmedForWorkspace(wsId, payload.client_request_id)) {
    state.pendingHarvestSubmission = null;
    state.editingDraftId = null;
    state.harvestForm = blankHarvestForm();
    state.notices.harvestForm = d.harvestSavedMsg;
    state.errors.harvestForm = null;
    await refreshDrafts();
    render();
    return;
  }
  if (isDraftReconciliationLocked(wsId, payload.client_request_id)) {
    state.errors.harvestForm = d.draftReconcileRequired;
    render();
    return;
  }

  // P3-13 Step 1: Persist & verify submission intent BEFORE POST. Abort if persistence fails!
  const intentRes = persistHarvestSubmissionIntent(wsId, payload);
  if (!intentRes.ok) {
    state.errors.harvestForm = d.draftIntentPersistFailed;
    render();
    return;
  }

  state.busy.harvestSave = true;
  state.errors.harvestForm = null;
  state.notices.harvestForm = null;
  state.notices.localCleanup = null;
  render();

  let confirmedLot = null;
  try {
    const lot = await api.createHarvest(payload);
    if (!state.session || String(state.session.workspace_id) !== String(wsId)) return;
    if (!lot || !lot.id) {
      throw new Error("Server returned an invalid harvest registration response.");
    }
    confirmedLot = lot;
  } catch (err) {
    if (!state.session || String(state.session.workspace_id) !== String(wsId)) return;
    if (err instanceof ApiError && err.networkError) {
      const immutablePayload = { ...payload };
      try {
        await saveOfflineDraft(wsId, {
          ...immutablePayload,
          sync_status: "ambiguous_unconfirmed",
          submitted_payload: immutablePayload,
        });
      } catch {
        // Submission intent remains persisted in localStorage for reconciliation.
      }
      state.pendingHarvestSubmission = {
        client_request_id: immutablePayload.client_request_id,
        submitted_payload: immutablePayload,
      };
      state.harvestForm = { ...immutablePayload };
      await refreshDrafts();
      state.errors.harvestForm = `${err.message} ${d.ambiguousDraftNotice}`;
    } else {
      // Definitive non-network error (e.g. 422/409): clear intent if not confirmed.
      if (!(err instanceof ApiError && err.status === 409)) {
        removeHarvestSubmissionIntent(wsId, payload.client_request_id);
      }
      state.errors.harvestForm = err.message || "Could not save harvest.";
    }
    state.busy.harvestSave = false;
    render();
    return;
  }

  // P3-13 Step 2: Record workspace-scoped confirmation BEFORE attempting IndexedDB deletion.
  confirmedHarvestRequestIds.add(`${wsId}::${payload.client_request_id}`);
  const confirmRes = persistHarvestConfirmation(wsId, payload.client_request_id, confirmedLot.id);
  if (confirmRes.ok) {
    removeHarvestSubmissionIntent(wsId, payload.client_request_id);
  } else {
    // Step 8: If confirmation persistence fails, preserve the earlier submission-intent record.
    state.notices.localCleanup = d.localCleanupWarning;
  }

  state.lastCreatedLotId = confirmedLot.id;
  state.selectedLotId = confirmedLot.id;
  state.inspectLotId = confirmedLot.id;
  if (!state.harvests.some((l) => String(l.id) === String(confirmedLot.id))) {
    state.harvests = [confirmedLot, ...state.harvests];
  }
  state.notices.harvestForm = d.harvestSavedMsg;
  state.errors.harvestForm = null;
  state.pendingHarvestSubmission = null;
  state.editingDraftId = null;
  state.harvestForm = blankHarvestForm();
  state.busy.harvestSave = false;
  render();

  // Separate local housekeeping: remove confirmation ONLY after successful IndexedDB deletion.
  try {
    const rm = await deleteOfflineDraft(wsId, payload.client_request_id);
    if (rm && rm.ok) {
      removeHarvestConfirmation(wsId, payload.client_request_id);
      removeHarvestSubmissionIntent(wsId, payload.client_request_id);
    } else {
      state.notices.localCleanup = d.localCleanupWarning;
    }
  } catch {
    state.notices.localCleanup = d.localCleanupWarning;
  }
  await refreshDrafts();
  await loadWorkspaceData({ targetLotId: confirmedLot.id });
  render();
}

async function handleHarvestSubmit(ev) {
  ev.preventDefault();
  if (!state.session || state.session.role !== "farmer") return;

  if (state.pendingHarvestSubmission && state.pendingHarvestSubmission.submitted_payload) {
    await submitHarvestPayload(state.pendingHarvestSubmission.submitted_payload);
    return;
  }

  const f = state.harvestForm;
  const valErr = validateHarvestForm(f);
  if (valErr) {
    state.errors.harvestForm = valErr;
    state.notices.harvestForm = null;
    render();
    return;
  }

  const payload = {
    client_request_id: f.client_request_id || crypto.randomUUID(),
    flower_type: f.flower_type,
    total_kg: String(f.total_kg).trim(),
    storage_condition: f.storage_condition,
    district: String(f.district).trim(),
    min_acceptable_price_per_kg: String(f.min_acceptable_price_per_kg).trim(),
    fallback_net_per_kg: String(f.fallback_net_per_kg === "" ? "0.00" : f.fallback_net_per_kg).trim(),
  };
  // P3-04: Manual submission takes precedence — invalidate pending extraction without changing UUID.
  voiceReqSeq += 1;
  state.busy.voice = false;
  await submitHarvestPayload(payload);
}

async function handleSaveDraftOffline() {
  const d = getDict(state.lang);
  const wsId = state.session && state.session.workspace_id;
  if (!state.session || state.session.role !== "farmer" || !wsId) return;
  if (state.pendingHarvestSubmission) return;

  // P3-07: Preserve saved record with its UUID; on successful save (both new drafts and
  // edits of existing drafts), clear editingDraftId and initialize a new working form
  // with a fresh UUID. Never rotate IDs on failed saves.
  const isEditing =
    state.editingDraftId && String(state.editingDraftId) === String(state.harvestForm.client_request_id);
  const draftId = isEditing ? state.editingDraftId : state.harvestForm.client_request_id || crypto.randomUUID();

  try {
    await saveOfflineDraft(wsId, {
      ...state.harvestForm,
      client_request_id: draftId,
      sync_status: "local_draft_unconfirmed",
      submitted_payload: null,
    });
    await refreshDrafts();
    voiceReqSeq += 1;
    cancelActiveRecorder();
    state.busy.voice = false;
    state.editingDraftId = null;
    state.harvestForm = blankHarvestForm();
    state.notices.harvestForm = d.draftSavedMsg;
    state.errors.harvestForm = null;
  } catch (err) {
    state.errors.harvestForm = err.message || "Could not save offline draft.";
    state.notices.harvestForm = null;
  }
  render();
}

async function handleInspectFilePick(ev) {
  if (!state.session || state.session.role !== "farmer") return;
  const file = ev.target.files && ev.target.files[0];
  if (!file) return;
  const capturedLotId = currentInspectLotId();
  if (!capturedLotId) return;

  // P3-08: Increment generation, clear previous image/preview/result synchronously,
  // revoke previous Blob URL AFTER removing from active state, and disable inspection until ready.
  clearInspectionMedia({ clearError: true });
  const capturedGen = imageSelectGen;
  const capturedWsId = state.session.workspace_id;
  const capturedSessionGen = sessionGeneration;

  state.busy.compress = true;
  render();

  const isImageStillOwned = () =>
    Boolean(
      capturedGen === imageSelectGen &&
        capturedSessionGen === sessionGeneration &&
        state.session &&
        state.session.role === "farmer" &&
        String(state.session.workspace_id) === String(capturedWsId) &&
        String(currentInspectLotId()) === String(capturedLotId)
    );

  try {
    const compressed = await compressImageToJpeg(file, { maxDim: 1280, quality: 0.82 });
    if (!isImageStillOwned()) {
      if (compressed && compressed.previewUrl) {
        try {
          URL.revokeObjectURL(compressed.previewUrl);
        } catch {
          // Ignore revoke errors.
        }
      }
      return;
    }
    state.inspectImage = {
      ...compressed,
      lotId: capturedLotId,
      selectionGen: capturedGen,
    };
  } catch (err) {
    if (!isImageStillOwned()) return;
    state.errors.inspect = err.message || "Could not read or compress selected image.";
    state.inspectImage = null;
  } finally {
    if (isImageStillOwned()) {
      state.busy.compress = false;
      render();
    }
  }
}

async function handleRunInspection() {
  if (!state.session || state.session.role !== "farmer") return;
  if (state.busy.compress || state.busy.inspect) return;
  const lots = state.harvests || [];
  const lot = lots.find((l) => l.id === state.inspectLotId) || lots[0];
  const img = state.inspectImage;
  if (!lot || !img) return;
  // P3-08: Refuse submission if image does not belong to current harvest and selection generation.
  if (String(img.lotId) !== String(lot.id) || img.selectionGen !== imageSelectGen) return;

  const iSeq = ++inspectReqSeq;
  const capturedGen = imageSelectGen;
  const capturedSessionGen = sessionGeneration;
  const capturedWsId = state.session.workspace_id;
  const capturedLotId = lot.id;
  const capturedLotVersion = lot.version;
  const capturedImageId = img.imageId;

  state.busy.inspect = true;
  state.errors.inspect = null;
  render();

  const isInspectionStillValid = () =>
    Boolean(
      iSeq === inspectReqSeq &&
        capturedGen === imageSelectGen &&
        capturedSessionGen === sessionGeneration &&
        state.session &&
        state.session.role === "farmer" &&
        String(state.session.workspace_id) === String(capturedWsId) &&
        String(currentInspectLotId()) === String(capturedLotId) &&
        state.inspectImage &&
        state.inspectImage.imageId === capturedImageId
    );

  try {
    const res = await api.inspectHarvest(
      capturedLotId,
      img.blob,
      img.filename,
      capturedLotVersion
    );
    if (!isInspectionStillValid()) {
      return;
    }
    state.inspectResult = res;
    // UX-04: Persist a tiny farmer-only, session-scoped thumbnail ONLY for verified flower photos.
    if (res && res.vision_gate1_is_flower === true && res.observed_condition !== "rejected") {
      const thumbDataUrl = await createThumbnailDataUrl(img.blob);
      if (
        thumbDataUrl &&
        state.session &&
        state.session.role === "farmer" &&
        String(state.session.workspace_id) === String(capturedWsId) &&
        sessionGeneration === capturedSessionGen
      ) {
        const saved = persistLotThumbnail(capturedWsId, capturedLotId, thumbDataUrl);
        if (saved.ok) {
          state.lotThumbnails = { ...state.lotThumbnails, [capturedLotId]: thumbDataUrl };
        }
      }
    } else if (res && (res.vision_gate1_is_flower === false || res.observed_condition === "rejected")) {
      removeLotThumbnail(capturedWsId, capturedLotId);
      if (state.lotThumbnails && Object.prototype.hasOwnProperty.call(state.lotThumbnails, capturedLotId)) {
        const nextThumbs = { ...state.lotThumbnails };
        delete nextThumbs[capturedLotId];
        state.lotThumbnails = nextThumbs;
      }
    }
    await loadWorkspaceData();
  } catch (err) {
    if (!isInspectionStillValid()) return;
    state.errors.inspect = err.message || "Inspection failed.";
  } finally {
    if (isInspectionStillValid()) {
      state.busy.inspect = false;
      render();
    }
  }
}

async function handleExternalContactCreate(ev) {
  ev.preventDefault();
  if (!state.session || state.session.role !== "farmer") return;
  const d = getDict(state.lang);
  const fd = new FormData(ev.currentTarget);
  const prevVals = (state.contactFormDraft && state.contactFormDraft.values) || {};
  const readVal = (key, fallback = "") => {
    const v = fd.get(key);
    if (v !== null && v !== undefined) return String(v);
    if (prevVals[key] !== undefined && prevVals[key] !== null) return String(prevVals[key]);
    return fallback;
  };
  const rawValues = {
    name: readVal("name"),
    phone: readVal("phone"),
    flower_type: readVal("flower_type", "marigold"),
    max_capacity_kg: readVal("max_capacity_kg"),
    price_per_kg: readVal("price_per_kg"),
    variable_cost_per_kg: readVal("variable_cost_per_kg", "0.00") || "0.00",
    fixed_trip_cost: readVal("fixed_trip_cost", "0.00") || "0.00",
    deadline_at: readVal("deadline_at"),
    expires_at: readVal("expires_at"),
  };

  const built = buildExternalContactPayload(rawValues);
  if (!built.ok) {
    state.contactFormDraft = {
      open: true,
      values: { ...rawValues },
      errors: built.fieldErrors || { [built.field]: built.errorKey },
      summaryErrorKey: built.errorKey,
    };
    state.errors.externalContact = tErrorKey(state.lang, built.errorKey);
    state.notices.externalContact = null;
    pendingFocusSelector = built.field ? `#external-contact-form [name="${built.field}"]` : null;
    render();
    return;
  }

  state.contactFormDraft = {
    open: true,
    values: { ...rawValues },
    errors: {},
    summaryErrorKey: null,
  };
  state.busy.externalContact = true;
  state.errors.externalContact = null;
  state.notices.externalContact = null;
  render();
  try {
    await api.createBuyer(built.payload);
    state.contactFormDraft = blankContactFormDraft();
    state.notices.externalContact = d.externalContactSaved;
    await loadWorkspaceData();
  } catch (err) {
    state.contactFormDraft.open = true;
    state.errors.externalContact = err.message || "Could not save local buyer contact.";
  } finally {
    state.busy.externalContact = false;
    render();
  }
}

function handleShareWhatsApp(proposalId, buyerId) {
  if (!state.session || state.session.role !== "farmer") return;
  const d = getDict(state.lang);
  const policy = deriveRecoveryUiPolicy(state, state.selectedLotId);
  const prop = policy.proposal;
  if (!prop || String(prop.id) !== String(proposalId) || policy.isHistorical || policy.suppressDetails) {
    return;
  }
  const alloc = (prop.allocations_json || []).find((a) => String(a.buyer_id) === String(buyerId));
  const buyer = (state.buyers || []).find(
    (b) => String(b.id) === String(buyerId) && b.buyer_type === "external_farmer_contact"
  );
  const lot = (state.harvests || []).find((l) => String(l.id) === String(prop.harvest_lot_id));
  const share = buildWhatsAppOfferLink({ buyer, allocation: alloc, lot, lang: state.lang });
  if (!share) {
    state.notices.whatsapp = d.whatsappPhoneMissing;
    render();
    return;
  }
  // Open wa.me ONLY after explicit farmer click; never confirms revenue or alters orders.
  if (typeof window.open === "function") {
    window.open(share.url, "_blank", "noopener,noreferrer");
  }
  state.notices.whatsapp = d.whatsappSharedNotice;
  render();
}

async function handleBuyerCreate(ev) {
  ev.preventDefault();
  const fd = new FormData(ev.currentTarget);
  const deadlineIso = localDatetimeToIso(fd.get("deadline_at"));
  const expiresIso = localDatetimeToIso(fd.get("expires_at"));
  if (!deadlineIso || !expiresIso) {
    state.errors.buyer = "Valid future delivery deadline and expiry are required.";
    render();
    return;
  }
  state.busy.buyer = true;
  state.errors.buyer = null;
  state.notices.buyer = null;
  render();
  try {
    await api.createBuyer({
      name: String(fd.get("name") || "").trim(),
      buyer_type: "standing_platform",
      flower_type: fd.get("flower_type"),
      price_per_kg: String(fd.get("price_per_kg")).trim(),
      variable_cost_per_kg: String(fd.get("variable_cost_per_kg")).trim(),
      fixed_trip_cost: String(fd.get("fixed_trip_cost")).trim(),
      max_capacity_kg: String(fd.get("max_capacity_kg")).trim(),
      deadline_at: deadlineIso,
      expires_at: expiresIso,
      auto_match_authorized: fd.get("auto_match_authorized") === "on",
      is_active: true,
    });
    state.notices.buyer = "Standing demand created.";
    state.lastCancelledByBuyer = false;
    state.buyerCreateDraft = null;
    await loadWorkspaceData();
  } catch (err) {
    state.errors.buyer = err.message || "Could not create standing demand.";
  } finally {
    state.busy.buyer = false;
    render();
  }
}

async function handleBuyerUpdate(ev) {
  ev.preventDefault();
  const form = ev.currentTarget;
  const buyerId = form.getAttribute("data-buyer-id");
  const fd = new FormData(form);
  state.busy.buyer = true;
  state.errors.buyer = null;
  state.notices.buyer = null;
  render();
  try {
    await api.updateBuyer(buyerId, {
      price_per_kg: String(fd.get("price_per_kg")).trim(),
      remaining_capacity_kg: String(fd.get("remaining_capacity_kg")).trim(),
      is_active: fd.get("is_active") === "on",
    });
    state.notices.buyer = "Standing demand updated.";
    delete state.buyerEditDrafts[buyerId];
    await loadWorkspaceData();
  } catch (err) {
    state.errors.buyer = err.message || "Could not update buyer.";
  } finally {
    state.busy.buyer = false;
    render();
  }
}

async function handlePlaceOrder(ev) {
  ev.preventDefault();
  if (state.busy.order) return;
  const d = getDict(state.lang);
  const form = ev.currentTarget;
  const lotId = form.getAttribute("data-lot-id");
  const selectEl = form.querySelector("select[name='buyer_id']");
  // P3-06: Require an explicit, nonempty buyer selection matching current form state (no fallback!).
  const buyerId = selectEl ? String(selectEl.value || "").trim() : "";
  const qtyInput = form.querySelector("input[name='quantity_kg']");
  const qty = qtyInput ? String(qtyInput.value || "").trim() : "";

  if (!buyerId) {
    state.errors.buyer = d.selectedBuyerUnavailableNotice;
    render();
    return;
  }

  const matchedLot = (state.harvests || []).find((l) => String(l.id) === String(lotId));
  const matchedBuyer = (state.buyers || []).find((b) => String(b.id) === String(buyerId));

  // Preserve unsent commercial intention in state so conflict refresh never discards it.
  state.orderFormDrafts[lotId] = { buyer_id: buyerId, quantity_kg: qty };

  if (!matchedLot || !matchedBuyer || !isBuyerEligibleForLot(matchedBuyer, matchedLot)) {
    state.errors.buyer = d.selectedBuyerUnavailableNotice;
    render();
    return;
  }

  const limits = computeOrderLimits(matchedLot, matchedBuyer);
  const validation = validateOrderQuantity(qty, limits.maxMilli, d);
  if (!validation.valid) {
    state.errors.buyer = validation.error;
    render();
    return;
  }

  const lotVersion = Number(matchedLot.version);
  const buyerVersion = Number(matchedBuyer.version);

  state.busy.order = true;
  state.errors.buyer = null;
  state.notices.buyer = null;
  render();
  try {
    await api.createOrder({
      harvest_lot_id: lotId,
      buyer_id: buyerId,
      quantity_kg: qty,
      expected_lot_version: Number.isFinite(lotVersion) ? lotVersion : null,
      expected_buyer_version: Number.isFinite(buyerVersion) ? buyerVersion : null,
    });
    delete state.orderFormDrafts[lotId];
    state.notices.buyer = `Platform order placed (${qty} kg).`;
    state.lastCancelledByBuyer = false;
    await loadWorkspaceData();
  } catch (err) {
    // P3-06: Parse structured 409 conflict reasons, refresh authoritative data,
    // preserve unsent input (including explicit buyer_id), and NEVER auto-retry.
    const conflictMsg = formatStructuredOrderConflict(err, d);
    await loadWorkspaceData();
    state.errors.buyer = conflictMsg;
  } finally {
    state.busy.order = false;
    render();
  }
}

function isOrderCancellableBySession(orderId) {
  if (!state.session || !state.session.workspace_id || !orderId) return false;
  const order = (state.orders || []).find((o) => o && String(o.id) === String(orderId));
  if (!order) return false;
  if (order.workspace_id && String(order.workspace_id) !== String(state.session.workspace_id)) {
    return false;
  }
  const buyer = (state.buyers || []).find((b) => b && String(b.id) === String(order.buyer_id));
  const isStandingPlatform =
    (buyer && buyer.buyer_type === "standing_platform") ||
    order.status === "platform_verified_confirmed";
  if (isStandingPlatform) {
    return state.session.role === "buyer" && order.status === "platform_verified_confirmed";
  }
  if (buyer && buyer.buyer_type === "external_farmer_contact") {
    return state.session.role === "farmer" && order.status === "offer_pending_reply";
  }
  return false;
}

async function handleCancelOrder(orderId) {
  if (state.busy.order || !orderId) return;
  // Require an exact match with the currently pending confirmation before any POST.
  if (!state.confirmCancelOrderId || String(state.confirmCancelOrderId) !== String(orderId)) {
    return;
  }
  const d = getDict(state.lang);
  if (!isOrderCancellableBySession(orderId)) {
    state.confirmCancelOrderId = null;
    if (state.route === "buyer") state.errors.buyer = d.cancelRequiresBuyerRole;
    else state.errors.orders = d.cancelRequiresBuyerRole;
    render();
    return;
  }
  // Consume confirmation immediately before sending the cancellation POST.
  state.confirmCancelOrderId = null;
  state.busy.order = true;
  state.errors.buyer = null;
  state.errors.orders = null;
  state.notices.buyer = null;
  render();
  try {
    const res = await api.cancelOrder(orderId);
    const wsId = state.session && state.session.workspace_id;
    const cancelledLotId = res.harvest_lot && res.harvest_lot.id ? res.harvest_lot.id : null;
    const cancelledPlan = matchesRequestedProposal(res.recovery_proposal, cancelledLotId, res.recovery_proposal_id)
      ? res.recovery_proposal
      : null;
    if (wsId && res.recovery_proposal_id && cancelledLotId) {
      recoveryStore.setLotRef(wsId, cancelledLotId, res.recovery_proposal_id, cancelledPlan?.trace || null);
    }
    if (state.session && state.session.role === "buyer") {
      state.notices.buyer = d.cancelTriggersRecovery;
      state.lastCancelledByBuyer = true;
      state.lastCancelledLotId = cancelledLotId;
      await loadWorkspaceData();
    } else if (res.recovery_proposal && cancelledLotId) {
      // P3-01: Explicitly select the cancelled lot before showing its proposal.
      state.selectedLotId = cancelledLotId;
      clearActiveProposalViewOnly();
      if (cancelledPlan) {
        const ent = recoveryStore.ensureEntity(wsId, cancelledLotId, cancelledPlan.id, cancelledPlan.trace || null);
        ent.snapshot = cancelledPlan;
        ent.trace = cancelledPlan.trace || null;
        ent.phase = isTerminalProposalStatus(cancelledPlan.status)
          ? "terminal_verified"
          : isProposalClientExpired(cancelledPlan)
            ? "unresolved_locked"
            : "ready";
        scheduleProposalExpiryWatch(cancelledPlan);
      }
      navigate("home");
      await loadWorkspaceData({ targetLotId: cancelledLotId });
    } else {
      await loadWorkspaceData();
    }
  } catch (err) {
    await loadWorkspaceData();
    const msg = err.message || "Cancellation failed. Server state refreshed.";
    if (state.route === "buyer") state.errors.buyer = msg;
    else state.errors.orders = msg;
  } finally {
    state.busy.order = false;
    render();
  }
}

async function handleProposeRecovery(lotId) {
  const wsId = state.session && state.session.workspace_id;
  if (!state.session || state.session.role !== "farmer" || !wsId || !lotId) return;
  // A1/A2: Block recomputation while a decision is in flight OR remains unresolved.
  if (recoveryStore.hasUnresolvedDecisionForLot(wsId, lotId)) return;

  const d = getDict(state.lang);
  // P3-01: Remove persisted ref & increment lot generation synchronously before any async call.
  state.selectedLotId = lotId;
  setLotError(wsId, lotId, null);
  clearProposalExpiryTimer();
  invalidateProposalAudio();
  const proposeHandle = recoveryStore.beginPropose(wsId, lotId);
  if (!proposeHandle || proposeHandle.ok === false) {
    if (proposeHandle && proposeHandle.storageError) {
      setLotError(wsId, lotId, d.recoveryStorageError);
    } else if (proposeHandle && proposeHandle.blockedByMarker) {
      setLotError(wsId, lotId, d.decisionUncertainGuidance);
    }
    render();
    return;
  }
  render();

  const isStillViewingLot = () =>
    Boolean(
      state.session &&
        state.session.role === "farmer" &&
        String(state.session.workspace_id) === String(wsId) &&
        String(state.selectedLotId) === String(lotId)
    );

  try {
    const prop = await api.proposeRecovery(lotId);
    if (!state.session || String(state.session.workspace_id) !== String(wsId)) return;
    const res = recoveryStore.completeProposeSuccess(wsId, lotId, proposeHandle, prop);
    if (!res) return; // superseded by a newer propose on the same lot
    if (!res.ok) {
      setLotError(wsId, lotId, res.error);
    } else {
      setLotError(wsId, lotId, null);
      if (isStillViewingLot() && res.entity && res.entity.snapshot) {
        scheduleProposalExpiryWatch(res.entity.snapshot);
      }
    }
  } catch (err) {
    if (!state.session || String(state.session.workspace_id) !== String(wsId)) return;
    const applied = recoveryStore.completeProposeFailure(wsId, lotId, proposeHandle, err.message);
    if (applied) {
      setLotError(wsId, lotId, err.message || "Could not compute recovery plan.");
    }
  } finally {
    if (isStillViewingLot()) {
      render();
    }
  }
}

async function handleApproveOrReject(kind, proposalId) {
  const d = getDict(state.lang);
  const wsId = state.session && state.session.workspace_id;
  const lotId = state.selectedLotId;
  const ent = wsId && lotId ? recoveryStore.getActiveEntityForLot(wsId, lotId) : null;
  const prop = ent ? ent.snapshot : null;

  // P3-01: Strictly prevent approve/reject actions on mismatched proposals.
  if (
    !prop ||
    String(prop.id) !== String(proposalId) ||
    !isProposalBoundToContext(prop, state.session, lotId)
  ) {
    setLotError(wsId, lotId, "Blocked action: proposal does not match the selected harvest lot.");
    render();
    return;
  }

  // P3-09: Refuse stale decisions past expiry and refresh authoritative state.
  if (isProposalClientExpired(prop) && ent.phase === "ready") {
    recoveryStore.markClientExpired(wsId, lotId, prop.id, d.proposalExpiredNotice);
    await refreshProposalById(prop.id, {
      reason: "expired",
      expectedLotId: lotId,
      workspaceId: wsId,
    });
    return;
  }

  // P3-09: Persist write-ahead decision marker & transition entity FSM to "mutating".
  const started = recoveryStore.beginDecision(wsId, lotId, proposalId, kind);
  if (!started || started.ok === false) {
    if (started && started.storageError) {
      setLotError(wsId, lotId, d.recoveryStorageError);
      render();
    }
    return;
  }
  const { mutationSeq } = started;

  invalidateProposalAudio();
  setLotError(wsId, lotId, null);
  render();

  const isStillViewingLot = () =>
    Boolean(
      state.session &&
        state.session.role === "farmer" &&
        String(state.session.workspace_id) === String(wsId) &&
        String(state.selectedLotId) === String(lotId)
    );

  try {
    const updated = kind === "approve"
      ? (await api.approveRecovery(proposalId)).proposal
      : await api.rejectRecovery(proposalId);

    // Drop ONLY if the user switched to a different workspace or logged out.
    // Navigating A -> B -> A inside the same workspace MUST NOT discard a committed outcome!
    if (!state.session || String(state.session.workspace_id) !== String(wsId)) return;

    const res = recoveryStore.completeDecisionSuccess(
      wsId,
      lotId,
      proposalId,
      mutationSeq,
      kind,
      updated,
      { reconcileFailedMsg: d.decisionUncertainGuidance }
    );
    if (!res.applied) return;

    if (res.needsReconcile) {
      await refreshProposalById(proposalId, {
        reason: "decision_mismatch",
        expectedLotId: lotId,
        workspaceId: wsId,
        allowBackground: true,
      });
      return;
    }

    if (isStillViewingLot() && res.entity && res.entity.snapshot) {
      scheduleProposalExpiryWatch(res.entity.snapshot);
      render();
    }
    // Refresh workspace lots/orders only if still in farmer mode for the same workspace.
    if (state.session && state.session.role === "farmer" && String(state.session.workspace_id) === String(wsId)) {
      await loadWorkspaceData();
    }
  } catch (err) {
    if (!state.session || String(state.session.workspace_id) !== String(wsId)) return;
    // Never silently retry approve/reject; lock the entity and reconcile by original proposalId
    // even if the user navigated to another harvest!
    const res = recoveryStore.completeDecisionAmbiguous(
      wsId,
      lotId,
      proposalId,
      mutationSeq,
      d.decisionUncertainGuidance
    );
    if (!res.applied) return;
    if (isStillViewingLot()) render();
    await refreshProposalById(proposalId, {
      reason: "decision_failed",
      expectedLotId: lotId,
      workspaceId: wsId,
      allowBackground: true,
    });
  } finally {
    if (isStillViewingLot()) {
      render();
    }
  }
}

async function handlePlayTts(proposalId, language) {
  const d = getDict(state.lang);
  const wsId = state.session && state.session.workspace_id;
  const lotId = state.selectedLotId;
  const ent = wsId && lotId ? recoveryStore.getActiveEntityForLot(wsId, lotId) : null;
  const prop = ent ? ent.snapshot : null;

  // P3-01: Refuse audio requests for mismatched proposals.
  if (
    !prop ||
    String(prop.id) !== String(proposalId) ||
    !isProposalBoundToContext(prop, state.session, lotId)
  ) {
    setLotError(wsId, lotId, "Blocked audio action: proposal does not match the selected harvest lot.");
    render();
    return;
  }
  syncActiveProposalView();
  const policy = deriveRecoveryUiPolicy(state, lotId);
  if (!policy.canPlayAudio) {
    return;
  }
  if (state.audioPlayingId === proposalId) {
    invalidateProposalAudio();
    render();
    return;
  }

  invalidateProposalAudio();
  const expectedStatus = prop.status;
  const ttsStartAuthSeq = ent.lastAuthoritativeSuccessSeq;
  const myAudioSeq = ++audioPlaySeq;
  state.busy.tts = true;
  ent.ttsNotice = null;
  render();

  const isStillViewingProposal = () =>
    Boolean(
      state.session &&
        state.session.role === "farmer" &&
        String(state.session.workspace_id) === String(wsId) &&
        String(state.selectedLotId) === String(lotId) &&
        recoveryStore.getLotRef(wsId, lotId)?.proposalId === proposalId
    );

  try {
    const res = await api.voiceTts({ proposalId, language, container: "mp3" });
    if (!state.session || String(state.session.workspace_id) !== String(wsId)) return;
    if (res.proposal_id !== proposalId) return;

    // Phase D (Status Evidence Channel — INDEPENDENT of audioPlaySeq cancellation!):
    // Preserve matching terminal TTS status evidence even if audio playback was cancelled
    // by a concurrent refresh that later failed, while giving newer successful GETs precedence.
    if (res.proposal_status && res.proposal_status !== expectedStatus && isTerminalProposalStatus(res.proposal_status)) {
      const ev = recoveryStore.applyTtsStatusEvidence(wsId, lotId, proposalId, {
        ttsStartAuthSeq,
        proposalStatus: res.proposal_status,
        text: res.text,
        spokenText: res.spoken_text,
        language: res.language || language,
        mismatchNotice: d.ttsStatusMismatchNotice,
      });
      if (myAudioSeq === audioPlaySeq) {
        state.busy.tts = false;
      }
      if (isStillViewingProposal()) render();
      if (ev.shouldReconcile) {
        await refreshProposalById(proposalId, {
          reason: "tts_status_disagreement",
          expectedLotId: lotId,
          workspaceId: wsId,
          allowBackground: true,
        });
      }
      return;
    }

    // Audio Playback Channel — strictly gated by audioPlaySeq and active view.
    if (myAudioSeq !== audioPlaySeq || !isStillViewingProposal()) {
      return;
    }

    const latestEnt = recoveryStore.getEntity(wsId, lotId, proposalId);
    if (!latestEnt || latestEnt.phase === "mutating" || latestEnt.phase === "reconciling" || latestEnt.phase === "unresolved_locked") {
      return;
    }

    if (res.text || res.spoken_text) {
      latestEnt.authoritativeTts = {
        proposalId,
        status: res.proposal_status || expectedStatus,
        language: res.language || language,
        text: res.text || res.spoken_text,
        spokenText: res.spoken_text || res.text,
      };
    }

    if (latestEnt.snapshot && isProposalClientExpired(latestEnt.snapshot)) {
      recoveryStore.markClientExpired(wsId, lotId, proposalId, d.proposalExpiredNotice);
      state.busy.tts = false;
      await refreshProposalById(proposalId, {
        reason: "expired",
        expectedLotId: lotId,
        workspaceId: wsId,
      });
      return;
    }

    if (res.audio && res.audio.audio_base64) {
      const audioEl = await playBase64Audio(res.audio);
      if (myAudioSeq !== audioPlaySeq) return;
      state.audioPlayingId = proposalId;
      audioEl.addEventListener("ended", () => {
        if (state.audioPlayingId === proposalId) {
          state.audioPlayingId = null;
          render();
        }
      });
    } else {
      latestEnt.ttsNotice = `${d.ttsUnavailableFallback} (${res.fallback_reason || "text_only"})`;
    }
  } catch (err) {
    if (myAudioSeq !== audioPlaySeq) return;
    const latestEnt = recoveryStore.getEntity(wsId, lotId, proposalId);
    if (latestEnt) {
      latestEnt.ttsNotice = `${d.ttsUnavailableFallback} (${err.message})`;
    }
  } finally {
    if (myAudioSeq === audioPlaySeq) {
      state.busy.tts = false;
      render();
    }
  }
}

appEl.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-action]");
  if (!btn) return;
  const action = btn.getAttribute("data-action");

  switch (action) {
    case "set-lang":
      setLang(btn.getAttribute("data-lang"));
      break;
    case "toggle-lang":
      setLang(state.lang === "bn" ? "en" : "bn");
      break;
    case "nav":
      navigate(btn.getAttribute("data-route"));
      break;
    case "nav-tab": {
      const route = btn.getAttribute("data-route");
      const tab = btn.getAttribute("data-tab");
      if (tab) state.hoTab = tab;
      navigate(route);
      break;
    }
    case "ho-tab":
      state.hoTab = btn.getAttribute("data-tab") === "orders" ? "orders" : "harvests";
      render();
      break;
    case "ob-step": {
      const nextStep = Number(btn.getAttribute("data-step"));
      if (Number.isFinite(nextStep)) {
        state.onboardingStep = Math.max(0, Math.min(2, nextStep));
        render();
      }
      break;
    }
    case "complete-onboarding":
      state.onboarded = true;
      savePrefs({ onboarded: true });
      navigate("home");
      break;
    case "start-demo-session":
      await handleStartDemoSession();
      break;
    case "farmer-only-prompt":
      if (state.session && state.session.role === "buyer") {
        state.roleSwitchDialog = { targetRole: "farmer", goHome: true, targetLotId: state.lastCancelledLotId };
        render();
      }
      break;
    case "role-switch-cancel":
      state.roleSwitchDialog = null;
      render();
      break;
    case "role-switch-confirm": {
      const pending = state.roleSwitchDialog;
      state.roleSwitchDialog = null;
      if (pending && pending.targetRole === "farmer") {
        await handleSwitchRole("farmer", { goHome: Boolean(pending.goHome), targetLotId: pending.targetLotId || null });
      } else {
        render();
      }
      break;
    }
    case "switch-role":
      await handleSwitchRole(btn.getAttribute("data-role"));
      break;
    case "switch-to-buyer-orders":
      await handleSwitchRole("buyer", { stayOnOrders: true });
      break;
    case "switch-role-home":
      await handleSwitchRole("farmer", { goHome: true, targetLotId: state.lastCancelledLotId });
      break;
    case "open-voice":
      if (state.session && state.session.role === "buyer") {
        state.roleSwitchDialog = { targetRole: "farmer", goHome: false, targetLotId: null };
        render();
        break;
      }
      state.errors.voice = null;
      state.errors.harvestForm = null;
      state.notices.harvestForm = null;
      navigate("voice");
      break;
    case "open-inspect": {
      if (state.session && state.session.role === "buyer") {
        state.roleSwitchDialog = { targetRole: "farmer", goHome: false, targetLotId: btn.getAttribute("data-lot-id") };
        render();
        break;
      }
      const lotId = btn.getAttribute("data-lot-id");
      if (lotId && String(lotId) !== String(state.inspectLotId)) {
        state.inspectLotId = lotId;
      }
      clearInspectionMedia({ clearError: true });
      navigate("inspect");
      break;
    }
    case "open-audit": {
      const pid = btn.getAttribute("data-proposal-id");
      const wsId = state.session && state.session.workspace_id;
      const lotId = state.selectedLotId;
      navigate("audit");
      // P3-09: ALWAYS refresh authoritative proposal state on audit entry,
      // even when the same proposal ID is already in memory (unless a decision is in flight).
      if (pid && state.session && state.session.role === "farmer" && wsId && lotId) {
        const ref = recoveryStore.getLotRef(wsId, lotId);
        if (ref && String(ref.proposalId) === String(pid)) {
          await refreshProposalById(pid, {
            reason: "audit_entry",
            expectedLotId: lotId,
            workspaceId: wsId,
          });
        } else {
          setLotError(wsId, lotId, "Blocked mismatched recovery proposal for selected harvest.");
          render();
        }
      }
      break;
    }
    case "refresh-proposal": {
      const pid = btn.getAttribute("data-proposal-id");
      const wsId = state.session && state.session.workspace_id;
      if (pid && wsId && state.selectedLotId) {
        await refreshProposalById(pid, {
          reason: "manual",
          expectedLotId: state.selectedLotId,
          workspaceId: wsId,
        });
      }
      break;
    }
    case "voice-start":
      await handleVoiceStart();
      break;
    case "voice-stop":
      await handleVoiceStop();
      break;
    case "play-voice-confirm":
      if (state.voiceResult && state.voiceResult.confirmation_audio) {
        try {
          await playBase64Audio(state.voiceResult.confirmation_audio);
        } catch (err) {
          state.errors.voice = err.message;
          render();
        }
      }
      break;
    case "new-harvest-form":
      voiceReqSeq += 1;
      cancelActiveRecorder();
      state.busy.voice = false;
      state.harvestForm = blankHarvestForm();
      state.editingDraftId = null;
      state.pendingHarvestSubmission = null;
      state.voiceResult = null;
      state.errors.voice = null;
      state.errors.harvestForm = null;
      state.notices.harvestForm = null;
      render();
      break;
    case "save-draft-offline":
      await handleSaveDraftOffline();
      break;
    case "check-draft-status": {
      if (!state.session || state.session.role !== "farmer") break;
      await loadWorkspaceData();
      await refreshDrafts();
      render();
      break;
    }
    case "submit-draft": {
      const wsId = state.session && state.session.workspace_id;
      if (!state.session || state.session.role !== "farmer" || !wsId) break;
      const draftId = btn.getAttribute("data-draft-id");
      if (isDraftConfirmedForWorkspace(wsId, draftId) || isDraftReconciliationLocked(wsId, draftId)) {
        await refreshDrafts();
        render();
        break;
      }
      const draft = state.offlineDrafts.find(
        (x) =>
          x.client_request_id === draftId &&
          String(x.workspace_id) === String(wsId) &&
          x.sync_status !== "reconciliation_required"
      );
      if (draft) {
        voiceReqSeq += 1;
        cancelActiveRecorder();
        state.busy.voice = false;
        state.voiceResult = null;
        state.errors.voice = null;
        if (draft.sync_status === "ambiguous_unconfirmed" && draft.submitted_payload) {
          state.pendingHarvestSubmission = {
            client_request_id: draft.client_request_id,
            submitted_payload: { ...draft.submitted_payload },
          };
          state.editingDraftId = null;
          state.harvestForm = { ...draft.submitted_payload };
        } else {
          state.pendingHarvestSubmission = null;
          state.editingDraftId = draft.client_request_id;
          state.harvestForm = {
            client_request_id: draft.client_request_id,
            flower_type: draft.flower_type || "marigold",
            total_kg: draft.total_kg || "",
            storage_condition: draft.storage_condition || "shaded",
            district: draft.district || "",
            min_acceptable_price_per_kg: draft.min_acceptable_price_per_kg || "",
            fallback_net_per_kg: draft.fallback_net_per_kg || "0.00",
          };
        }
        navigate("voice");
      }
      break;
    }
    case "retry-ambiguous-draft": {
      const wsId = state.session && state.session.workspace_id;
      if (!state.session || state.session.role !== "farmer" || !wsId) break;
      const draftId = btn.getAttribute("data-draft-id");
      if (isDraftConfirmedForWorkspace(wsId, draftId) || isDraftReconciliationLocked(wsId, draftId)) {
        await refreshDrafts();
        render();
        break;
      }
      const draft = state.offlineDrafts.find(
        (x) =>
          x.client_request_id === draftId &&
          String(x.workspace_id) === String(wsId) &&
          x.sync_status === "ambiguous_unconfirmed" &&
          x.submitted_payload &&
          typeof x.submitted_payload === "object"
      );
      if (draft) {
        await submitHarvestPayload({ ...draft.submitted_payload });
      }
      break;
    }
    case "delete-draft": {
      const wsId = state.session && state.session.workspace_id;
      if (!state.session || state.session.role !== "farmer" || !wsId) break;
      await deleteOfflineDraft(wsId, btn.getAttribute("data-draft-id"));
      await refreshDrafts();
      render();
      break;
    }
    case "run-inspection":
      await handleRunInspection();
      break;
    case "cancel-order-prompt": {
      const targetOrderId = btn.getAttribute("data-order-id");
      if (!isOrderCancellableBySession(targetOrderId)) {
        state.confirmCancelOrderId = null;
        state.errors.orders = getDict(state.lang).cancelRequiresBuyerRole;
      } else {
        state.confirmCancelOrderId = targetOrderId;
      }
      render();
      break;
    }
    case "cancel-order-abort":
      state.confirmCancelOrderId = null;
      render();
      break;
    case "cancel-order":
      await handleCancelOrder(btn.getAttribute("data-order-id"));
      break;
    case "propose-recovery":
      if (state.session && state.session.role === "buyer") {
        state.roleSwitchDialog = { targetRole: "farmer", goHome: true, targetLotId: btn.getAttribute("data-lot-id") };
        render();
        break;
      }
      await handleProposeRecovery(btn.getAttribute("data-lot-id"));
      break;
    case "propose-recovery-nav": {
      if (state.session && state.session.role === "buyer") {
        state.roleSwitchDialog = { targetRole: "farmer", goHome: true, targetLotId: btn.getAttribute("data-lot-id") };
        render();
        break;
      }
      const lotId = btn.getAttribute("data-lot-id");
      state.selectedLotId = lotId;
      await handleProposeRecovery(lotId);
      navigate("home");
      break;
    }
    case "approve-recovery":
      await handleApproveOrReject("approve", btn.getAttribute("data-proposal-id"));
      break;
    case "reject-recovery":
      await handleApproveOrReject("reject", btn.getAttribute("data-proposal-id"));
      break;
    case "play-tts":
      await handlePlayTts(btn.getAttribute("data-proposal-id"), btn.getAttribute("data-tts-lang") || "bn-IN");
      break;
    case "speak-selling-summary": {
      const lotId = btn.getAttribute("data-lot-id");
      const d = getDict(state.lang);
      if (state.summaryAudioLotId && String(state.summaryAudioLotId) === String(lotId)) {
        stopSummarySpeech();
        state.notices.summaryAudio = null;
        render();
        break;
      }
      const lot = (state.harvests || []).find((l) => String(l.id) === String(lotId));
      const summary = buildNaturalSellingSummary(lot, state.orders || [], d);
      if (!lot || !summary) break;
      invalidateProposalAudio();
      state.notices.summaryAudio = null;
      const synth = typeof window !== "undefined" ? window.speechSynthesis : null;
      const Utter = typeof window !== "undefined" ? window.SpeechSynthesisUtterance : null;
      if (!synth || typeof synth.speak !== "function" || typeof Utter !== "function") {
        state.notices.summaryAudio = d.sellingSummaryAudioUnavailable;
        render();
        break;
      }
      const speechLang = state.lang === "bn" ? "bn-IN" : state.lang === "hi" ? "hi-IN" : "en-IN";
      const mySeq = ++summarySpeechSeq;
      try {
        const utterance = new Utter(summary.text);
        utterance.lang = speechLang;
        utterance.rate = 0.95;
        state.summaryAudioLotId = lot.id;
        utterance.onend = () => {
          if (mySeq === summarySpeechSeq && String(state.summaryAudioLotId) === String(lot.id)) {
            state.summaryAudioLotId = null;
            render();
          }
        };
        utterance.onerror = () => {
          if (mySeq === summarySpeechSeq && String(state.summaryAudioLotId) === String(lot.id)) {
            state.summaryAudioLotId = null;
            state.notices.summaryAudio = d.sellingSummaryAudioUnavailable;
            render();
          }
        };
        render();
        synth.speak(utterance);
      } catch {
        if (mySeq === summarySpeechSeq) {
          state.summaryAudioLotId = null;
          state.notices.summaryAudio = d.sellingSummaryAudioUnavailable;
          render();
        }
      }
      break;
    }
    case "share-whatsapp":
      handleShareWhatsApp(btn.getAttribute("data-proposal-id"), btn.getAttribute("data-buyer-id"));
      break;
    case "verify-session": {
      const prevWsId = state.session ? state.session.workspace_id : null;
      const prevRole = state.session ? state.session.role : null;
      try {
        const info = await api.getMySession();
        const identityChanged =
          !prevWsId || String(prevWsId) !== String(info.workspace_id) || prevRole !== info.role;
        state.session = info;
        state.sessionBanner = null;
        if (identityChanged) {
          clearRoleScopedMemory({
            clearWorkspaceId: prevWsId && String(prevWsId) !== String(info.workspace_id) ? prevWsId : null,
          });
          await refreshDrafts();
          await loadWorkspaceData();
        }
        state.route = resolveAllowedRoute(state.route);
        const curDict = getDict(state.lang);
        const roleText = info.role === "buyer" ? curDict.buyerDemo : curDict.farmerView;
        state.notices.settings = `${roleText} (${info.workspace_id.slice(0, 8)}…)`;
      } catch (err) {
        state.session = null;
        clearRoleScopedMemory({ clearWorkspaceId: prevWsId });
        state.route = resolveAllowedRoute(state.route);
        state.notices.settings = `Session invalid/expired: ${err.message}`;
      }
      render();
      break;
    }
    default:
      break;
  }
});

appEl.addEventListener("change", (ev) => {
  const el = ev.target;
  if (!el || !el.getAttribute) return;
  const action = el.getAttribute("data-action");
  if (action === "set-speech-lang") {
    state.speechLang = el.value;
    savePrefs({ speechLang: el.value });
  } else if (action === "toggle-audio-pref") {
    state.audioEnabled = Boolean(el.checked);
    savePrefs({ audioEnabled: state.audioEnabled });
  } else if (action === "select-lot") {
    state.selectedLotId = el.value;
    // Phase C: Switching harvests changes ONLY the active view & audio;
    // in-flight or unresolved decisions for other lots stay tracked in recoveryStore!
    clearActiveProposalViewOnly({ keepErrors: true });
    render();
    loadWorkspaceData({ targetLotId: el.value }).then(render);
  } else if (action === "set-inspect-lot") {
    state.inspectLotId = el.value;
    // P3-08 / P3-13: Immediately clear image, preview & inspection result and rerender!
    clearInspectionMedia({ clearError: true });
    render();
  }
});

window.addEventListener("hashchange", () => {
  const h = window.location.hash.replace(/^#/, "");
  const requested = h === "" ? (state.session ? "home" : "welcome") : h;
  if (!ROUTES.has(requested)) return;
  const allowed = resolveAllowedRoute(requested);
  if (allowed !== state.route) {
    navigate(allowed, { pushHash: false });
    if (
      allowed === "audit" &&
      state.activeProposal &&
      isProposalBoundToContext(state.activeProposal, state.session, state.selectedLotId)
    ) {
      refreshProposalById(state.activeProposal.id, {
        reason: "audit_entry",
        expectedLotId: state.selectedLotId,
      });
    }
  }
});

window.addEventListener("online", () => render());
window.addEventListener("offline", () => render());

setSessionExpiredHandler((detail) => {
  const prevWsId = state.session ? state.session.workspace_id : null;
  state.session = null;
  state.sessionBanner = `${getDict(state.lang).sessionExpiredBanner} (${detail})`;
  clearRoleScopedMemory({ clearWorkspaceId: prevWsId });
  state.route = resolveAllowedRoute(state.route);
  render();
});

async function boot() {
  try {
    const info = await api.getMySession();
    state.session = info;
    await loadWorkspaceData();
    await refreshDrafts();
  } catch {
    state.session = null;
    state.offlineDrafts = [];
  }

  const hashRoute = window.location.hash.replace(/^#/, "");
  if (ROUTES.has(hashRoute)) {
    state.route = resolveAllowedRoute(hashRoute);
  } else if (state.session) {
    state.route = resolveAllowedRoute("home");
  } else {
    state.route = "welcome";
  }
  render();
}

boot();
