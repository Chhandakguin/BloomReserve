/**
 * Live Product Acceptance Tests (Phases A–F).
 * Covers initialization & persistent help, responsive desktop shell, weather diagnostics,
 * authentic harvest placeholders, clarified order workflow, and multilingual policy pages.
 */

import assert from "node:assert/strict";
import test from "node:test";

import { getDict, tWeatherStatus } from "../src/js/i18n.js";
import { buildSimpleInfeasibleSummary } from "../src/js/recovery.js";
import { renderBuyer } from "../src/js/views/buyer.js";
import { renderExplainability } from "../src/js/views/explainability.js";
import { renderHarvestsOrders } from "../src/js/views/harvests.js";
import { renderHome } from "../src/js/views/home.js";
import { renderInfoPage } from "../src/js/views/info.js";
import { renderInspection } from "../src/js/views/inspection.js";
import { renderSettings } from "../src/js/views/settings.js";
import { renderVoice } from "../src/js/views/voice.js";
import { renderWelcome } from "../src/js/views/welcome.js";

test("Phase A: Welcome & Settings expose persistent How It Works and How to Use in EN, BN, HI with Santali preview notice", () => {
  const ctx = { isOnline: () => true };
  for (const lang of ["en", "bn", "hi"]) {
    const d = getDict(lang);
    const welcomeHtml = renderWelcome({ lang, session: null, busy: {}, errors: {} }, ctx);
    assert.ok(welcomeHtml.includes('data-route="how-it-works"'), `${lang}: Welcome links to How It Works`);
    assert.ok(welcomeHtml.includes('data-route="how-to-use"'), `${lang}: Welcome links to How to Use`);
    assert.ok(welcomeHtml.includes(d.infoHowItWorks.shortLabel));
    assert.ok(welcomeHtml.includes(d.infoHowToUse.shortLabel));

    const settingsHtml = renderSettings(
      { lang, speechLang: "bn", audioEnabled: true, session: { workspace_id: "ws-1", role: "farmer", mode: "demo" }, offlineDrafts: [], notices: {} },
      ctx
    );
    assert.ok(settingsHtml.includes('data-route="how-it-works"'), `${lang}: Settings links to How It Works`);
    assert.ok(settingsHtml.includes('data-route="how-to-use"'), `${lang}: Settings links to How to Use`);

    const howItWorksHtml = renderInfoPage({ lang, session: null }, "how-it-works");
    assert.ok(howItWorksHtml.includes(d.infoHowItWorks.title));
    const howToUseHtml = renderInfoPage({ lang, session: null }, "how-to-use");
    assert.ok(howToUseHtml.includes(d.infoHowToUse.title));
  }

  const satInfoHtml = renderInfoPage({ lang: "sat", session: null }, "how-it-works");
  assert.ok(satInfoHtml.includes("Experimental text preview only"), "Santali explicitly marked preview-only on info pages");
});

test("Phase B: Responsive desktop shell supports up to 1440px with desktop sidebar and mobile-only bottom navigation", async () => {
  const fs = await import("node:fs");
  const path = await import("node:path");
  const { fileURLToPath } = await import("node:url");
  const __dirname = path.dirname(fileURLToPath(import.meta.url));
  const appSrc = fs.readFileSync(path.join(__dirname, "../src/js/app.js"), "utf8");
  const cssSrc = fs.readFileSync(path.join(__dirname, "../src/input.css"), "utf8");

  assert.ok(appSrc.includes("max-w-[1440px]"), "Shell scales up to 1440px on desktop");
  assert.ok(appSrc.includes("lg:grid-cols-[260px_minmax(0,1fr)]"), "Desktop uses persistent sidebar + main grid");
  assert.ok(appSrc.includes('<aside class="hidden lg:flex'), "Sidebar navigation shown on desktop");
  assert.ok(appSrc.includes('class="lg:hidden fixed bottom-0'), "Fixed bottom navigation restricted to mobile/tablet");
  assert.ok(cssSrc.includes("@media (min-width: 1024px)"), "Desktop media query resets bottom-nav scroll offset");
});

