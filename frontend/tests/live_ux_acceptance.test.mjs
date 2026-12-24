/**
 * Live Product Acceptance Tests (Phases A–F).
 * Covers initialization & persistent help, responsive desktop shell, weather diagnostics,
 * authentic harvest placeholders, clarified order workflow, and multilingual policy pages.
 */

import assert from "node:assert/strict";
import test from "node:test";

import { getDict, tWeatherStatus } from "../src/js/i18n.js";
import { renderBuyer } from "../src/js/views/buyer.js";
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
