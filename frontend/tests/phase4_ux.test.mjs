import assert from "node:assert/strict";
import test from "node:test";

import { computeGrossOrderValueInr, sumKgDecimals } from "../src/js/format.js";
import { getDict } from "../src/js/i18n.js";
import {
  persistLotThumbnail,
  readWorkspaceThumbnails,
  removeLotThumbnail,
  removeWorkspaceThumbnails,
} from "../src/js/store.js";
import { renderBuyer } from "../src/js/views/buyer.js";
import { renderHarvestsOrders } from "../src/js/views/harvests.js";
import { buildNaturalSellingSummary, renderHome } from "../src/js/views/home.js";
import { renderInspection } from "../src/js/views/inspection.js";
import { renderSettings } from "../src/js/views/settings.js";
import { renderWelcome } from "../src/js/views/welcome.js";

function createStorageMock() {
  const map = new Map();
  return {
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(k, String(v));
    },
    removeItem(k) {
      map.delete(k);
    },
    clear() {
      map.clear();
    },
  };
}

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

async function flush(n = 12) {
  for (let i = 0; i < n; i++) {
    await new Promise((r) => setTimeout(r, 0));
  }
}

test("UX-01: Welcome and Settings omit persistent Isolated Demo and Online labels when online; show offline status only when offline", () => {
  const state = {
    lang: "en",
    speechLang: "bn",
    audioEnabled: true,
    session: { workspace_id: "ws-ux1", role: "farmer", mode: "demo_isolated" },
    offlineDrafts: [],
    notices: {},
    busy: {},
    errors: {},
  };

  const welcomeOnline = renderWelcome(state, { isOnline: () => true });
  assert.ok(!welcomeOnline.includes("Isolated Demo"), "Welcome omits persistent Isolated Demo");
  assert.ok(!/\bOnline\b/.test(welcomeOnline), "Welcome omits persistent Online label");

  const welcomeOffline = renderWelcome(state, { isOnline: () => false });
  assert.ok(welcomeOffline.includes(getDict("en").reconnecting), "Welcome shows offline/reconnecting when offline");

  const settingsOnline = renderSettings(state, { isOnline: () => true });
  assert.ok(!/\bOnline\b/.test(settingsOnline), "Settings omits persistent Online label");
  assert.ok(!settingsOnline.includes("demo_isolated"), "Settings never exposes raw demo_isolated enum");
  assert.ok(settingsOnline.includes(getDict("en").demoWorkspaceLabel), "Settings renders friendly Demo workspace label");

  const settingsOffline = renderSettings(state, { isOnline: () => false });
  assert.ok(settingsOffline.includes(getDict("en").offline), "Settings shows offline status when offline");
});

test("UX-02: Welcome displays Every Flower Deserves a Buyer, Start Free Demo, and full-width 3-column footer in EN/BN/HI", () => {
  const enHtml = renderWelcome({ lang: "en", session: null, busy: {}, errors: {} }, { isOnline: () => true });
  assert.ok(enHtml.includes("Every Flower Deserves a Buyer."), "EN headline matches UX-02");
  assert.ok(enHtml.includes("Start Free Demo"), "EN CTA matches UX-02");

  // Full-width footer sits outside max-w-[1440px] wrapper
  const footerIdx = enHtml.indexOf("<footer");
  assert.ok(footerIdx > -1, "Welcome includes semantic footer");
  const footerSlice = enHtml.slice(footerIdx);
  assert.ok(footerSlice.includes(getDict("en").infoHowItWorks.shortLabel), "Footer has How It Works link");
  assert.ok(footerSlice.includes(getDict("en").infoHowToUse.shortLabel), "Footer has How to Use link");
  assert.ok(footerSlice.includes(getDict("en").footerPoliciesTitle), "Footer has policies column");
  assert.ok(footerSlice.includes(getDict("en").infoPrivacy.shortLabel), "Footer links Privacy Policy");

  for (const lang of ["bn", "hi"]) {
    const html = renderWelcome({ lang, session: null, busy: {}, errors: {} }, { isOnline: () => true });
    const d = getDict(lang);
    assert.ok(html.includes(d.welcomeTitle), `${lang}: localized headline rendered`);
    assert.ok(html.includes(d.getStarted), `${lang}: localized CTA rendered`);
    assert.ok(html.includes(d.footerPoliciesTitle), `${lang}: localized Policies heading rendered`);
  }
});