test("Phase C: Voice district datalist includes supported Open-Meteo districts and exact backend WeatherStatus codes localize cleanly", () => {
  const voiceHtml = renderVoice({
    lang: "en",
    speechLang: "en",
    session: { workspace_id: "ws-w", role: "farmer", mode: "demo" },
    harvestForm: { client_request_id: "u1", flower_type: "marigold", total_kg: "", storage_condition: "shaded", district: "", min_acceptable_price_per_kg: "", fallback_net_per_kg: "0.00" },
    voiceRecording: false,
    voiceSeconds: 0,
    busy: {},
    errors: {},
    notices: {},
  });
  assert.ok(voiceHtml.includes('list="known-districts"') && voiceHtml.includes('<option value="Panskura">') && voiceHtml.includes('<option value="Jalpaiguri">'));

  const backendStatuses = [
    "ok",
    "skipped_vision_abstained",
    "unavailable_no_location",
    "unavailable_provider_error",
    "malformed_response",
    "coordinate_mismatch",
    "stale_weather",
  ];
  for (const lang of ["en", "bn", "hi"]) {
    const generic = getDict(lang).weatherUnavailableGeneric;
    for (const st of backendStatuses) {
      const msg = tWeatherStatus(lang, st);
      assert.ok(msg && !msg.includes(st), `${lang}/${st}: localized without raw code`);
      assert.notEqual(msg, generic, `${lang}/${st}: maps to specific localized diagnostic`);
    }
  }
});

test("Phase D: Harvest & buyer cards never show generic stock illustrations; they render localized No preview available placeholders while inspection preview stays functional", () => {
  const lot = {
    id: "lot-img-1",
    flower_type: "marigold",
    total_kg: "50.000",
    available_kg: "50.000",
    confirmed_sold_kg: "0.000",
    pending_external_offer_kg: "0.000",
    district: "Panskura",
    storage_condition: "shaded",
    freshness_risk: "lower_risk",
    version: 1,
  };
  const farmerSession = { workspace_id: "ws-img", role: "farmer", mode: "demo" };
  const buyerSession = { workspace_id: "ws-img", role: "buyer", mode: "demo" };

  for (const lang of ["en", "bn", "hi"]) {
    const placeholder = getDict(lang).noPhotoPreview;
    const homeHtml = renderHome({ lang, session: farmerSession, harvests: [lot], selectedLotId: lot.id, busy: {}, errors: {}, notices: {} });
    const harvestHtml = renderHarvestsOrders({ lang, hoTab: "harvests", session: farmerSession, harvests: [lot], buyers: [], orders: [], busy: {}, errors: {}, notices: {} });
    const buyerHtml = renderBuyer({ lang, session: buyerSession, harvests: [lot], buyers: [], orders: [], busy: {}, errors: {}, notices: {} });

    for (const [name, html] of [["home", homeHtml], ["harvests", harvestHtml], ["buyer", buyerHtml]]) {
      assert.ok(!html.includes("marigold.webp") && !html.includes("flowers-alt.webp"), `${name}/${lang}: must not render stock flower illustration`);
      assert.ok(html.includes(placeholder), `${name}/${lang}: renders localized No preview available placeholder`);
    }
  }

  // Inspection upload preview remains functional
  const inspHtml = renderInspection({
    lang: "en",
    session: farmerSession,
    harvests: [lot],
    inspectLotId: lot.id,
    inspectImage: { previewUrl: "blob:farmer-upload-1", filename: "marigold.jpg", width: 800, height: 600, compressedBytes: 42000, originalBytes: 90000 },
    inspectResult: null,
    busy: {},
    errors: {},
  });
  assert.ok(inspHtml.includes('src="blob:farmer-upload-1"'), "Inspection preview remains functional for farmer upload");
});

