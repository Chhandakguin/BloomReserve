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
import { getDict } from "./i18n.js";
import { icons, logoSvg } from "./icons.js";
import {
  compressImageToJpeg,
  playBase64Audio,
  startAudioRecording,
  stopActiveAudio,
} from "./media.js";
import {
  clearWorkspaceProposals,
  deleteOfflineDraft,
  getProposalRef,
  listOfflineDrafts,
  loadPrefs,
  saveOfflineDraft,
  savePrefs,
  saveProposalRef,
} from "./store.js";
import {
  isProposalBoundToContext,
  isProposalClientExpired,
} from "./recovery.js";
import { renderBuyer } from "./views/buyer.js";
import { renderExplainability } from "./views/explainability.js";
import { renderHarvestsOrders } from "./views/harvests.js";
import { renderHome } from "./views/home.js";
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
]);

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
  buyers: [],
  orders: [],
  selectedLotId: null,
  inspectLotId: null,
  inspectImage: null,
  inspectResult: null,
  lastCreatedLotId: null,
  lastCancelledByBuyer: false,
  lastCancelledLotId: null,
  confirmCancelOrderId: null,
  hoTab: "harvests",
  harvestForm: blankHarvestForm(),
  voiceResult: null,
  voiceRecording: false,
  voiceSeconds: 0,
  activeProposal: null,
  activeProposalTrace: null,
  proposalNeedsReconcile: false,
  authoritativeTts: null,
  reportedTerminalStatus: null,
  audioPlayingId: null,
  ttsNotice: null,
  offlineDrafts: [],
  busy: {},
  errors: {},
  notices: {},
};

let activeRecorder = null;
let workspaceReqSeq = 0;
// Lot/session changes invalidate all work. TTS and GETs must never supersede a decision.
let proposalContextSeq = 0;
let refreshReqSeq = 0;
let decisionReqSeq = 0;
let ttsReqSeq = 0;
let proposalExpiryTimer = null;
let lastExpiryRefreshKey = null;
const appEl = document.getElementById("app");

function clearProposalExpiryTimer() {
  if (proposalExpiryTimer !== null) {
    clearTimeout(proposalExpiryTimer);
    proposalExpiryTimer = null;
  }
}

function invalidateProposalAudio() {
  ttsReqSeq += 1;
  state.busy.tts = false;
  stopActiveAudio();
  state.audioPlayingId = null;
}

function matchesRequestedProposal(prop, lotId, proposalId) {
  return isProposalBoundToContext(prop, state.session, lotId) && prop.id === proposalId;
}

function clearActiveProposalState({ keepErrors = false } = {}) {
  proposalContextSeq += 1;
  refreshReqSeq += 1;
  decisionReqSeq += 1;
  clearProposalExpiryTimer();
  invalidateProposalAudio();
  state.activeProposal = null;
  state.activeProposalTrace = null;
  state.proposalNeedsReconcile = false;
  state.authoritativeTts = null;
  state.reportedTerminalStatus = null;
  state.ttsNotice = null;
  state.busy.proposalRefresh = false;
  state.busy.recovery = false;
  state.busy.decision = false;
  if (!keepErrors) state.errors.recovery = null;
}