test("UX-03: Inspection view separates primary farmer result from expandable Open-Meteo technical details", () => {
  const lot = {
    id: "lot-wx-429",
    flower_type: "marigold",
    district: "Panskura",
    storage_condition: "shaded",
    total_kg: "100.000",
    available_kg: "80.000",
    confirmed_sold_kg: "20.000",
    version: 2,
  };
  const html = renderInspection({
    lang: "en",
    session: { workspace_id: "ws-wx", role: "farmer" },
    harvests: [lot],
    inspectLotId: lot.id,
    selectedLotId: lot.id,
    inspectImage: null,
    inspectResult: {
      vision_gate1_is_flower: true,
      vision_gate2_clarity: "sufficient",
      detected_flower_type: "marigold",
      observed_condition: "fresh",
      freshness_risk: "uncertain",
      weather_status: "unavailable_provider_error",
      weather_temp_c: null,
      weather_humidity_pct: null,
      weather_rain_mm: null,
      risk_assumptions: {
        weather_source: { status: "unavailable_provider_error", detail: "Open-Meteo returned HTTP 429." },
      },
      visual_notes_en: "Bright marigold petals.",
      risk_summary_en: "Weather unavailable; risk uncertain.",
    },
    busy: {},
    errors: {},
  });

  const detailsStart = html.indexOf("<details");
  assert.ok(detailsStart > 0, "Inspection includes expandable technical details");
  const primarySection = html.slice(0, detailsStart);
  const detailsSection = html.slice(detailsStart);

  assert.ok(primarySection.includes("Visible condition"), "Primary card shows Visible condition");
  assert.ok(primarySection.includes("Spoilage risk"), "Primary card shows Spoilage risk");
  assert.ok(primarySection.includes("Practical advice"), "Primary card shows Practical advice");
  assert.ok(!primarySection.includes("Open-Meteo"), "Primary card hides Open-Meteo provider name");
  assert.ok(!primarySection.includes("HTTP 429"), "Primary card hides raw HTTP 429 error");
  assert.ok(detailsSection.includes("Open-Meteo returned HTTP 429."), "Technical details preserves exact diagnostic evidence");
});