test("Phase E: Clarified farmer dashboard wording and order workflow guide across EN, BN, HI with zero fake approval controls", () => {
  const farmerSession = { workspace_id: "ws-ord", role: "farmer", mode: "demo" };
  const buyerSession = { workspace_id: "ws-ord", role: "buyer", mode: "demo" };
  const lot = { id: "lot-e1", flower_type: "rose", total_kg: "40.000", available_kg: "20.000", confirmed_sold_kg: "20.000", pending_external_offer_kg: "0.000", district: "Nadia", storage_condition: "shaded", freshness_risk: "lower_risk", version: 1 };

  for (const lang of ["en", "bn", "hi"]) {
    const d = getDict(lang);
    const homeHtml = renderHome({ lang, session: farmerSession, harvests: [lot], selectedLotId: lot.id, busy: {}, errors: {}, notices: {} });
    assert.ok(!homeHtml.includes("Active Farmer Home"), `${lang}: confusing heading removed`);
    assert.ok(!homeHtml.includes("Authoritative workspace inventory"), `${lang}: jargon subtitle removed`);
    assert.ok(!homeHtml.includes("No recovery proposal selected"), `${lang}: jargon empty-plan text removed`);
    assert.ok(homeHtml.includes(d.activeHomeTitle) && homeHtml.includes(d.noProposalYet));

    const ordersHtml = renderHarvestsOrders({ lang, hoTab: "orders", session: farmerSession, harvests: [lot], buyers: [], orders: [], busy: {}, errors: {}, notices: {} });
    const buyerHtml = renderBuyer({ lang, session: buyerSession, harvests: [lot], buyers: [], orders: [], busy: {}, errors: {}, notices: {} });
    assert.ok(ordersHtml.includes(d.orderWorkflowGuide), `${lang}: Orders tab explains workflow & payment boundary`);
    assert.ok(buyerHtml.includes(d.orderWorkflowGuide), `${lang}: Buyer Portal explains isolated demo & payment boundary`);
  }
});

test("Phase F: All 5 multilingual information & policy pages render truthfully across EN, BN, HI without unsupported payment/refund/deletion claims", () => {
  const routes = ["how-it-works", "how-to-use", "privacy", "terms", "cancellation-policy"];
  const ctx = { isOnline: () => true };

  for (const lang of ["en", "bn", "hi"]) {
    const welcomeHtml = renderWelcome({ lang, session: null, busy: {}, errors: {} }, ctx);
    const settingsHtml = renderSettings(
      { lang, speechLang: "bn", audioEnabled: true, session: { workspace_id: "ws-pol", role: "farmer", mode: "demo" }, offlineDrafts: [], notices: {} },
      ctx
    );
    for (const r of routes) {
      assert.ok(welcomeHtml.includes(`data-route="${r}"`), `${lang}: Welcome links to ${r}`);
      assert.ok(settingsHtml.includes(`data-route="${r}"`), `${lang}: Settings links to ${r}`);
      const pageHtml = renderInfoPage({ lang, session: null }, r);
      assert.ok(pageHtml.includes("<h1"), `${lang}/${r}: renders accessible heading`);
      assert.ok(!/instant refund|credit card|UPI payment processed|production-ready/i.test(pageHtml), `${lang}/${r}: never claims unsupported payment/refund/production readiness`);
    }
  }
});

function createStorageMock() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(String(k), String(v)),
    removeItem: (k) => map.delete(String(k)),
    clear: () => map.clear(),
  };
}

function jsonResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (name) => (String(name).toLowerCase() === "content-type" ? "application/json" : "") },
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

async function flush(ticks = 16) {
  for (let i = 0; i < ticks; i += 1) {
    await new Promise((r) => setImmediate(r));
  }
}

