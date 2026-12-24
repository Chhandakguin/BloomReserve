/**
 * Phase B — Targeted Regression Tests for Farmer-Friendly Language & Accessibility (P3-14, P3-16).
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { buildExternalContactPayload } from "../src/js/external_contacts.js";
import { getDict, SHARED_I18N_ALLOWLIST, tAmbiguityFlag, tErrorKey, tFieldName, tWeatherStatus } from "../src/js/i18n.js";
import { renderInspection } from "../src/js/views/inspection.js";
import { renderSettings } from "../src/js/views/settings.js";
import { renderVoice } from "../src/js/views/voice.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

test("P3-14: Farmer views never expose raw API fields, ambiguity flags, Gate 1 booleans, provider IDs, or API paths", () => {
  const farmerSession = { workspace_id: "ws-ux-1", role: "farmer", mode: "demo", expires_at: "2026-12-26T00:00:00Z" };

  // 1. Voice view in BN maps total_kg and unknown_unit to natural Bengali, hides stt_provider & Idempotency ID
  const voiceHtmlBn = renderVoice({
    lang: "bn",
    speechLang: "bn",
    session: farmerSession,
    harvestForm: {
      client_request_id: "uuid-secret-1234",
      flower_type: "marigold",
      total_kg: "",
      storage_condition: "shaded",
      district: "Panskura",
      min_acceptable_price_per_kg: "",
      fallback_net_per_kg: "0.00",
    },
    voiceResult: {
      stt_provider: "gnani_prisma_v3",
      detected_language: "bn-IN",
      transcript: "গাঁদা ফুল পান্সকুড়া",
      missing_required_fields: ["total_kg", "min_acceptable_price_per_kg"],
      ambiguity_flags: ["unknown_unit"],
    },
    voiceRecording: false,
    voiceSeconds: 0,
    busy: {},
    errors: {},
    notices: {},
  });

  assert.ok(!voiceHtmlBn.includes("unknown_unit"), "Must not expose raw ambiguity flag unknown_unit");
  assert.ok(!voiceHtmlBn.includes("gnani_prisma_v3"), "Must not expose raw STT provider identifier");
  assert.ok(!voiceHtmlBn.includes("Idempotency ID"), "Must not expose raw Idempotency ID label");
  assert.ok(voiceHtmlBn.includes("পরিমাণ (কেজি)"), "Maps total_kg to Bengali field label");
  assert.ok(voiceHtmlBn.includes("পরিমাণ কেজিতে (কেজি) নিশ্চিত করুন"), "Maps unknown_unit to friendly Bengali instruction");
  assert.ok(voiceHtmlBn.includes("ফুল কোথায় রেখেছেন?"), "Uses preferred Bengali storage question");
  assert.ok(voiceHtmlBn.includes("সর্বনিম্ন বিক্রির দাম"), "Uses preferred Bengali min price label");

  // 2. Inspection view hides Gate 1 / Gate 2 technical tokens and lot version numbers
  const inspectHtml = renderInspection({
    lang: "en",
    session: farmerSession,
    harvests: [{ id: "lot-1", flower_type: "marigold", total_kg: "50.000", district: "Panskura", version: 7 }],
    inspectLotId: "lot-1",
    inspectImage: null,
    inspectResult: {
      observed_condition: "fresh",
      freshness_risk: "lower_risk",
      vision_gate1_is_flower: true,
      vision_gate2_clarity: "sufficient",
      detected_flower_type: "marigold",
      visual_notes_en: "Petals appear bright and intact.",
      risk_summary_en: "Lower risk of spoilage under shaded storage.",
      weather_temp_c: 24.1,
      weather_humidity_pct: 62,
      weather_rain_mm: 0,
    },
    busy: {},
    errors: {},
  });

  assert.ok(!inspectHtml.includes("Gate 1:"), "Must not expose Gate 1 boolean in farmer UI");
  assert.ok(!inspectHtml.includes("(v7)"), "Must not expose internal lot version number in farmer dropdown");
  assert.ok(inspectHtml.includes("Risk of flowers spoiling"), "Uses preferred freshness risk heading");

  // 3. Settings view does not expose raw /api/sessions/me path
  const settingsHtml = renderSettings(
    { lang: "en", speechLang: "bn", audioEnabled: true, session: farmerSession, offlineDrafts: [], notices: {} },
    { isOnline: () => true }
  );
  assert.ok(!settingsHtml.includes("/api/sessions/me"), "Must not expose raw API path on Verify Session button");

  // 4. Hindi dictionary covers farmer workflows natively (not falling back to English)
  const hi = getDict("hi");
  assert.equal(hi.recoveryTitle, "वैकल्पिक बिक्री योजना");
  assert.equal(hi.projectedStanding, "खर्च के बाद अनुमानित आय");
  assert.equal(hi.confirmedPlatform, "पक्के ऑर्डर");
  assert.equal(hi.refreshStatus, "फिर से जाँचें");
  assert.equal(tFieldName("hi", "total_kg"), "मात्रा (किग्रा)");
  assert.ok(tAmbiguityFlag("hi", "unknown_unit").includes("किग्रा"));

  // 5. Santali explicitly remains text-preview only
  const sat = getDict("sat");
  assert.ok(sat.santaliNotice.includes("Experimental text preview only"));
});

test("P3-16: CSS reserves header/bottom-nav scroll offsets and index.html exposes localizable skip link", () => {
  const css = fs.readFileSync(path.join(__dirname, "../src/input.css"), "utf8");
  const html = fs.readFileSync(path.join(__dirname, "../src/index.html"), "utf8");

  assert.ok(css.includes("--header-height:"), "Defines shared --header-height CSS variable");
  assert.ok(css.includes("--bottom-nav-height:"), "Defines shared --bottom-nav-height CSS variable");
  assert.ok(css.includes("scroll-padding-top:"), "Reserves scroll-padding-top for sticky header");
  assert.ok(css.includes("scroll-padding-bottom:"), "Reserves scroll-padding-bottom for fixed bottom nav");
  assert.ok(css.includes("scroll-margin-top:"), "Applies scroll-margin-top to headings and controls");
  assert.ok(css.includes("scroll-margin-bottom:"), "Applies scroll-margin-bottom to headings and controls");
  assert.ok(html.includes('id="skip-link"'), "Skip link has stable id for runtime localization");
});

test("P3-14 (Complete localization): Zero untranslated EN/BN/HI dictionary keys outside allowlist, deterministic HI inspection, localized weather statuses & structured errors", () => {
  const en = getDict("en");
  const bn = getDict("bn");
  const hi = getDict("hi");

  // 1. Key-by-key coverage audit across EN, BN, and HI
  const untranslatedBn = [];
  const untranslatedHi = [];
  for (const key of Object.keys(en)) {
    if (SHARED_I18N_ALLOWLIST.has(key)) continue;
    if (typeof en[key] === "string") {
      if (bn[key] === en[key]) untranslatedBn.push(key);
      if (hi[key] === en[key]) untranslatedHi.push(key);
    } else if (typeof en[key] === "function") {
      if (String(bn[key]) === String(en[key])) untranslatedBn.push(`${key}()`);
      if (String(hi[key]) === String(en[key])) untranslatedHi.push(`${key}()`);
    }
  }
  assert.deepEqual(untranslatedBn, [], `Untranslated BN keys: ${untranslatedBn.join(", ")}`);
  assert.deepEqual(untranslatedHi, [], `Untranslated HI keys: ${untranslatedHi.join(", ")}`);

  // 2. Inspection in HI NEVER displays Bengali narrative, places EN notes in expandable English section, and hides raw weather status codes
  const farmerSession = { workspace_id: "ws-i18n-insp", role: "farmer", mode: "demo" };
  const sampleRes = {
    observed_condition: "visibly_wilted",
    freshness_risk: "elevated_risk",
    vision_gate1_is_flower: true,
    vision_gate2_clarity: "sufficient",
    detected_flower_type: "rose",
    flower_name_bn: "বাংলা_গোলাপ_শুধু",
    visual_notes_en: "EN_ORIGINAL_PETAL_NOTES",
    visual_notes_bn: "বাংলা_বর্ণনা_হিন্দিতে_আসবে_না",
    risk_summary_en: "EN_ORIGINAL_RISK_SUMMARY",
    risk_summary_bn: "বাংলা_ঝুঁকি_হিন্দিতে_আসবে_না",
    weather_temp_c: null,
    weather_humidity_pct: null,
    weather_rain_mm: null,
    risk_assumptions: { weather_source: { status: "malformed_response" } },
  };

  const hiInspectHtml = renderInspection({
    lang: "hi",
    session: farmerSession,
    harvests: [{ id: "lot-1", flower_type: "rose", total_kg: "20.000", district: "Nadia", version: 1 }],
    inspectLotId: "lot-1",
    inspectImage: null,
    inspectResult: sampleRes,
    busy: {},
    errors: {},
  });

  assert.ok(!hiInspectHtml.includes("বাংলা_গোলাপ_শুধু"), "HI must NOT display Bengali flower name");
  assert.ok(!hiInspectHtml.includes("বাংলা_বর্ণনা_হিন্দিতে_আসবে_না"), "HI must NOT display Bengali visual notes");
  assert.ok(!hiInspectHtml.includes("বাংলা_ঝুঁকি_হিন্দিতে_আসবে_না"), "HI must NOT display Bengali risk summary");
  assert.ok(!hiInspectHtml.includes("malformed_response"), "Must NOT display raw weather status identifier");
  assert.ok(hiInspectHtml.includes("गुलाब") && hiInspectHtml.includes("मुरझाया हुआ"), "Deterministic HI observation rendered");
  assert.ok(hiInspectHtml.includes("मूल विवरण (English)") && hiInspectHtml.includes("EN_ORIGINAL_PETAL_NOTES"), "Original EN notes placed in labelled expandable section");

  // Unknown weather status maps to generic localized unavailable message (never raw code)
  for (const lang of ["en", "bn", "hi"]) {
    const unknownText = tWeatherStatus(lang, "mystery_vendor_code_99");
    assert.ok(!unknownText.includes("mystery_vendor_code_99"));
    assert.equal(unknownText, getDict(lang).weatherUnavailableGeneric);
  }

  // 3. Structured phone validator error translates in EN, BN, HI
  const invalidPhone = buildExternalContactPayload({ name: "Trader", phone: "123", flower_type: "rose" });
  assert.equal(invalidPhone.ok, false);
  assert.equal(invalidPhone.errorKey, "contactErrPhoneInvalid");
  assert.equal(invalidPhone.field, "phone");
  assert.ok(tErrorKey("en", invalidPhone.errorKey).includes("10-digit"));
  assert.ok(tErrorKey("bn", invalidPhone.errorKey).includes("১০ সংখ্যার"));
  assert.ok(tErrorKey("hi", invalidPhone.errorKey).includes("10 अंकों"));
});