test("UX-04: Farmer-only session thumbnails persist per workspace, clear cleanly, and never leak to Buyer view", () => {
  const ss = createStorageMock();
  globalThis.sessionStorage = ss;
  const fakeThumb = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/";

  assert.equal(persistLotThumbnail("ws-a", "lot-1", fakeThumb).ok, true);
  assert.equal(persistLotThumbnail("ws-b", "lot-1", "data:image/jpeg;base64,BBBB").ok, true);
  assert.deepEqual(Object.keys(readWorkspaceThumbnails("ws-a")), ["lot-1"]);
  assert.equal(readWorkspaceThumbnails("ws-a")["lot-1"], fakeThumb);
  assert.equal(readWorkspaceThumbnails("ws-b")["lot-1"], "data:image/jpeg;base64,BBBB");
  // Reject non-JPEG data URLs and oversized payloads
  assert.equal(persistLotThumbnail("ws-a", "lot-bad", "https://example.com/stock.jpg").ok, false);
  assert.equal(persistLotThumbnail("ws-a", "lot-big", `data:image/jpeg;base64,${"A".repeat(70000)}`).ok, false);

  const lot = {
    id: "lot-1",
    workspace_id: "ws-a",
    flower_type: "marigold",
    district: "Panskura",
    storage_condition: "shaded",
    total_kg: "100.000",
    available_kg: "80.000",
    confirmed_sold_kg: "20.000",
    pending_external_offer_kg: "0.000",
    min_acceptable_price_per_kg: "40.00",
    fallback_net_per_kg: "20.00",
    version: 1,
  };
  const farmerHome = renderHome({
    lang: "en",
    session: { workspace_id: "ws-a", role: "farmer" },
    harvests: [lot],
    orders: [],
    selectedLotId: lot.id,
    lotThumbnails: readWorkspaceThumbnails("ws-a"),
    busy: {},
    errors: {},
  });
  assert.ok(farmerHome.includes(fakeThumb), "Farmer Home displays saved session thumbnail");

  const farmerHarvests = renderHarvestsOrders({
    lang: "en",
    session: { workspace_id: "ws-a", role: "farmer" },
    harvestsTab: "harvests",
    harvests: [lot],
    orders: [],
    lotThumbnails: readWorkspaceThumbnails("ws-a"),
    busy: {},
    errors: {},
    notices: {},
  });
  assert.ok(farmerHarvests.includes(fakeThumb), "Farmer Harvests displays saved session thumbnail");

  const buyerPortal = renderBuyer({
    lang: "en",
    session: { workspace_id: "ws-a", role: "buyer" },
    harvests: [lot],
    buyers: [],
    orders: [],
    orderForm: { lotId: lot.id, buyerId: "", quantityKg: "" },
    lotThumbnails: readWorkspaceThumbnails("ws-a"),
    busy: {},
    errors: {},
    notices: {},
  });
  assert.ok(!buyerPortal.includes("data:image/"), "Buyer Portal never exposes farmer thumbnail");
  assert.ok(buyerPortal.includes(getDict("en").buyerNoPhotoNote), "Buyer Portal shows photo privacy note");
  assert.ok(!buyerPortal.includes("marigold.webp"), "Buyer Portal never uses stock imagery");

  const buyerHarvests = renderHarvestsOrders({
    lang: "en",
    session: { workspace_id: "ws-a", role: "buyer" },
    harvestsTab: "harvests",
    harvests: [lot],
    orders: [],
    lotThumbnails: readWorkspaceThumbnails("ws-a"),
    busy: {},
    errors: {},
    notices: {},
  });
  assert.ok(!buyerHarvests.includes("data:image/"), "Buyer Harvests tab never exposes farmer thumbnail");

  removeLotThumbnail("ws-a", "lot-1");
  assert.deepEqual(readWorkspaceThumbnails("ws-a"), {});
  removeWorkspaceThumbnails("ws-b");
  assert.deepEqual(readWorkspaceThumbnails("ws-b"), {});
});

test("UX-06: Farmer dashboard computes 100 kg total, 20 kg buyer-reserved, 80 kg unsold, and ₹950.00 gross order value exactly", () => {
  const orders = [
    {
      id: "ord-1",
      harvest_lot_id: "lot-100",
      quantity_kg: "20.000",
      unit_price: "47.50",
      status: "platform_verified_confirmed",
    },
  ];
  assert.equal(sumKgDecimals("100.000"), "100.000");
  assert.equal(computeGrossOrderValueInr(orders, "lot-100"), "950.00");

  const lot = {
    id: "lot-100",
    workspace_id: "ws-m",
    flower_type: "marigold",
    district: "Panskura",
    storage_condition: "shaded",
    total_kg: "100.000",
    confirmed_sold_kg: "20.000",
    available_kg: "80.000",
    pending_external_offer_kg: "0.000",
    version: 2,
  };
  const html = renderHome({
    lang: "en",
    session: { workspace_id: "ws-m", role: "farmer" },
    harvests: [lot],
    orders,
    selectedLotId: lot.id,
    lotThumbnails: {},
    busy: {},
    errors: {},
  });

  assert.ok(html.includes("100 kg"), "Shows 100 kg total harvest");
  assert.ok(html.includes("20 kg"), "Shows 20 kg buyer-reserved");
  assert.ok(html.includes("80 kg"), "Shows 80 kg unsold");
  assert.ok(html.includes("₹950.00"), "Shows ₹950.00 gross confirmed order value");
  assert.ok(html.includes("Payment not received yet"), "Explicitly clarifies payment has not been received");

  // UX-08: Exactly one propose-recovery button when no proposal exists
  const emptyCount = (html.match(/data-action="propose-recovery"/g) || []).length;
  assert.equal(emptyCount, 1, "Farmer Home renders exactly 1 recovery CTA when no plan exists");

  // UX-08: Exactly one propose-recovery button when a proposal exists
  const htmlWithProp = renderHome({
    lang: "en",
    session: { workspace_id: "ws-m", role: "farmer" },
    harvests: [lot],
    orders,
    selectedLotId: lot.id,
    activeProposal: {
      id: "prop-ux8",
      workspace_id: "ws-m",
      harvest_lot_id: lot.id,
      status: "awaiting_farmer_approval",
      confirmed_revenue_inr: "0.00",
      projected_standing_net_inr: "400.00",
      unconfirmed_external_offer_net_inr: "0.00",
      fallback_remaining_kg: "60.000",
      fallback_net_inr: "600.00",
      total_net_inr: "1000.00",
      allocations_json: [],
      expires_at: "2026-12-26T00:00:00Z",
    },
    lotThumbnails: {},
    busy: {},
    errors: {},
  });
  const propCount = (htmlWithProp.match(/data-action="propose-recovery"/g) || []).length;
  assert.equal(propCount, 1, "Farmer Home renders exactly 1 recovery CTA when a plan exists");
});