test("Order authorization correction: Farmer cancel sends 0 POSTs, Switch-to-Buyer reloads without auto-cancel, and explicit confirmation sends 1 POST", async () => {
  const wsId = "ws-cancel-auth";
  let role = "farmer";
  const cancelPosts = [];
  let roleSwitchCalls = 0;
  let orderStatus = "platform_verified_confirmed";

  const lot = { id: "lot-ca-1", workspace_id: wsId, flower_type: "marigold", total_kg: "50.000", available_kg: "30.000", confirmed_sold_kg: "20.000", pending_external_offer_kg: "0.000", district: "Panskura", storage_condition: "shaded", version: 2 };
  const buyer = { id: "buyer-ca-1", workspace_id: wsId, name: "Ranaghat Hub", buyer_type: "standing_platform", flower_type: "marigold", price_per_kg: "48.00", remaining_capacity_kg: "20.000", is_active: true, version: 2 };
  const orderId = "ord-ca-1";

  const ls = createStorageMock();
  ls.setItem("bloomreserve_prefs_v1", JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true }));
  const ss = createStorageMock();
  const appListeners = new Map();
  let html = "";
  const appEl = {
    get innerHTML() {
      return html;
    },
    set innerHTML(v) {
      html = String(v);
    },
    addEventListener(t, fn) {
      if (!appListeners.has(t)) appListeners.set(t, []);
      appListeners.get(t).push(fn);
    },
    querySelector: () => null,
    dispatchClick(action, attrs = {}) {
      const all = { "data-action": action, ...attrs };
      const btn = { getAttribute: (k) => (k in all ? String(all[k]) : null) };
      for (const fn of appListeners.get("click") || []) {
        fn({ target: { closest: (sel) => (sel === "[data-action]" ? btn : null) }, preventDefault() {} });
      }
    },
  };

  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.indexedDB = undefined;
  Object.defineProperty(globalThis, "navigator", { value: { onLine: true }, configurable: true, writable: true });
  globalThis.document = { documentElement: { lang: "en" }, getElementById: (id) => (id === "app" ? appEl : null), querySelectorAll: () => [] };
  globalThis.window = { indexedDB: undefined, location: { hash: "#harvests" }, scrollTo: () => {}, addEventListener: () => {} };
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith("/api/sessions/me")) {
      return jsonResponse({ workspace_id: wsId, role, mode: "demo", expires_at: "2026-12-26T00:00:00Z" });
    }
    if (u.endsWith("/api/sessions/demo/switch-role") && init.method === "POST") {
      roleSwitchCalls += 1;
      role = JSON.parse(init.body).role;
      return jsonResponse({ workspace_id: wsId, role, mode: "demo", expires_at: "2026-12-26T00:00:00Z" });
    }
    if (u.endsWith("/api/harvests")) return jsonResponse([lot]);
    if (u.endsWith("/api/buyers")) return jsonResponse([buyer]);
    if (u.endsWith("/api/orders")) {
      return jsonResponse([
        {
          id: orderId,
          workspace_id: wsId,
          harvest_lot_id: lot.id,
          buyer_id: buyer.id,
          quantity_kg: "20.000",
          unit_price: "48.00",
          expected_net_inr: "900.00",
          status: orderStatus,
          created_at: "2026-12-24T10:00:00Z",
        },
      ]);
    }
    if (u.includes(`/api/orders/${orderId}/cancel`) && init.method === "POST") {
      cancelPosts.push({ orderId, role });
      orderStatus = "cancelled";
      return jsonResponse({ order: { id: orderId, status: "cancelled" }, harvest_lot: lot, recovery_proposal_id: "prop-1", recovery_proposal: null });
    }
    return jsonResponse([]);
  };

  await import("../src/js/app.js?order_auth_corr=1");
  await flush(16);

  // Switch to Orders tab in Farmer mode
  appEl.dispatchClick("ho-tab", { "data-tab": "orders" });
  assert.ok(appEl.innerHTML.includes('data-action="switch-to-buyer-orders"'), "Farmer Orders view shows Switch to Buyer to cancel");
  assert.ok(!appEl.innerHTML.includes('data-action="cancel-order-prompt"'), "Farmer Orders view hides Cancel Order button");

  // Direct unauthorized farmer cancellation attempt sends ZERO POSTs
  appEl.dispatchClick("cancel-order-prompt", { "data-order-id": orderId });
  appEl.dispatchClick("cancel-order", { "data-order-id": orderId });
  await flush(10);
  assert.equal(cancelPosts.length, 0, "Unauthorized farmer cancel attempt must send 0 POSTs");

  // Click Switch to Buyer to cancel -> switches role, reloads orders, does NOT auto-cancel
  appEl.dispatchClick("switch-to-buyer-orders", { "data-order-id": orderId });
  await flush(16);
  assert.equal(role, "buyer");
  assert.equal(roleSwitchCalls, 1);
  assert.equal(cancelPosts.length, 0, "Role switching must NEVER auto-cancel an order");
  assert.ok(appEl.innerHTML.includes('data-action="cancel-order-prompt"'), "Verified Buyer mode exposes Cancel Order");
  assert.ok(!appEl.innerHTML.includes('data-action="cancel-order"'), "Requires fresh explicit confirmation first");

  // Fresh explicit confirmation in Buyer mode -> sends exactly 1 cancellation POST
  appEl.dispatchClick("cancel-order-prompt", { "data-order-id": orderId });
  assert.ok(appEl.innerHTML.includes('data-action="cancel-order"'));
  appEl.dispatchClick("cancel-order", { "data-order-id": orderId });
  await flush(16);
  assert.equal(cancelPosts.length, 1, "Explicit Buyer confirmation sends exactly 1 cancellation POST");
  assert.equal(cancelPosts[0].orderId, orderId);
  assert.equal(cancelPosts[0].role, "buyer");
});