function scheduleProposalExpiryWatch(prop) {
  clearProposalExpiryTimer();
  if (!prop || prop.status !== "awaiting_farmer_approval") return;
  if (!isProposalBoundToContext(prop, state.session, state.selectedLotId)) return;

  const expiresMs = prop.expires_at ? Date.parse(prop.expires_at) : NaN;
  const expiryKey = `${prop.id}::${prop.status}::${prop.expires_at || ""}`;

  if (!Number.isFinite(expiresMs) || Date.now() >= expiresMs) {
    state.proposalNeedsReconcile = true;
    state.ttsNotice = getDict(state.lang).proposalExpiredNotice;
    if (lastExpiryRefreshKey !== expiryKey) {
      lastExpiryRefreshKey = expiryKey;
      queueMicrotask(() => {
        if (
          state.activeProposal &&
          state.activeProposal.id === prop.id &&
          isProposalBoundToContext(state.activeProposal, state.session, state.selectedLotId)
        ) {
          refreshProposalById(prop.id, {
            reason: "expired",
            expectedLotId: prop.harvest_lot_id,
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
      !state.activeProposal ||
      state.activeProposal.id !== prop.id ||
      !isProposalBoundToContext(state.activeProposal, state.session, state.selectedLotId)
    ) {
      return;
    }
    state.proposalNeedsReconcile = true;
    state.ttsNotice = getDict(state.lang).proposalExpiredNotice;
    stopActiveAudio();
    state.audioPlayingId = null;
    render();
    refreshProposalById(prop.id, {
      reason: "expired",
      expectedLotId: prop.harvest_lot_id,
    });
  }, delayMs);
  if (proposalExpiryTimer && typeof proposalExpiryTimer.unref === "function") {
    proposalExpiryTimer.unref();
  }
}

async function refreshProposalById(proposalId, { reason = "manual", expectedLotId = null } = {}) {
  const d = getDict(state.lang);
  const wsId = state.session && state.session.workspace_id;
  const targetLotId = expectedLotId || state.selectedLotId;
  if (!state.session || state.session.role !== "farmer" || !wsId || !targetLotId || !proposalId) {
    return null;
  }

  if (state.busy.decision || state.busy.recovery || targetLotId !== state.selectedLotId) return null;
  if (state.activeProposal && state.activeProposal.id !== proposalId) return null;
  const pSeq = ++refreshReqSeq;
  invalidateProposalAudio();
  state.proposalNeedsReconcile = true;
  state.busy.proposalRefresh = true;
  if (reason !== "expired" && reason !== "tts_status_disagreement") {
    state.errors.recovery = null;
  }
  render();

  try {
    const prop = await api.getRecovery(proposalId);
    // P3-01: Drop superseded or cross-context responses unconditionally.
    if (pSeq !== refreshReqSeq) return null;
    if (
      !state.session ||
      state.session.role !== "farmer" ||
      String(state.session.workspace_id) !== String(wsId) ||
      String(state.selectedLotId) !== String(targetLotId)
    ) {
      return null;
    }
    if (!matchesRequestedProposal(prop, targetLotId, proposalId)) {
      clearActiveProposalState({ keepErrors: true });
      state.errors.recovery = "Blocked mismatched recovery proposal from server.";
      render();
      return null;
    }

    const existingRef = getProposalRef(wsId, targetLotId);
    const keepTrace =
      existingRef && String(existingRef.proposalId) === String(prop.id)
        ? existingRef.trace || null
        : null;
    // A late pending snapshot cannot reverse a committed decision or a terminal TTS report.
    if (state.reportedTerminalStatus && prop.status === "awaiting_farmer_approval") {
      state.errors.recovery = d.reconcileFailed;
      return null;
    }
    if (
      state.activeProposal &&
      state.activeProposal.status !== "awaiting_farmer_approval" &&
      prop.status === "awaiting_farmer_approval"
    ) {
      state.proposalNeedsReconcile = false;
      return state.activeProposal;
    }
    state.reportedTerminalStatus = null;
    state.activeProposal = prop;
    state.activeProposalTrace = keepTrace;
    saveProposalRef(wsId, targetLotId, prop.id, keepTrace);

    const stillExpired = isProposalClientExpired(prop);
    state.proposalNeedsReconcile = stillExpired;
    state.errors.recovery = null;
    if (!stillExpired) state.ttsNotice = null;
    scheduleProposalExpiryWatch(prop);
    return prop;
  } catch (err) {
    if (pSeq !== refreshReqSeq) return null;
    if (
      !state.session ||
      state.session.role !== "farmer" ||
      String(state.session.workspace_id) !== String(wsId) ||
      String(state.selectedLotId) !== String(targetLotId)
    ) {
      return null;
    }
    // Discard an unverified cached plan on a failed workspace read. A known
    // terminal result (including a successful decision) remains visible and locked.
    if (reason === "workspace" && !state.reportedTerminalStatus &&
        state.activeProposal?.status === "awaiting_farmer_approval") {
      clearActiveProposalState({ keepErrors: true });
      state.errors.recovery = err.message || d.reconcileFailed;
      render();
      return null;
    }
    // Fail closed (P3-09): keep decision controls disabled until reconciled.
    state.proposalNeedsReconcile = true;
    state.errors.recovery = err.message || d.reconcileFailed;
    return null;
  } finally {
    if (pSeq === refreshReqSeq) {
      state.busy.proposalRefresh = false;
      render();
    }
  }
}

function setLang(code) {
  if (!["bn", "en", "hi", "sat"].includes(code)) return;
  state.lang = code;
  document.documentElement.lang = code;
  savePrefs({ lang: code });
  render();
}

function isOnline() {
  return navigator.onLine !== false;
}

function navigate(route, { pushHash = true } = {}) {
  const safeRoute = ROUTES.has(route) ? route : "welcome";
  state.route = safeRoute;
  if (pushHash && window.location.hash !== `#${safeRoute}`) {
    window.location.hash = `#${safeRoute}`;
  }
  if (!state.reportedTerminalStatus) state.ttsNotice = null;
  render();
  window.scrollTo({ top: 0, behavior: "auto" });
}

function clearRoleScopedMemory() {
  workspaceReqSeq += 1;
  state.harvests = [];
  state.buyers = [];
  state.orders = [];
  state.confirmCancelOrderId = null;
  clearActiveProposalState();
}

async function loadWorkspaceData({ targetLotId = null } = {}) {
  if (!state.session) return;
  const wsSeq = ++workspaceReqSeq;
  const contextSeq = proposalContextSeq;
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
      contextSeq !== proposalContextSeq ||
      !state.session ||
      String(state.session.workspace_id) !== String(wsId) ||
      state.session.role !== role
    ) {
      return;
    }
    state.harvests = Array.isArray(harvests) ? harvests : [];
    state.buyers = Array.isArray(buyers) ? buyers : [];
    state.orders = Array.isArray(orders) ? orders : [];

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
      if (state.busy.recovery || state.busy.decision || state.busy.proposalRefresh) {
        return;
      }
      const boundLotId = state.selectedLotId;
      // P3-01: Strictly look up the selected lot's proposal. Never fall back across lots.
      const ref = getProposalRef(wsId, boundLotId);
      if (!ref || !ref.proposalId) {
        clearActiveProposalState();
        return;
      }
      if (state.activeProposal && !matchesRequestedProposal(state.activeProposal, boundLotId, ref.proposalId)) {
        clearActiveProposalState();
      }
      await refreshProposalById(ref.proposalId, { reason: "workspace", expectedLotId: boundLotId });
    } else {
      // Never retain farmer-private recovery proposals in buyer mode or empty workspaces.
      clearActiveProposalState();
    }
  } catch (err) {
    if (wsSeq !== workspaceReqSeq || contextSeq !== proposalContextSeq) return;
    if (err instanceof ApiError && err.status === 401) return;
    state.errors.global = err.message || "Could not refresh server data.";
  }
}

async function refreshDrafts() {
  state.offlineDrafts = await listOfflineDrafts();
}

function renderShell(innerHtml) {
  const d = getDict(state.lang);
  const online = isOnline();
  const isFarmer = !state.session || state.session.role === "farmer";
  const showNav = !["welcome", "onboarding"].includes(state.route);

  if (!showNav) return innerHtml;

  const navBtn = (route, tab, iconHtml, label, active) => `
    <button type="button" data-action="nav-tab" data-route="${route}" data-tab="${tab || ""}" ${active ? 'aria-current="page"' : ""}
      class="min-h-[56px] py-2 flex flex-col items-center justify-center gap-0.5 text-on-surface font-label ${
        active ? "border-t-4 border-primary font-semibold" : ""
      }">
      ${iconHtml}<span class="text-label-sm sm:text-label-md">${esc(label)}</span>
    </button>`;

  return `<div class="min-h-screen max-w-md md:max-w-3xl lg:max-w-5xl mx-auto flex flex-col relative">
    <header class="sticky top-0 z-20 bg-surface border-b border-outline/25 px-4 md:px-6 py-3 flex flex-col gap-2">
      <div class="flex items-center justify-between gap-2">
        <button type="button" data-action="nav" data-route="home" class="flex items-center gap-2.5 text-left min-h-[48px]">
          ${logoSvg("w-8 h-8 text-primary shrink-0", "fill-surface")}
          <span>
            <span class="font-display text-title-md text-primary leading-tight block">${esc(d.brand)}</span>
            <span class="font-label text-label-sm text-on-surface-variant block">${esc(d.demoBadge)} • ${esc(isFarmer ? d.farmerView : d.buyerDemo)}</span>
          </span>
        </button>
        <div class="flex items-center gap-1.5">
          <button type="button" data-action="toggle-lang" class="min-h-[48px] px-3 rounded-lg bg-surface-container border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center">${esc(d.switchLangLabel)}</button>
          <button type="button" data-action="nav" data-route="settings" aria-label="${esc(d.settings)}" class="min-h-[48px] min-w-[48px] rounded-lg bg-surface-container border border-outline/30 flex items-center justify-center text-on-surface">
            ${icons.settings("w-5 h-5")}
          </button>
        </div>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2 text-on-surface-variant font-label text-label-sm">
        <span class="inline-flex items-center gap-1.5">
          <span class="w-2 h-2 rounded-full ${online ? "bg-risk-low" : "bg-risk-uncertain"}"></span>
          <span>${esc(online ? d.online : d.offline)}</span>
        </span>
        <span>${esc(d.lotsCount((state.harvests || []).length))}</span>
      </div>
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

    <main id="main-content" class="flex-1 px-4 md:px-6 pt-5 pb-28">
      ${innerHtml}
    </main>

    <nav aria-label="Primary navigation" class="fixed bottom-0 left-0 right-0 max-w-md md:max-w-3xl lg:max-w-5xl mx-auto z-20 bg-surface-container border-t border-outline/40 grid grid-cols-4">
      ${navBtn("home", "", icons.home(), d.navHome, state.route === "home" || state.route === "audit")}
      ${navBtn("harvests", "harvests", icons.flower(), d.navHarvests, state.route === "harvests" && state.hoTab !== "orders")}
      ${navBtn("harvests", "orders", icons.orders(), d.navOrders, state.route === "harvests" && state.hoTab === "orders")}
      ${navBtn("buyer", "", icons.shield(), d.navBuyer, state.route === "buyer")}
    </nav>
  </div>`;
}

const ctx = { isOnline };

function render() {
  document.documentElement.lang = state.lang;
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
    default:
      body = renderWelcome(state, ctx);
  }
  appEl.innerHTML = renderShell(body);
  bindDynamicInputs();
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

  const buyerCreateForm = document.getElementById("buyer-create-form");
  if (buyerCreateForm) buyerCreateForm.addEventListener("submit", handleBuyerCreate);

  document.querySelectorAll(".buyer-edit-form").forEach((form) => {
    form.addEventListener("submit", handleBuyerUpdate);
  });

  document.querySelectorAll(".place-order-form").forEach((form) => {
    form.addEventListener("submit", handlePlaceOrder);
  });
}