test("UX-07: Primary EN/BN/HI dictionaries avoid farmer-facing technical jargon", () => {
  const forbidden = /\b(fallback baseline|infeasible allocation|recovery proposal|demo_isolated)\b/i;
  for (const lang of ["en", "bn", "hi"]) {
    const d = getDict(lang);
    for (const key of [
      "homeSub",
      "fallbackPerKg",
      "fallbackNet",
      "fallbackNetPriceLabel",
      "recoveryTitle",
      "auditTitle",
      "auditSub",
      "allocationsTitle",
      "mathTitle",
      "noProposalYet",
      "orderWorkflowGuide",
    ]) {
      assert.ok(!forbidden.test(String(d[key])), `${lang}.${key} must not contain technical jargon: ${d[key]}`);
    }
    assert.ok(!forbidden.test(String(d.proposalStatus.no_feasible_recovery)), `${lang}.no_feasible_recovery avoids jargon`);
  }

  // Empty buyer_evaluations must NOT fall through to raw backend jargon on Farmer Home.
  const rawJargon = "No feasible recovery plan beats the Rs 2000.00 fallback baseline. Why infeasible: no eligible matching buyers available.";
  const homeHtml = renderHome({
    lang: "en",
    session: { workspace_id: "ws-j", role: "farmer" },
    harvests: [{ id: "lot-j", workspace_id: "ws-j", flower_type: "marigold", total_kg: "100.000", available_kg: "100.000", confirmed_sold_kg: "0.000", pending_external_offer_kg: "0.000", version: 2 }],
    orders: [],
    selectedLotId: "lot-j",
    activeProposal: {
      id: "prop-j",
      workspace_id: "ws-j",
      harvest_lot_id: "lot-j",
      status: "no_feasible_recovery",
      confirmed_revenue_inr: "0.00",
      projected_standing_net_inr: "0.00",
      unconfirmed_external_offer_net_inr: "0.00",
      fallback_remaining_kg: "100.000",
      fallback_net_inr: "2000.00",
      total_net_inr: "2000.00",
      allocations_json: [],
      explanation_en: rawJargon,
      trace: { buyer_evaluations: [] },
      expires_at: "2026-12-26T00:00:00Z",
    },
    lotThumbnails: {},
    busy: {},
    errors: {},
  });
  assert.ok(!homeHtml.includes("fallback baseline"), "Home hides raw backend fallback baseline jargon");
  assert.ok(!homeHtml.includes("Why infeasible"), "Home hides raw backend Why infeasible jargon");
  assert.ok(homeHtml.includes("No profitable backup buyer is available right now above your backup price."), "Home renders clean localized summary when buyer_evaluations is empty");
});