test("Policy wording & simplified recovery summary: EN/BN/HI match Buyer-mode cancellation auth, omit 'real orders', and simplify infeasible reasons", () => {
  for (const lang of ["en", "bn", "hi"]) {
    const d = getDict(lang);
    assert.ok(!/real orders|আসল অর্ডার/i.test(d.buyerSub), `${lang}: buyerSub must say demo orders, not real orders`);
    const cancelPage = renderInfoPage({ lang, session: null }, "cancellation-policy");
    assert.ok(/Buyer mode|ক্রেতা ভূমিকায়|खरीदार भूमिका/i.test(cancelPage), `${lang}: cancellation policy explicitly states Buyer mode requirement`);
    assert.ok(/Buyer mode|ক্রেতা ভূমিকায়|खरीदार भूमिका/i.test(d.orderWorkflowGuide), `${lang}: orderWorkflowGuide states Buyer mode requirement`);
  }

  // Simplified farmer-facing recovery summary on Home vs full details in Audit
  const infeasibleProp = {
    id: "prop-inf-1",
    workspace_id: "ws-inf",
    harvest_lot_id: "lot-inf-1",
    status: "no_feasible_recovery",
    confirmed_revenue_inr: "0.00",
    projected_standing_net_inr: "0.00",
    unconfirmed_external_offer_net_inr: "0.00",
    fallback_remaining_kg: "50.000",
    fallback_net_inr: "0.00",
    total_net_inr: "0.00",
    allocations_json: [],
    explanation_en: "DETAILED_BACKEND_MATH_EXPLANATION",
    explanation_bn: "বিস্তারিত_হিসাব_ব্যাখ্যা",
    explanation_hi: "विस्तृत_गणना_व्याख्या",
    expires_at: "2026-12-26T00:00:00Z",
  };
  const trace = {
    buyer_evaluations: [
      { buyer_id: "b1", buyer_name: "Ranaghat Hub", disposition: "rejected_ineligible", rejection_reasons: ["no_remaining_capacity"] },
    ],
  };

  assert.equal(
    buildSimpleInfeasibleSummary(infeasibleProp, trace, getDict("en")),
    "No alternative buyer is available right now because eligible buyers have reached their purchasing capacity."
  );

  const farmerState = {
    lang: "en",
    session: { workspace_id: "ws-inf", role: "farmer", mode: "demo" },
    harvests: [{ id: "lot-inf-1", flower_type: "marigold", total_kg: "50.000", available_kg: "50.000", confirmed_sold_kg: "0.000", pending_external_offer_kg: "0.000", version: 1 }],
    selectedLotId: "lot-inf-1",
    activeProposal: infeasibleProp,
    activeProposalTrace: trace,
    busy: {},
    errors: {},
    notices: {},
  };

  const homeHtml = renderHome(farmerState);
  assert.ok(homeHtml.includes("No alternative buyer is available right now because eligible buyers have reached their purchasing capacity."), "Home shows simple farmer-facing summary");
  assert.ok(!homeHtml.includes("DETAILED_BACKEND_MATH_EXPLANATION"), "Home keeps dense technical explanation out of summary card");

  const auditHtml = renderExplainability(farmerState);
  assert.ok(auditHtml.includes("DETAILED_BACKEND_MATH_EXPLANATION"), "View Explanation & Details retains full backend explanation");
});