async function handleStartDemoSession() {
  state.busy.session = true;
  state.errors.session = null;
  state.sessionBanner = null;
  render();
  try {
    const res = await api.createDemoSession("farmer");
    if (state.session && state.session.workspace_id !== res.workspace_id) {
      clearWorkspaceProposals(state.session.workspace_id);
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
    clearRoleScopedMemory();
    await loadWorkspaceData();
    navigate(state.onboarded ? "home" : "onboarding");
  } catch (err) {
    state.errors.session = err.message || "Session creation failed.";
  } finally {
    state.busy.session = false;
    render();
  }
}

async function handleSwitchRole(targetRole, { goHome = false, targetLotId = null } = {}) {
  if (!state.session || state.busy.role) return;
  state.busy.role = true;
  state.errors.buyer = null;
  state.notices.buyer = null;
  render();
  try {
    const res = await api.switchDemoRole(targetRole);
    state.session = {
      workspace_id: res.workspace_id,
      role: res.role,
      mode: res.mode,
      expires_at: res.expires_at,
    };
    clearRoleScopedMemory();
    await loadWorkspaceData({ targetLotId });
    if (goHome) navigate("home");
  } catch (err) {
    state.errors.buyer = err.message || "Could not switch role.";
  } finally {
    state.busy.role = false;
    render();
  }
}

async function handleVoiceStart() {
  state.errors.voice = null;
  state.voiceResult = null;
  try {
    activeRecorder = await startAudioRecording({
      maxSeconds: 25,
      onTick: (sec) => {
        state.voiceSeconds = sec;
        const badge = appEl.querySelector("[data-action='voice-stop']")?.previousElementSibling;
        if (badge) badge.textContent = `${getDict(state.lang).recording} ${sec.toFixed(1)}s`;
      },
      onAutoStop: async () => {
        if (activeRecorder && state.voiceRecording) {
          const rec = await activeRecorder.stop();
          activeRecorder = null;
          state.voiceRecording = false;
          await handleVoiceUpload(rec.blob, rec.filename);
        }
      },
    });
    state.voiceRecording = true;
    state.voiceSeconds = 0;
    render();
  } catch {
    state.errors.voice = getDict(state.lang).micDenied;
    render();
  }
}

async function handleVoiceStop() {
  if (!activeRecorder) return;
  const rec = await activeRecorder.stop();
  activeRecorder = null;
  state.voiceRecording = false;
  await handleVoiceUpload(rec.blob, rec.filename);
}

async function handleVoiceUpload(blob, filename) {
  state.busy.voice = true;
  state.errors.voice = null;
  state.voiceResult = null;
  render();
  try {
    const res = await api.voiceSttExtract(blob, filename, {
      languageHint: state.speechLang || "bn",
      includeTts: state.audioEnabled,
      ttsContainer: "mp3",
    });
    state.voiceResult = res;
    const draft = res.draft || {};
    if (draft.flower_type) state.harvestForm.flower_type = draft.flower_type;
    if (draft.total_kg !== null && draft.total_kg !== undefined) state.harvestForm.total_kg = String(draft.total_kg);
    if (draft.storage_condition) state.harvestForm.storage_condition = draft.storage_condition;
    if (draft.district) state.harvestForm.district = draft.district;
    if (draft.min_acceptable_price_per_kg !== null && draft.min_acceptable_price_per_kg !== undefined) {
      state.harvestForm.min_acceptable_price_per_kg = String(draft.min_acceptable_price_per_kg);
    }
    if (draft.fallback_net_per_kg !== null && draft.fallback_net_per_kg !== undefined) {
      state.harvestForm.fallback_net_per_kg = String(draft.fallback_net_per_kg);
    }
  } catch (err) {
    state.errors.voice = err.message || "Voice extraction failed. Fill manually below.";
  } finally {
    state.busy.voice = false;
    render();
  }
}

function validateHarvestForm(f) {
  if (!f.flower_type) return "Flower type is required.";
  if (!isDecimalPositive(f.total_kg) || !hasMaxDecimals(f.total_kg, 3)) {
    return "Quantity must be > 0 kg (up to 3 decimals).";
  }
  if (!f.storage_condition) return "Storage condition is required.";
  if (!String(f.district || "").trim()) return "District is required.";
  if (!isDecimalNonNegative(f.min_acceptable_price_per_kg) || !hasMaxDecimals(f.min_acceptable_price_per_kg, 2)) {
    return "Minimum price must be >= 0 INR (up to 2 decimals).";
  }
  const fb = f.fallback_net_per_kg === "" ? "0.00" : f.fallback_net_per_kg;
  if (!isDecimalNonNegative(fb) || !hasMaxDecimals(fb, 2)) {
    return "Fallback value must be >= 0 INR (up to 2 decimals).";
  }
  return null;
}

async function handleHarvestSubmit(ev) {
  ev.preventDefault();
  const d = getDict(state.lang);
  const f = state.harvestForm;
  const valErr = validateHarvestForm(f);
  if (valErr) {
    state.errors.harvestForm = valErr;
    state.notices.harvestForm = null;
    render();
    return;
  }

  state.busy.harvestSave = true;
  state.errors.harvestForm = null;
  state.notices.harvestForm = null;
  render();
  try {
    const payload = {
      client_request_id: f.client_request_id || crypto.randomUUID(),
      flower_type: f.flower_type,
      total_kg: String(f.total_kg).trim(),
      storage_condition: f.storage_condition,
      district: String(f.district).trim(),
      min_acceptable_price_per_kg: String(f.min_acceptable_price_per_kg).trim(),
      fallback_net_per_kg: String(f.fallback_net_per_kg === "" ? "0.00" : f.fallback_net_per_kg).trim(),
    };
    const lot = await api.createHarvest(payload);
    state.lastCreatedLotId = lot.id;
    state.selectedLotId = lot.id;
    state.inspectLotId = lot.id;
    state.notices.harvestForm = d.harvestSavedMsg;
    await deleteOfflineDraft(payload.client_request_id);
    await refreshDrafts();
    await loadWorkspaceData();
    state.harvestForm = blankHarvestForm();
  } catch (err) {
    if (err instanceof ApiError && err.networkError) {
      await saveOfflineDraft({ ...f });
      await refreshDrafts();
      state.errors.harvestForm = `${err.message} ${d.draftSavedMsg}`;
    } else {
      state.errors.harvestForm = err.message || "Could not save harvest.";
    }
  } finally {
    state.busy.harvestSave = false;
    render();
  }
}

async function handleSaveDraftOffline() {
  const d = getDict(state.lang);
  await saveOfflineDraft({ ...state.harvestForm });
  await refreshDrafts();
  state.notices.harvestForm = d.draftSavedMsg;
  state.errors.harvestForm = null;
  render();
}

async function handleInspectFilePick(ev) {
  const file = ev.target.files && ev.target.files[0];
  if (!file) return;
  state.busy.compress = true;
  state.errors.inspect = null;
  state.inspectResult = null;
  if (state.inspectImage && state.inspectImage.previewUrl) {
    URL.revokeObjectURL(state.inspectImage.previewUrl);
  }
  render();
  try {
    state.inspectImage = await compressImageToJpeg(file, { maxDim: 1280, quality: 0.82 });
  } catch (err) {
    state.errors.inspect = err.message || "Could not read or compress selected image.";
    state.inspectImage = null;
  } finally {
    state.busy.compress = false;
    render();
  }
}

async function handleRunInspection() {
  const lots = state.harvests || [];
  const lot = lots.find((l) => l.id === state.inspectLotId) || lots[0];
  if (!lot || !state.inspectImage) return;

  state.busy.inspect = true;
  state.errors.inspect = null;
  render();
  try {
    const res = await api.inspectHarvest(
      lot.id,
      state.inspectImage.blob,
      state.inspectImage.filename,
      lot.version
    );
    state.inspectResult = res;
    await loadWorkspaceData();
  } catch (err) {
    state.errors.inspect = err.message || "Inspection failed.";
  } finally {
    state.busy.inspect = false;
    render();
  }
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
  const form = ev.currentTarget;
  const lotId = form.getAttribute("data-lot-id");
  const lotVersion = Number(form.getAttribute("data-lot-version"));
  const selectEl = form.querySelector("select[name='buyer_id']");
  const selectedOpt = selectEl && selectEl.options[selectEl.selectedIndex];
  const buyerVersion = selectedOpt ? Number(selectedOpt.getAttribute("data-buyer-version")) : null;
  const qty = String(form.querySelector("input[name='quantity_kg']").value || "").trim();

  state.busy.order = true;
  state.errors.buyer = null;
  state.notices.buyer = null;
  render();
  try {
    await api.createOrder({
      harvest_lot_id: lotId,
      buyer_id: selectEl.value,
      quantity_kg: qty,
      expected_lot_version: Number.isFinite(lotVersion) ? lotVersion : null,
      expected_buyer_version: Number.isFinite(buyerVersion) ? buyerVersion : null,
    });
    state.notices.buyer = `Platform order placed (${qty} kg).`;
    state.lastCancelledByBuyer = false;
    await loadWorkspaceData();
  } catch (err) {
    // Reconcile server state rather than silently retrying ambiguous mutations.
    await loadWorkspaceData();
    state.errors.buyer = err.message || "Order could not be confirmed. State refreshed from server.";
  } finally {
    state.busy.order = false;
    render();
  }
}

async function handleCancelOrder(orderId) {
  const d = getDict(state.lang);
  state.busy.order = true;
  state.errors.buyer = null;
  state.errors.orders = null;
  state.notices.buyer = null;
  render();
  try {
    const res = await api.cancelOrder(orderId);
    state.confirmCancelOrderId = null;
    const cancelledLotId = res.harvest_lot && res.harvest_lot.id ? res.harvest_lot.id : null;
    const cancelledPlan = matchesRequestedProposal(res.recovery_proposal, cancelledLotId, res.recovery_proposal_id)
      ? res.recovery_proposal
      : null;
    if (state.session && res.recovery_proposal_id && cancelledLotId) {
      saveProposalRef(state.session.workspace_id, cancelledLotId, res.recovery_proposal_id, cancelledPlan?.trace || null);
    }
    if (state.session && state.session.role === "buyer") {
      state.notices.buyer = d.cancelTriggersRecovery;
      state.lastCancelledByBuyer = true;
      state.lastCancelledLotId = cancelledLotId;
      await loadWorkspaceData();
    } else if (res.recovery_proposal && cancelledLotId) {
      // P3-01: Explicitly select the cancelled lot before showing its proposal.
      state.selectedLotId = cancelledLotId;
      clearActiveProposalState();
      if (cancelledPlan) {
        state.activeProposal = cancelledPlan;
        state.activeProposalTrace = cancelledPlan.trace || null;
        state.proposalNeedsReconcile = isProposalClientExpired(cancelledPlan);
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
  if (!state.session || state.session.role !== "farmer" || !wsId || !lotId || state.busy.decision) return;
  // P3-01: Clear previous proposal immediately and ignore superseded responses.
  state.selectedLotId = lotId;
  clearActiveProposalState();
  const pSeq = proposalContextSeq;
  state.busy.recovery = true;
  render();
  try {
    const prop = await api.proposeRecovery(lotId);
    if (pSeq !== proposalContextSeq) return;
    if (
      !state.session ||
      state.session.role !== "farmer" ||
      String(state.session.workspace_id) !== String(wsId) ||
      String(state.selectedLotId) !== String(lotId)
    ) {
      return;
    }
    if (!isProposalBoundToContext(prop, state.session, lotId)) {
      state.activeProposal = null;
      state.activeProposalTrace = null;
      state.errors.recovery = "Server returned a proposal for a different harvest lot.";
      return;
    }
    state.activeProposal = prop;
    state.activeProposalTrace = prop.trace || null;
    state.proposalNeedsReconcile = isProposalClientExpired(prop);
    saveProposalRef(wsId, lotId, prop.id, prop.trace || null);
    scheduleProposalExpiryWatch(prop);
  } catch (err) {
    if (pSeq !== proposalContextSeq) return;
    // Never retain stale previous proposal when recomputation fails.
    state.activeProposal = null;
    state.activeProposalTrace = null;
    state.errors.recovery = err.message || "Could not compute recovery plan.";
  } finally {
    if (pSeq === proposalContextSeq) {
      state.busy.recovery = false;
      render();
    }
  }
}

async function handleApproveOrReject(kind, proposalId) {
  const d = getDict(state.lang);
  const prop = state.activeProposal;
  // P3-01: Strictly prevent approve/reject actions on mismatched proposals.
  if (
    !prop ||
    String(prop.id) !== String(proposalId) ||
    !isProposalBoundToContext(prop, state.session, state.selectedLotId)
  ) {
    state.errors.recovery = "Blocked action: proposal does not match the selected harvest lot.";
    render();
    return;
  }
  if (
    prop.status !== "awaiting_farmer_approval" ||
    state.proposalNeedsReconcile ||
    state.busy.proposalRefresh ||
    state.busy.decision ||
    state.busy.recovery
  ) {
    return;
  }
  // P3-09: Refuse stale decisions past expiry and refresh authoritative state.
  if (isProposalClientExpired(prop)) {
    state.proposalNeedsReconcile = true;
    state.ttsNotice = d.proposalExpiredNotice;
    await refreshProposalById(prop.id, {
      reason: "expired",
      expectedLotId: prop.harvest_lot_id,
    });
    return;
  }

  const wsId = state.session.workspace_id;
  const lotId = prop.harvest_lot_id;
  const pSeq = ++decisionReqSeq;
  invalidateProposalAudio();
  state.busy.decision = true;
  state.errors.recovery = null;
  state.ttsNotice = null;
  render();
  try {
    const updated = kind === "approve"
      ? (await api.approveRecovery(proposalId)).proposal
      : await api.rejectRecovery(proposalId);
    if (
      pSeq !== decisionReqSeq ||
      state.session?.workspace_id !== wsId ||
      state.selectedLotId !== lotId
    ) return;
    const expectedStatus = kind === "approve" ? "approved_executed" : "rejected_by_farmer";
    if (!matchesRequestedProposal(updated, lotId, proposalId) || updated.status !== expectedStatus) {
      // The mutation may have committed. Only a GET for the original ID can resolve it.
      throw new Error(d.reconcileFailed);
    }
    state.activeProposal = updated;
    state.proposalNeedsReconcile = false;
    state.authoritativeTts = null;
    scheduleProposalExpiryWatch(updated);
    state.busy.decision = false;
    await loadWorkspaceData();
  } catch (err) {
    if (pSeq !== decisionReqSeq) return;
    // Never silently retry approve/reject; lock controls and reconcile authoritative state.
    state.busy.decision = false;
    state.proposalNeedsReconcile = true;
    state.errors.recovery = err.message || d.reconcileFailed;
    await refreshProposalById(proposalId, {
      reason: "decision_failed",
      expectedLotId: lotId,
    });
  } finally {
    if (pSeq === decisionReqSeq) {
      state.busy.decision = false;
      render();
    }
  }
}

async function handlePlayTts(proposalId, language) {
  const d = getDict(state.lang);
  const prop = state.activeProposal;
  // P3-01: Refuse audio requests for mismatched proposals.
  if (
    !prop ||
    String(prop.id) !== String(proposalId) ||
    !isProposalBoundToContext(prop, state.session, state.selectedLotId)
  ) {
    state.errors.recovery = "Blocked audio action: proposal does not match the selected harvest lot.";
    render();
    return;
  }
  if (
    state.busy.decision ||
    state.busy.proposalRefresh ||
    state.busy.tts ||
    state.proposalNeedsReconcile ||
    isProposalClientExpired(prop)
  ) return;
  if (state.audioPlayingId === proposalId) {
    stopActiveAudio();
    state.audioPlayingId = null;
    render();
    return;
  }
  stopActiveAudio();
  state.audioPlayingId = null;

  const wsId = state.session.workspace_id;
  const lotId = prop.harvest_lot_id;
  const expectedStatus = prop.status;
  const pSeq = ++ttsReqSeq;
  state.busy.tts = true;
  state.ttsNotice = null;
  render();
  try {
    const res = await api.voiceTts({ proposalId, language, container: "mp3" });
    if (
      pSeq !== ttsReqSeq ||
      !state.session ||
      state.session.role !== "farmer" ||
      String(state.session.workspace_id) !== String(wsId) ||
      String(state.selectedLotId) !== String(lotId) ||
      !state.activeProposal ||
      String(state.activeProposal.id) !== String(proposalId)
    ) {
      return;
    }
    if (res.proposal_id !== proposalId) {
      return;
    }

    // P3-09: Capture authoritative text returned by TTS.
    if (res.text || res.spoken_text) {
      state.authoritativeTts = {
        proposalId,
        status: res.proposal_status || expectedStatus,
        language: res.language || language,
        text: res.text || res.spoken_text,
        spokenText: res.spoken_text || res.text,
      };
    }

    // P3-09: On TTS status disagreement, immediately disable decisions & reconcile from server.
    if (res.proposal_status && res.proposal_status !== expectedStatus) {
      state.proposalNeedsReconcile = true;
      if (res.proposal_status !== "awaiting_farmer_approval") {
        state.reportedTerminalStatus = res.proposal_status;
      }
      state.ttsNotice = [d.ttsStatusMismatchNotice, res.text || res.spoken_text].filter(Boolean).join(" ");
      await refreshProposalById(proposalId, {
        reason: "tts_status_disagreement",
        expectedLotId: lotId,
      });
      return;
    }

    if (isProposalClientExpired(state.activeProposal)) {
      state.proposalNeedsReconcile = true;
      state.ttsNotice = d.proposalExpiredNotice;
      await refreshProposalById(proposalId, {
        reason: "expired",
        expectedLotId: lotId,
      });
      return;
    }

    if (res.audio && res.audio.audio_base64) {
      const audioEl = await playBase64Audio(res.audio);
      if (pSeq !== ttsReqSeq) return;
      state.audioPlayingId = proposalId;
      audioEl.addEventListener("ended", () => {
        if (state.audioPlayingId === proposalId) {
          state.audioPlayingId = null;
          render();
        }
      });
    } else {
      state.ttsNotice = `${d.ttsUnavailableFallback} (${res.fallback_reason || "text_only"})`;
    }
  } catch (err) {
    if (pSeq !== ttsReqSeq) return;
    state.ttsNotice = `${d.ttsUnavailableFallback} (${err.message})`;
  } finally {
    if (pSeq === ttsReqSeq) {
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
    case "switch-role":
      await handleSwitchRole(btn.getAttribute("data-role"));
      break;
    case "switch-role-home":
      await handleSwitchRole("farmer", { goHome: true, targetLotId: state.lastCancelledLotId });
      break;
    case "open-voice":
      state.errors.voice = null;
      state.errors.harvestForm = null;
      state.notices.harvestForm = null;
      navigate("voice");
      break;
    case "open-inspect": {
      const lotId = btn.getAttribute("data-lot-id");
      if (lotId) state.inspectLotId = lotId;
      state.errors.inspect = null;
      state.inspectResult = null;
      navigate("inspect");
      break;
    }
    case "open-audit": {
      const pid = btn.getAttribute("data-proposal-id");
      navigate("audit");
      // P3-09: ALWAYS refresh authoritative proposal state on audit entry,
      // even when the same proposal ID is already in memory.
      if (
        pid &&
        state.activeProposal &&
        String(state.activeProposal.id) === String(pid) &&
        isProposalBoundToContext(state.activeProposal, state.session, state.selectedLotId)
      ) {
        await refreshProposalById(pid, {
          reason: "audit_entry",
          expectedLotId: state.selectedLotId,
        });
      } else if (pid && state.session && state.session.role === "farmer" && state.selectedLotId) {
        const ref = getProposalRef(state.session.workspace_id, state.selectedLotId);
        if (ref && String(ref.proposalId) === String(pid)) {
          await refreshProposalById(pid, {
            reason: "audit_entry",
            expectedLotId: state.selectedLotId,
          });
        } else {
          state.errors.recovery = "Blocked mismatched recovery proposal for selected harvest.";
          render();
        }
      }
      break;
    }
    case "refresh-proposal": {
      const pid = btn.getAttribute("data-proposal-id");
      if (pid) {
        await refreshProposalById(pid, {
          reason: "manual",
          expectedLotId: state.selectedLotId,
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
    case "save-draft-offline":
      await handleSaveDraftOffline();
      break;
    case "submit-draft": {
      const draftId = btn.getAttribute("data-draft-id");
      const draft = state.offlineDrafts.find((x) => x.client_request_id === draftId);
      if (draft) {
        state.harvestForm = {
          client_request_id: draft.client_request_id,
          flower_type: draft.flower_type || "marigold",
          total_kg: draft.total_kg || "",
          storage_condition: draft.storage_condition || "shaded",
          district: draft.district || "",
          min_acceptable_price_per_kg: draft.min_acceptable_price_per_kg || "",
          fallback_net_per_kg: draft.fallback_net_per_kg || "0.00",
        };
        navigate("voice");
      }
      break;
    }
    case "delete-draft":
      await deleteOfflineDraft(btn.getAttribute("data-draft-id"));
      await refreshDrafts();
      render();
      break;
    case "run-inspection":
      await handleRunInspection();
      break;
    case "cancel-order-prompt":
      state.confirmCancelOrderId = btn.getAttribute("data-order-id");
      render();
      break;
    case "cancel-order-abort":
      state.confirmCancelOrderId = null;
      render();
      break;
    case "cancel-order":
      await handleCancelOrder(btn.getAttribute("data-order-id"));
      break;
    case "propose-recovery":
      await handleProposeRecovery(btn.getAttribute("data-lot-id"));
      break;
    case "propose-recovery-nav": {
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
    case "verify-session":
      try {
        const info = await api.getMySession();
        state.session = info;
        state.sessionBanner = null;
        state.notices.settings = `Verified session: ${info.role} (${info.workspace_id.slice(0, 8)}…)`;
      } catch (err) {
        state.session = null;
        state.notices.settings = `Session invalid/expired: ${err.message}`;
      }
      render();
      break;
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
    // P3-01: Clear previous lot's proposal immediately before fetching the new lot.
    clearActiveProposalState();
    render();
    loadWorkspaceData({ targetLotId: el.value }).then(render);
  } else if (action === "set-inspect-lot") {
    state.inspectLotId = el.value;
    state.inspectResult = null;
  }
});

window.addEventListener("hashchange", () => {
  const h = window.location.hash.replace(/^#/, "");
  if (ROUTES.has(h) && h !== state.route) {
    state.route = h;
    render();
    if (h === "audit" && state.activeProposal && isProposalBoundToContext(state.activeProposal, state.session, state.selectedLotId)) {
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
  state.session = null;
  state.sessionBanner = `${getDict(state.lang).sessionExpiredBanner} (${detail})`;
  clearRoleScopedMemory();
  render();
});

async function boot() {
  await refreshDrafts();
  try {
    const info = await api.getMySession();
    state.session = info;
    await loadWorkspaceData();
  } catch {
    state.session = null;
  }

  const hashRoute = window.location.hash.replace(/^#/, "");
  if (ROUTES.has(hashRoute)) {
    state.route = hashRoute;
  } else if (state.session) {
    state.route = "home";
  } else {
    state.route = "welcome";
  }
  render();
}

boot();