test("UX-05 & UX-08: Buyer farmer-only action opens confirmation dialog without silent switch, and Buyer cancel auto-hydrates recovery proposal on Farmer return", async () => {
  const wsId = "ws-ux58";
  let role = "buyer";
  let switchCalls = 0;
  let recoveryGets = 0;
  const lot = {
    id: "lot-ux58",
    workspace_id: wsId,
    flower_type: "marigold",
    district: "Panskura",
    storage_condition: "shaded",
    total_kg: "100.000",
    available_kg: "80.000",
    confirmed_sold_kg: "20.000",
    pending_external_offer_kg: "0.000",
    version: 2,
  };
  const order = {
    id: "ord-ux58",
    workspace_id: wsId,
    harvest_lot_id: lot.id,
    buyer_id: "b-ux58",
    quantity_kg: "20.000",
    unit_price: "47.50",
    status: "platform_verified_confirmed",
    created_at: "2026-12-24T10:00:00Z",
  };
  const prop = {
    id: "prop-auto-hydrate",
    workspace_id: wsId,
    harvest_lot_id: lot.id,
    status: "awaiting_farmer_approval",
    confirmed_revenue_inr: "0.00",
    projected_standing_net_inr: "420.00",
    unconfirmed_external_offer_net_inr: "0.00",
    fallback_remaining_kg: "80.000",
    fallback_net_inr: "800.00",
    total_net_inr: "1220.00",
    allocations_json: [],
    expires_at: "2026-12-26T00:00:00Z",
  };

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
  globalThis.document = {
    documentElement: { lang: "en" },
    getElementById: (id) => (id === "app" ? appEl : null),
    querySelectorAll: () => [],
  };
  globalThis.window = { indexedDB: undefined, location: { hash: "#harvests" }, scrollTo: () => {}, addEventListener: () => {} };
  globalThis.fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith("/api/sessions/me")) {
      return jsonResponse({ workspace_id: wsId, role, mode: "demo_isolated", expires_at: "2026-12-26T00:00:00Z" });
    }
    if (u.endsWith("/api/sessions/demo/switch-role") && init.method === "POST") {
      switchCalls += 1;
      role = JSON.parse(init.body).role;
      return jsonResponse({ workspace_id: wsId, role, mode: "demo_isolated", expires_at: "2026-12-26T00:00:00Z" });
    }
    if (u.endsWith("/api/harvests")) return jsonResponse([lot]);
    if (u.endsWith("/api/buyers")) return jsonResponse([]);
    if (u.endsWith("/api/orders")) return jsonResponse([order]);
    if (u.includes(`/api/orders/${order.id}/cancel`) && init.method === "POST") {
      order.status = "cancelled";
      lot.confirmed_sold_kg = "0.000";
      lot.available_kg = "100.000";
      return jsonResponse({
        order: { id: order.id, status: "cancelled" },
        harvest_lot: lot,
        recovery_proposal_id: prop.id,
        recovery_proposal: null,
      });
    }
    if (u.endsWith(`/api/recovery/${prop.id}`)) {
      recoveryGets += 1;
      return jsonResponse(prop);
    }
    return jsonResponse([]);
  };

  await import(`../src/js/app.js?phase4_ux58=${Date.now()}`);
  await flush(16);

  // UX-05: Clicking a farmer-only action in Buyer mode opens modal, sends 0 switch POSTs
  appEl.dispatchClick("farmer-only-prompt", { "data-target-action": "open-inspect", "data-lot-id": lot.id });
  await flush(6);
  assert.equal(role, "buyer", "Role must not switch silently");
  assert.equal(switchCalls, 0, "Zero switch POSTs before confirmation");
  assert.ok(html.includes('role="dialog"'), "Role switch confirmation dialog is rendered");
  assert.ok(html.includes("Switch to Farmer View"), "Dialog shows Switch to Farmer View button");

  // Cancel closes modal with 0 switch POSTs
  appEl.dispatchClick("role-switch-cancel");
  await flush(6);
  assert.equal(role, "buyer");
  assert.equal(switchCalls, 0);
  assert.ok(!html.includes('role="dialog"'), "Cancel dismisses confirmation dialog");

  // Cancel the confirmed order as Buyer -> server returns recovery_proposal_id with null body
  appEl.dispatchClick("ho-tab", { "data-tab": "orders" });
  appEl.dispatchClick("cancel-order-prompt", { "data-order-id": order.id });
  appEl.dispatchClick("cancel-order", { "data-order-id": order.id });
  await flush(16);
  assert.equal(order.status, "cancelled");

  // Open farmer-only prompt and confirm Switch to Farmer View -> auto-hydrates prop.id via GET on Home!
  appEl.dispatchClick("farmer-only-prompt", { "data-target-action": "open-inspect", "data-lot-id": lot.id });
  appEl.dispatchClick("role-switch-confirm");
  await flush(24);
  assert.equal(role, "farmer");
  assert.equal(switchCalls, 1);
  assert.ok(recoveryGets >= 1, "Farmer return automatically fetches recovery proposal created by Buyer cancel");
  assert.ok(html.includes("₹420.00"), "Auto-hydrated proposal projected earnings appear without manual click");
});