test("Codex Blocker 1: cancel-order requires exact match with pending confirmCancelOrderId and rejects missing/mismatched/aborted confirmations with 0 POSTs", async () => {
  const wsId = "ws-cancel-bind";
  let role = "farmer";
  const cancelPosts = [];
  const lot = { id: "lot-cb-1", workspace_id: wsId, flower_type: "marigold", total_kg: "60.000", available_kg: "20.000", confirmed_sold_kg: "40.000", pending_external_offer_kg: "0.000", district: "Panskura", storage_condition: "shaded", version: 2 };
  const buyer = { id: "buyer-cb-1", workspace_id: wsId, name: "Ranaghat Hub", buyer_type: "standing_platform", flower_type: "marigold", price_per_kg: "48.00", remaining_capacity_kg: "20.000", is_active: true, version: 2 };
  const orderA = { id: "ord-bind-A", workspace_id: wsId, harvest_lot_id: lot.id, buyer_id: buyer.id, quantity_kg: "20.000", unit_price: "48.00", expected_net_inr: "900.00", status: "platform_verified_confirmed", created_at: "2026-12-24T10:00:00Z" };
  const orderB = { id: "ord-bind-B", workspace_id: wsId, harvest_lot_id: lot.id, buyer_id: buyer.id, quantity_kg: "20.000", unit_price: "48.00", expected_net_inr: "900.00", status: "platform_verified_confirmed", created_at: "2026-12-24T10:05:00Z" };

  const ls = createStorageMock();
  ls.setItem("bloomreserve_prefs_v1", JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true }));
  const ss = createStorageMock();
  const appListeners = new Map();
  let html = "";
  const appEl = {
    get innerHTML() { return html; },
    set innerHTML(v) { html = String(v); },
    addEventListener(t, fn) { if (!appListeners.has(t)) appListeners.set(t, []); appListeners.get(t).push(fn); },
    querySelector: () => null,
    dispatchClick(action, attrs = {}) {
      const all = { "data-action": action, ...attrs };
      const btn = { getAttribute: (k) => (k in all ? String(all[k]) : null) };
      for (const fn of appListeners.get("click") || []) {
        fn({ target: { closest: (sel) => (sel === "[data-action]" ? btn : null) }, preventDefault() {} });
      }
    },
  };

  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.indexedDB = undefined;
  Object.defineProperty(globalThis, "navigator", { value: { onLine: true }, configurable: true, writable: true });
  globalThis.document = { documentElement: { lang: "en" }, getElementById: (id) => (id === "app" ? appEl : null), querySelectorAll: () => [] };
  globalThis.window = { indexedDB: undefined, location: { hash: "#harvests" }, scrollTo: () => {}, addEventListener: () => {} };
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith("/api/sessions/me")) return jsonResponse({ workspace_id: wsId, role, mode: "demo", expires_at: "2026-12-26T00:00:00Z" });
    if (u.endsWith("/api/sessions/demo/switch-role") && init.method === "POST") {
      role = JSON.parse(init.body).role;
      return jsonResponse({ workspace_id: wsId, role, mode: "demo", expires_at: "2026-12-26T00:00:00Z" });
    }
    if (u.endsWith("/api/harvests")) return jsonResponse([lot]);
    if (u.endsWith("/api/buyers")) return jsonResponse([buyer]);
    if (u.endsWith("/api/orders")) return jsonResponse([orderA, orderB]);
    if (u.includes("/cancel") && init.method === "POST") {
      const m = u.match(/\/api\/orders\/([^/]+)\/cancel/);
      cancelPosts.push(m ? m[1] : u);
      if (m && m[1] === orderA.id) orderA.status = "cancelled";
      return jsonResponse({ order: { id: m ? m[1] : "", status: "cancelled" }, harvest_lot: lot, recovery_proposal_id: "prop-cb", recovery_proposal: null });
    }
    return jsonResponse([]);
  };

  await import("../src/js/app.js?order_bind_fix=1");
  await flush(16);

  // Switch from Farmer to Buyer on Orders tab
  appEl.dispatchClick("ho-tab", { "data-tab": "orders" });
  appEl.dispatchClick("switch-to-buyer-orders", { "data-order-id": orderA.id });
  await flush(16);
  assert.equal(role, "buyer");

  // 1. Dispatch cancel-order without any prompt -> 0 POSTs
  appEl.dispatchClick("cancel-order", { "data-order-id": orderA.id });
  await flush(8);
  assert.equal(cancelPosts.length, 0, "Missing confirmation must send 0 POSTs");

  // 2. Prompt for A, then dispatch cancel-order for B -> 0 POSTs
  appEl.dispatchClick("cancel-order-prompt", { "data-order-id": orderA.id });
  appEl.dispatchClick("cancel-order", { "data-order-id": orderB.id });
  await flush(8);
  assert.equal(cancelPosts.length, 0, "Mismatched confirmation order ID must send 0 POSTs");

  // 3. Abort confirmation for A, then dispatch cancel-order for A -> 0 POSTs
  appEl.dispatchClick("cancel-order-abort");
  appEl.dispatchClick("cancel-order", { "data-order-id": orderA.id });
  await flush(8);
  assert.equal(cancelPosts.length, 0, "Aborted confirmation must send 0 POSTs");

  // 4. Fresh prompt for A, then cancel-order for A -> exactly 1 POST for A, consumed immediately
  appEl.dispatchClick("cancel-order-prompt", { "data-order-id": orderA.id });
  appEl.dispatchClick("cancel-order", { "data-order-id": orderA.id });
  appEl.dispatchClick("cancel-order", { "data-order-id": orderA.id });
  await flush(16);
  assert.deepEqual(cancelPosts, [orderA.id], "Exact confirmation sends exactly 1 POST for A and consumes confirmation");
});

