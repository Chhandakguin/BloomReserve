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
  confirmCancelOrderId: null,
  hoTab: "harvests",
  harvestForm: blankHarvestForm(),
  voiceResult: null,
  voiceRecording: false,
  voiceSeconds: 0,
  activeProposal: null,
  activeProposalTrace: null,
  audioPlayingId: null,
  ttsNotice: null,
  offlineDrafts: [],
  busy: {},
  errors: {},
  notices: {},
};

let activeRecorder = null;
const appEl = document.getElementById("app");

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
  state.ttsNotice = null;
  render();
  window.scrollTo({ top: 0, behavior: "auto" });
}

function clearRoleScopedMemory() {
  state.harvests = [];
  state.buyers = [];
  state.orders = [];
  state.activeProposal = null;
  state.activeProposalTrace = null;
  state.confirmCancelOrderId = null;
}

async function loadWorkspaceData() {
  if (!state.session) return;
  try {
    const [harvests, buyers, orders] = await Promise.all([
      api.listHarvests(),
      api.listBuyers(),
      api.listOrders(),
    ]);
    state.harvests = Array.isArray(harvests) ? harvests : [];
    state.buyers = Array.isArray(buyers) ? buyers : [];
    state.orders = Array.isArray(orders) ? orders : [];

    if (state.harvests.length > 0) {
      if (!state.selectedLotId || !state.harvests.some((l) => l.id === state.selectedLotId)) {
        state.selectedLotId = state.harvests[0].id;
      }
      if (!state.inspectLotId || !state.harvests.some((l) => l.id === state.inspectLotId)) {
        state.inspectLotId = state.selectedLotId;
      }
    }

    if (state.session.role === "farmer") {
      const ref = getProposalRef(state.session.workspace_id, state.selectedLotId) ||
        getProposalRef(state.session.workspace_id, null);
      if (ref && ref.proposalId) {
        try {
          const prop = await api.getRecovery(ref.proposalId);
          state.activeProposal = prop;
          state.activeProposalTrace = ref.trace || null;
        } catch {
          state.activeProposal = null;
        }
      } else {
        state.activeProposal = null;
      }
    } else {
      // Never retain farmer-private recovery proposals in buyer mode memory.
      state.activeProposal = null;
      state.activeProposalTrace = null;
    }
  } catch (err) {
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

async function handleSwitchRole(targetRole, { goHome = false } = {}) {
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
    await loadWorkspaceData();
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
    if (state.session && res.recovery_proposal_id && res.harvest_lot) {
      saveProposalRef(
        state.session.workspace_id,
        res.harvest_lot.id,
        res.recovery_proposal_id,
        res.recovery_proposal && res.recovery_proposal.trace ? res.recovery_proposal.trace : null
      );
    }
    if (state.session && state.session.role === "buyer") {
      state.notices.buyer = d.cancelTriggersRecovery;
      state.lastCancelledByBuyer = true;
    } else if (res.recovery_proposal) {
      state.activeProposal = res.recovery_proposal;
      state.activeProposalTrace = res.recovery_proposal.trace || null;
      navigate("home");
    }
    await loadWorkspaceData();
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
  state.busy.recovery = true;
  state.errors.recovery = null;
  state.ttsNotice = null;
  render();
  try {
    const prop = await api.proposeRecovery(lotId);
    state.activeProposal = prop;
    state.activeProposalTrace = prop.trace || null;
    if (state.session) {
      saveProposalRef(state.session.workspace_id, lotId, prop.id, prop.trace || null);
    }
  } catch (err) {
    state.errors.recovery = err.message || "Could not compute recovery plan.";
  } finally {
    state.busy.recovery = false;
    render();
  }
}

async function handleApproveOrReject(kind, proposalId) {
  state.busy.decision = true;
  state.errors.recovery = null;
  state.ttsNotice = null;
  render();
  try {
    if (kind === "approve") {
      const res = await api.approveRecovery(proposalId);
      state.activeProposal = res.proposal;
    } else {
      const prop = await api.rejectRecovery(proposalId);
      state.activeProposal = prop;
    }
    await loadWorkspaceData();
  } catch (err) {
    // Never silently retry approve/reject; refresh authoritative server state instead.
    await loadWorkspaceData();
    state.errors.recovery = err.message || "Decision failed. Refreshed current proposal state.";
  } finally {
    state.busy.decision = false;
    render();
  }
}

async function handlePlayTts(proposalId, language) {
  const d = getDict(state.lang);
  if (state.audioPlayingId === proposalId) {
    stopActiveAudio();
    state.audioPlayingId = null;
    render();
    return;
  }
  stopActiveAudio();
  state.busy.tts = true;
  state.ttsNotice = null;
  render();
  try {
    const res = await api.voiceTts({ proposalId, language, container: "mp3" });
    if (res.audio && res.audio.audio_base64) {
      const audioEl = await playBase64Audio(res.audio);
      state.audioPlayingId = proposalId;
      audioEl.addEventListener("ended", () => {
        state.audioPlayingId = null;
        render();
      });
    } else {
      state.ttsNotice = `${d.ttsUnavailableFallback} (${res.fallback_reason || "text_only"})`;
    }
  } catch (err) {
    state.ttsNotice = `${d.ttsUnavailableFallback} (${err.message})`;
  } finally {
    state.busy.tts = false;
    render();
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
      await handleSwitchRole("farmer", { goHome: true });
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
      if (pid && (!state.activeProposal || state.activeProposal.id !== pid)) {
        try {
          state.activeProposal = await api.getRecovery(pid);
        } catch (err) {
          state.errors.recovery = err.message;
        }
      }
      navigate("audit");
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
    loadWorkspaceData().then(render);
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