test("Natural-language selling summary handles zero, partial (55 kg / ₹2,650 / 45 kg), and full reservations across EN/BN/HI with spoken audio", async () => {
  const wsId = "ws-summary";
  const zeroLot = { id: "lot-0", workspace_id: wsId, flower_type: "marigold", total_kg: "100.000", confirmed_sold_kg: "0.000", available_kg: "100.000", pending_external_offer_kg: "0.000", version: 1 };
  const partialLot = { id: "lot-55", workspace_id: wsId, flower_type: "marigold", total_kg: "100.000", confirmed_sold_kg: "55.000", available_kg: "45.000", pending_external_offer_kg: "0.000", version: 2 };
  const partialOrders = [
    { id: "o-1", harvest_lot_id: "lot-55", quantity_kg: "25.000", unit_price: "46.00", status: "platform_verified_confirmed" },
    { id: "o-2", harvest_lot_id: "lot-55", quantity_kg: "30.000", unit_price: "50.00", status: "platform_verified_confirmed" },
  ];
  const fullLot = { id: "lot-100f", workspace_id: wsId, flower_type: "rose", total_kg: "100.000", confirmed_sold_kg: "100.000", available_kg: "0.000", pending_external_offer_kg: "0.000", version: 3 };
  const fullOrders = [
    { id: "o-f1", harvest_lot_id: "lot-100f", quantity_kg: "100.000", unit_price: "40.00", status: "platform_verified_confirmed" },
  ];

  // Zero, partial, and full summaries across EN/BN/HI
  for (const lang of ["en", "bn", "hi"]) {
    const d = getDict(lang);
    const z = buildNaturalSellingSummary(zeroLot, [], d);
    const p = buildNaturalSellingSummary(partialLot, partialOrders, d);
    const f = buildNaturalSellingSummary(fullLot, fullOrders, d);

    assert.equal(z.kind, "zero");
    assert.ok(z.text.includes("100 kg"), `${lang} zero includes total`);
    assert.ok(/No payment has been received|কোনো টাকা এখনো পাওয়া যায়নি|कोई भुगतान प्राप्त नहीं हुआ/.test(z.text), `${lang} zero clarifies unpaid`);

    assert.equal(p.kind, "partial");
    assert.ok(p.text.includes("100 kg"), `${lang} partial includes total`);
    assert.ok(p.text.includes("55 kg"), `${lang} partial includes reserved`);
    assert.ok(p.text.includes("₹2,650.00"), `${lang} partial includes exact gross value ₹2,650.00`);
    assert.ok(p.text.includes("45 kg"), `${lang} partial includes remaining unsold`);
    assert.ok(/payment has not been received yet|টাকা এখনো পাওয়া যায়নি|भुगतान अभी प्राप्त नहीं हुआ/.test(p.text), `${lang} partial distinguishes reserved from paid`);

    assert.equal(f.kind, "full");
    assert.ok(f.text.includes("100 kg"), `${lang} full includes total/reserved`);
    assert.ok(f.text.includes("₹4,000.00"), `${lang} full includes exact gross value`);
    assert.ok(/payment has not been received yet|টাকা এখনো পাওয়া যায়নি|भुगतान अभी प्राप्त नहीं हुआ/.test(f.text), `${lang} full distinguishes reserved from paid`);
  }

  // Exact Farmer Home render includes localized summary and spoken button
  const rendered = renderHome({
    lang: "en",
    session: { workspace_id: wsId, role: "farmer" },
    harvests: [partialLot],
    orders: partialOrders,
    selectedLotId: partialLot.id,
    lotThumbnails: {},
    busy: {},
    errors: {},
    notices: {},
  });
  assert.ok(rendered.includes("100 kg total, buyers found for 55 kg, potential gross earnings ₹2,650.00, and no confirmed buyers for the remaining 45 kg."));
  assert.ok(rendered.includes('data-action="speak-selling-summary"'));

  // Handler test for Web Speech synthesis + language switch cancel + fallback
  const spoken = [];
  let cancelCount = 0;
  const ls = createStorageMock();
  ls.setItem("bloomreserve_prefs_v1", JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true }));
  const ss = createStorageMock();
  const listeners = new Map();
  let html = "";
  const appEl = {
    get innerHTML() { return html; },
    set innerHTML(v) { html = String(v); },
    addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
    querySelector: () => null,
    dispatchClick(action, attrs = {}) {
      const all = { "data-action": action, ...attrs };
      const btn = { getAttribute: (k) => (k in all ? String(all[k]) : null) };
      for (const fn of listeners.get("click") || []) {
        fn({ target: { closest: (sel) => (sel === "[data-action]" ? btn : null) }, preventDefault() {} });
      }
    },
  };
  class MockUtterance {
    constructor(text) {
      this.text = text;
      this.lang = "";
      this.rate = 1;
      this.onend = null;
      this.onerror = null;
    }
  }
  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.indexedDB = undefined;
  Object.defineProperty(globalThis, "navigator", { value: { onLine: true }, configurable: true, writable: true });
  globalThis.document = { documentElement: { lang: "en" }, getElementById: (id) => (id === "app" ? appEl : null), querySelectorAll: () => [] };
  globalThis.window = {
    indexedDB: undefined,
    location: { hash: "#home" },
    scrollTo: () => {},
    addEventListener: () => {},
    SpeechSynthesisUtterance: MockUtterance,
    speechSynthesis: {
      speak(u) { spoken.push({ text: u.text, lang: u.lang }); },
      cancel() { cancelCount += 1; },
    },
  };
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.endsWith("/api/sessions/me")) return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo_isolated", expires_at: "2026-12-26T00:00:00Z" });
    if (u.endsWith("/api/harvests")) return jsonResponse([partialLot]);
    if (u.endsWith("/api/buyers")) return jsonResponse([]);
    if (u.endsWith("/api/orders")) return jsonResponse(partialOrders);
    return jsonResponse([]);
  };

  await import(`../src/js/app.js?summary_tts=${Date.now()}`);
  await flush(16);
  appEl.dispatchClick("speak-selling-summary", { "data-lot-id": partialLot.id });
  await flush(6);
  assert.equal(spoken.length, 1);
  assert.equal(spoken[0].lang, "en-IN");
  assert.ok(spoken[0].text.includes("₹2,650.00"));
  assert.ok(html.includes("Stop Audio"), "Active summary speech shows Stop Audio");

  // Toggle language EN -> BN cancels active EN utterance; speaking again uses bn-IN
  appEl.dispatchClick("toggle-lang");
  await flush(6);
  assert.ok(cancelCount >= 1, "Language change stops active summary speech");
  appEl.dispatchClick("speak-selling-summary", { "data-lot-id": partialLot.id });
  await flush(6);
  assert.equal(spoken.length, 2);
  assert.equal(spoken[1].lang, "bn-IN");
  assert.ok(spoken[1].text.includes("₹2,650.00"));

  // Unavailable speechSynthesis falls back gracefully without crashing
  globalThis.window.speechSynthesis = undefined;
  appEl.dispatchClick("speak-selling-summary", { "data-lot-id": partialLot.id }); // stops current
  appEl.dispatchClick("speak-selling-summary", { "data-lot-id": partialLot.id }); // attempts unavailable
  await flush(6);
  assert.ok(html.includes(getDict("bn").sellingSummaryAudioUnavailable), "Shows graceful notice when browser speech is unavailable");
});