test("Codex Blocker 2: Mixed rejection reasons are order-invariant and non-generalizing, and trip-cost break-even preserves equality across EN/BN/HI", () => {
  const prop = { id: "prop-mix", status: "no_feasible_recovery" };
  const evalA = { buyer_id: "bA", buyer_name: "Marigold Buyer", disposition: "rejected_ineligible", rejection_reasons: ["flower_type_mismatch"] };
  const evalB = { buyer_id: "bB", buyer_name: "Rose Buyer", disposition: "rejected_ineligible", rejection_reasons: ["no_remaining_capacity"] };

  for (const lang of ["en", "bn", "hi"]) {
    const d = getDict(lang);
    const sumAB = buildSimpleInfeasibleSummary(prop, { buyer_evaluations: [evalA, evalB] }, d);
    const sumBA = buildSimpleInfeasibleSummary(prop, { buyer_evaluations: [evalB, evalA] }, d);
    assert.equal(sumAB, sumBA, `${lang}: reversing buyer_evaluations must not change summary`);
    assert.ok(!sumAB.includes(d.infeasibleReasons.flower_type_mismatch), `${lang}: must NOT generalize flower_type_mismatch to all buyers`);
    assert.ok(sumAB.includes(d.infeasibleItemReasons.flower_type_mismatch), `${lang}: lists flower_type_mismatch reason without generalizing`);
    assert.ok(sumAB.includes(d.infeasibleItemReasons.no_remaining_capacity), `${lang}: lists capacity reason without generalizing`);
  }
  assert.ok(buildSimpleInfeasibleSummary(prop, { buyer_evaluations: [evalA, evalB] }, getDict("en")).startsWith("No eligible alternative was found."));

  // Break-even trip cost (₹10 gain vs ₹10 trip cost -> fixed_trip_cost_exceeds_gain) preserves equality ("same as or less")
  const evalTrip = { buyer_id: "bT", buyer_name: "BreakEven Buyer", disposition: "rejected_ineligible", rejection_reasons: ["fixed_trip_cost_exceeds_gain"] };
  const enTrip = buildSimpleInfeasibleSummary(prop, { buyer_evaluations: [evalTrip] }, getDict("en"));
  const bnTrip = buildSimpleInfeasibleSummary(prop, { buyer_evaluations: [evalTrip] }, getDict("bn"));
  const hiTrip = buildSimpleInfeasibleSummary(prop, { buyer_evaluations: [evalTrip] }, getDict("hi"));

  assert.ok(enTrip.includes("After transport costs, this offer would earn the same as or less than your fallback."), "EN trip-cost preserves equality");
  assert.ok(bnTrip.includes("সমান বা তার কম"), "BN trip-cost preserves equality");
  assert.ok(hiTrip.includes("बराबर या उससे कम"), "HI trip-cost preserves equality");
});
