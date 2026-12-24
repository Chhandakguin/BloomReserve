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
import { renderHarvestsOrders } from "../src/js/views/harvests.js";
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

let uxBootCounter = 0;

async function bootUxApp({ fetchImpl, initialHash = "#home", lang = "en" }) {
  const ls = createStorageMock();
  ls.setItem("bloomreserve_prefs_v1", JSON.stringify({ lang, onboarded: true, audioEnabled: true }));
  const ss = createStorageMock();
  const appListeners = new Map();
  const windowListeners = new Map();
  const elementsById = new Map();
  const focusLog = [];
  const selectionLog = [];
  let activeElement = null;
  let html = "";
  let currentHash = initialHash;
  let hashWrites = 0;

  let contactDetailsEl = null;
  let contactFormEl = null;
  let contactInputs = {};

  function parseInputAttr(tagName, nameAttr) {
    const re = new RegExp(`<${tagName}[^>]*name="${nameAttr}"[^>]*>`, "i");
    const m = html.match(re);
    if (!m) return null;
    const tag = m[0];
    const valMatch = tag.match(/value="([^"]*)"/);
    return { tag, value: valMatch ? valMatch[1] : "" };
  }

  function makeFocusableInput(formId, name, type = "text", initialValue = "") {
    const el = {
      id: "",
      name,
      type,
      value: initialValue,
      selectionStart: null,
      selectionEnd: null,
      getAttribute: () => null,
      closest: (sel) => (sel === "form" ? { id: formId, getAttribute: () => null } : null),
      focus: () => {
        activeElement = el;
        focusLog.push(`#${formId} [name="${name}"]`);
      },
      setSelectionRange: (s, e) => {
        el.selectionStart = s;
        el.selectionEnd = e;
        selectionLog.push({ name, start: s, end: e });
      },
    };
    return el;
  }

  const appEl = {
    get innerHTML() {
      return html;
    },
    set innerHTML(val) {
      html = String(val);
      elementsById.clear();
      contactDetailsEl = null;
      contactFormEl = null;
      contactInputs = {};

      if (html.includes('id="external-contact-details"')) {
        const dL = [];
        contactDetailsEl = {
          open: /<details[^>]*id="external-contact-details"[^>]*\bopen\b/.test(html),
          addEventListener: (t, fn) => {
            if (t === "toggle") dL.push(fn);
          },
          toggleOpen: (isOpen) => {
            contactDetailsEl.open = Boolean(isOpen);
            dL.forEach((fn) => fn({ target: contactDetailsEl }));
          },
        };
        elementsById.set("external-contact-details", contactDetailsEl);
      }

      if (html.includes('id="external-contact-form"')) {
        const fL = new Map();
        const fieldSpecs = [
          ["name", "input", "text"],
          ["phone", "input", "tel"],
          ["flower_type", "select", "select-one"],
          ["max_capacity_kg", "input", "number"],
          ["price_per_kg", "input", "number"],
          ["fixed_trip_cost", "input", "number"],
          ["deadline_at", "input", "datetime-local"],
          ["expires_at", "input", "datetime-local"],
        ];
        for (const [fname, tagName, ftype] of fieldSpecs) {
          let initialVal = "";
          if (tagName === "select") {
            const selMatch = html.match(/<option value="([^"]+)" selected>/);
            initialVal = selMatch ? selMatch[1] : "marigold";
          } else {
            const parsed = parseInputAttr(tagName, fname);
            initialVal = parsed ? parsed.value : "";
          }
          contactInputs[fname] = makeFocusableInput("external-contact-form", fname, ftype, initialVal);
        }
        contactFormEl = {
          id: "external-contact-form",
          inputs: contactInputs,
          addEventListener: (t, fn) => {
            if (!fL.has(t)) fL.set(t, []);
            fL.get(t).push(fn);
          },
          setField: (fname, value) => {
            if (!contactInputs[fname]) {
              contactInputs[fname] = makeFocusableInput("external-contact-form", fname, "text", value);
            }
            contactInputs[fname].value = value;
            (fL.get("input") || []).forEach((fn) => fn({ target: contactInputs[fname] }));
          },
          submit: () => {
            (fL.get("submit") || []).forEach((fn) => fn({ preventDefault() {}, currentTarget: contactFormEl }));
          },
        };
        elementsById.set("external-contact-form", contactFormEl);
      }
    },
    contains: (el) => Boolean(el && Object.values(contactInputs).includes(el)),
    addEventListener(t, fn) {
      if (!appListeners.has(t)) appListeners.set(t, []);
      appListeners.get(t).push(fn);
    },
    querySelector(sel) {
      if (sel === "h1") {
        const m = html.match(/<h1[^>]*>([^<]*)<\/h1>/);
        if (!m) return null;
        const h1 = {
          tagName: "H1",
          textContent: m[1],
          attrs: {},
          setAttribute: (k, v) => {
            h1.attrs[k] = v;
          },
          focus: () => {
            activeElement = h1;
            focusLog.push(`h1:${m[1]}`);
          },
        };
        return h1;
      }
      const contactSel = sel.match(/^#external-contact-form \[name="([^"]+)"\]$/);
      if (contactSel && contactInputs[contactSel[1]]) {
        return contactInputs[contactSel[1]];
      }
      return null;
    },
    dispatchClick(action, attrs = {}) {
      const all = { "data-action": action, ...attrs };
      const btn = { getAttribute: (k) => (k in all ? String(all[k]) : null) };
      for (const fn of appListeners.get("click") || []) {
        fn({ target: { closest: (sel) => (sel === "[data-action]" ? btn : null) }, preventDefault() {} });
      }
    },
  };

  globalThis.FormData = class MockFormData {
    constructor(form) {
      this._inputs = (form && form.inputs) || {};
    }
    get(key) {
      return Object.prototype.hasOwnProperty.call(this._inputs, key) ? this._inputs[key].value : null;
    }
  };
  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.fetch = fetchImpl;
  globalThis.indexedDB = undefined;
  Object.defineProperty(globalThis, "navigator", {
    value: { onLine: true },
    configurable: true,
    writable: true,
  });
  globalThis.document = {
    documentElement: { lang },
    get activeElement() {
      return activeElement;
    },
    set activeElement(v) {
      activeElement = v;
    },
    getElementById: (id) => (id === "app" ? appEl : elementsById.get(id) || null),
    querySelectorAll: () => [],
  };
  const loc = {
    get hash() {
      return currentHash;
    },
    set hash(v) {
      currentHash = String(v);
      hashWrites += 1;
    },
  };
  globalThis.window = {
    indexedDB: undefined,
    location: loc,
    scrollTo: () => {},
    addEventListener: (t, fn) => {
      if (!windowListeners.has(t)) windowListeners.set(t, []);
      windowListeners.get(t).push(fn);
    },
  };

  uxBootCounter += 1;
  await import(`../src/js/app.js?p316_ux=${uxBootCounter}`);
  await flush(16);

  return {
    appEl,
    focusLog,
    selectionLog,
    getHashWrites: () => hashWrites,
    resetHashWrites: () => {
      hashWrites = 0;
    },
    setActiveElement: (el) => {
      activeElement = el;
    },
    getContactDetails: () => contactDetailsEl,
    getContactForm: () => contactFormEl,
    getContactInput: (name) => contactInputs[name] || null,
    simulateBrowserHashChange: (newHash) => {
      currentHash = newHash;
      for (const fn of windowListeners.get("hashchange") || []) fn();
    },
  };
}

test("P3-16 (Navigation continuity): hashchange / Back-Forward routes through navigate(allowed, { pushHash: false }), avoids recursive hash writes, focuses destination h1, and preserves cursor on same-route rerender", async () => {
  const wsId = "ws-p316-nav";
  const env = await bootUxApp({
    initialHash: "#home",
    lang: "en",
    fetchImpl: async (url) => {
      if (String(url).endsWith("/api/sessions/me")) {
        return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo", expires_at: "2026-12-26T00:00:00Z" });
      }
      return jsonResponse([]);
    },
  });

  env.focusLog.length = 0;
  env.resetHashWrites();

  // Simulate browser Forward / direct hash navigation to #settings
  env.simulateBrowserHashChange("#settings");
  assert.equal(env.getHashWrites(), 0, "hashchange must NOT recursively write window.location.hash");
  assert.equal(env.focusLog.length, 1, "Genuine route change via hashchange must focus destination h1");
  assert.ok(env.focusLog[0].startsWith("h1:"), `Expected destination h1 focus, got ${env.focusLog[0]}`);
  assert.equal(document.activeElement.attrs.tabindex, "-1", "Destination h1 receives tabindex=-1 for programmatic focus");

  // Simulate browser Back to #harvests
  env.focusLog.length = 0;
  env.simulateBrowserHashChange("#harvests");
  assert.equal(env.getHashWrites(), 0, "Back hashchange must NOT write window.location.hash");
  assert.equal(env.focusLog.length, 1);
  assert.ok(env.focusLog[0].startsWith("h1:"), "Destination h1 focused on #harvests");

  // Same-route rerender (language toggle) preserves focused input and cursor position
  const nameInput = env.getContactInput("name");
  assert.ok(nameInput, "Contact name input rendered on #harvests");
  env.getContactForm().setField("name", "Nadia");
  nameInput.selectionStart = 3;
  nameInput.selectionEnd = 3;
  env.setActiveElement(nameInput);
  env.focusLog.length = 0;
  env.selectionLog.length = 0;

  env.appEl.dispatchClick("toggle-lang");
  assert.equal(
    env.focusLog[env.focusLog.length - 1],
    '#external-contact-form [name="name"]',
    "Same-route rerender preserves focus on active input instead of jumping to h1"
  );
  assert.deepEqual(
    env.selectionLog[env.selectionLog.length - 1],
    { name: "name", start: 3, end: 3 },
    "Cursor position preserved across same-route rerender"
  );
});

test("P3-16 (Contact form continuity): invalid phone keeps form open, preserves values, renders localized aria-invalid/aria-describedby errors, focuses first invalid input, and clears draft on success or role switch", async () => {
  const wsId = "ws-p316-contact";
  let currentRole = "farmer";
  const createdBuyers = [];

  const env = await bootUxApp({
    initialHash: "#harvests",
    lang: "en",
    fetchImpl: async (url, init = {}) => {
      const u = String(url);
      if (u.endsWith("/api/sessions/me")) {
        return jsonResponse({ workspace_id: wsId, role: currentRole, mode: "demo", expires_at: "2026-12-26T00:00:00Z" });
      }
      if (u.endsWith("/api/sessions/demo/role") && init.method === "POST") {
        const body = JSON.parse(init.body);
        currentRole = body.role;
        return jsonResponse({ workspace_id: wsId, role: currentRole, mode: "demo", expires_at: "2026-12-26T00:00:00Z" });
      }
      if (u.endsWith("/api/buyers") && init.method === "POST") {
        const body = JSON.parse(init.body);
        createdBuyers.push(body);
        return jsonResponse({ id: `buyer-${createdBuyers.length}`, ...body, remaining_capacity_kg: body.max_capacity_kg }, 201);
      }
      if (u.endsWith("/api/buyers")) {
        return jsonResponse(createdBuyers.map((b, i) => ({ id: `buyer-${i + 1}`, ...b, remaining_capacity_kg: b.max_capacity_kg })));
      }
      return jsonResponse([]);
    },
  });

  // 1. Expand contact form, enter name + invalid phone, submit
  env.getContactDetails().toggleOpen(true);
  env.getContactForm().setField("name", "Nadia Rose Trader");
  env.getContactForm().setField("phone", "123");
  env.focusLog.length = 0;

  env.getContactForm().submit();
  await flush(6);

  assert.equal(createdBuyers.length, 0, "Invalid contact must NOT send POST /api/buyers");
  assert.ok(/<details[^>]*id="external-contact-details"[^>]*\bopen\b/.test(env.appEl.innerHTML), "Form remains expanded on validation failure");
  assert.ok(env.appEl.innerHTML.includes('value="Nadia Rose Trader"'), "Entered contact name is preserved");
  assert.ok(env.appEl.innerHTML.includes('value="123"'), "Entered invalid phone is preserved for editing");
  assert.match(
    env.appEl.innerHTML,
    /<input[^>]*name="phone"[^>]*aria-invalid="true"[^>]*aria-describedby="ext-err-phone"/,
    "Invalid phone input has aria-invalid and aria-describedby"
  );
  assert.match(
    env.appEl.innerHTML,
    /<span id="ext-err-phone" role="alert"[^>]*>[^<]*10-digit[^<]*<\/span>/,
    "Inline EN validation error rendered with matching id"
  );
  assert.equal(
    env.focusLog[env.focusLog.length - 1],
    '#external-contact-form [name="phone"]',
    "First invalid input (phone) receives focus after validation failure"
  );

  // 2. Switch language to HI and BN -> form stays open, values stay, inline error updates cleanly
  env.appEl.dispatchClick("set-lang", { "data-lang": "hi" });
  assert.ok(/<details[^>]*id="external-contact-details"[^>]*\bopen\b/.test(env.appEl.innerHTML), "Form stays open across HI switch");
  assert.ok(env.appEl.innerHTML.includes('value="Nadia Rose Trader"'), "Name preserved across HI switch");
  assert.match(env.appEl.innerHTML, /<span id="ext-err-phone" role="alert"[^>]*>[^<]*10 अंकों[^<]*<\/span>/, "Inline error updates to HI");

  env.appEl.dispatchClick("set-lang", { "data-lang": "bn" });
  assert.match(env.appEl.innerHTML, /<span id="ext-err-phone" role="alert"[^>]*>[^<]*১০ সংখ্যার[^<]*<\/span>/, "Inline error updates to BN");

  // 3. Fix phone and submit successfully -> POST succeeds and clears contactFormDraft
  env.getContactForm().setField("phone", "9876543210");
  env.getContactForm().submit();
  await flush(16);

  assert.equal(createdBuyers.length, 1, "Valid external contact submitted once");
  assert.equal(createdBuyers[0].buyer_type, "external_farmer_contact");
  assert.equal(createdBuyers[0].phone, "+919876543210");
  assert.ok(!/<details[^>]*id="external-contact-details"[^>]*\bopen\b/.test(env.appEl.innerHTML), "Draft collapses & clears after successful submit");
  assert.ok(!env.appEl.innerHTML.includes('value="Nadia Rose Trader"'), "Old draft values cleared after successful submit");
  assert.ok(!env.appEl.innerHTML.includes('id="ext-err-phone"'), "Old validation errors cleared after successful submit");

  // 4. Draft also clears on role switch (farmer -> buyer -> farmer)
  env.getContactDetails().toggleOpen(true);
  env.getContactForm().setField("name", "Unsaved Draft Trader");
  env.getContactForm().setField("phone", "45");
  env.getContactForm().submit();
  await flush(6);
  assert.ok(env.appEl.innerHTML.includes('value="Unsaved Draft Trader"'));

  env.appEl.dispatchClick("switch-role", { "data-role": "buyer" });
  await flush(16);
  env.appEl.dispatchClick("switch-role", { "data-role": "farmer" });
  await flush(16);
  env.simulateBrowserHashChange("#harvests");
  await flush(6);

  assert.ok(!env.appEl.innerHTML.includes("Unsaved Draft Trader"), "contactFormDraft cleared on role switch");
  assert.ok(!/<details[^>]*id="external-contact-details"[^>]*\bopen\b/.test(env.appEl.innerHTML), "Draft closed after role switch");
  assert.ok(!env.appEl.innerHTML.includes('id="ext-err-phone"'), "Validation errors cleared after role switch");
});

test("P3-14 (Final localization): Voice HI never leaks BN confirmation, harvest prices & humidity localize across EN/BN/HI, and EN->BN->HI->EN preserves form values & prefs", async () => {
  const farmerSession = { workspace_id: "ws-p314-final", role: "farmer", mode: "demo", expires_at: "2026-12-26T00:00:00Z" };

  // 1. Voice confirmation in HI with both BN & EN strings + Bengali confirmation_audio
  const voiceStateBase = {
    speechLang: "hi",
    session: farmerSession,
    harvestForm: {
      client_request_id: "uuid-voice-hi",
      flower_type: "rose",
      total_kg: "25",
      storage_condition: "shaded",
      district: "Nadia",
      min_acceptable_price_per_kg: "40.00",
      fallback_net_per_kg: "0.00",
    },
    voiceResult: {
      transcript: "25 kilo gulab Nadia 40 taka",
      draft: {
        flower_type: "rose",
        total_kg: "25.000",
        storage_condition: "shaded",
        district: "Nadia",
        min_acceptable_price_per_kg: "40.00",
      },
      missing_required_fields: [],
      ambiguity_flags: [],
      confirmation_text_bn: "বাংলা_কনফার্মেশন_হিন্দিতে_আসবে_না",
      confirmation_text_en: "Original English confirmation: 25 kg roses in Nadia.",
      confirmation_audio: { audio_base64: "UklGRg==", mime_type: "audio/mp3" },
    },
    voiceRecording: false,
    voiceSeconds: 0,
    busy: {},
    errors: {},
    notices: {},
  };

  const hiVoiceHtml = renderVoice({ ...voiceStateBase, lang: "hi" });
  assert.ok(!hiVoiceHtml.includes("বাংলা_কনফার্মেশন_হিন্দিতে_আসবে_না"), "Primary Hindi review must NOT contain Bengali confirmation text");
  assert.ok(hiVoiceHtml.includes("कृपया फूलों की जानकारी, मात्रा और बिक्री की कीमत की जाँच करें।"), "Hindi review prompt rendered");
  assert.ok(hiVoiceHtml.includes("गुलाब") && hiVoiceHtml.includes("25 kg") && hiVoiceHtml.includes("Nadia"), "Only extracted structured fields shown in HI");
  assert.ok(hiVoiceHtml.includes("मूल पुष्टि विवरण (English)") && hiVoiceHtml.includes("Original English confirmation: 25 kg roses in Nadia."), "Original EN confirmation placed in optional English disclosure");
  assert.ok(hiVoiceHtml.includes("सुनें (बंगाली ऑडियो)"), "Audio button explicitly indicates Bengali audio");
  assert.ok(!hiVoiceHtml.includes("सुनें (हिन्दी ऑडियो)"), "Must NOT advertise native Hindi audio when backend only supplies Bengali audio");

  const enVoiceHtml = renderVoice({ ...voiceStateBase, lang: "en" });
  assert.ok(enVoiceHtml.includes("Original English confirmation: 25 kg roses in Nadia."), "EN uses confirmation_text_en");
  assert.ok(!enVoiceHtml.includes("বাংলা_কনফার্মেশন_হিন্দিতে_আসবে_না"), "EN does not render BN confirmation");

  const bnVoiceHtml = renderVoice({ ...voiceStateBase, lang: "bn" });
  assert.ok(bnVoiceHtml.includes("বাংলা_কনফার্মেশন_হিন্দিতে_আসবে_না"), "BN uses confirmation_text_bn");

  // 2. Harvest cards localize price labels across EN, BN, HI without hardcoded Min/Fallback
  const lotSample = {
    id: "lot-price-1",
    flower_type: "marigold",
    total_kg: "50.000",
    available_kg: "50.000",
    confirmed_sold_kg: "0.000",
    pending_external_offer_kg: "0.000",
    district: "Panskura",
    storage_condition: "shaded",
    freshness_risk: "lower_risk",
    min_acceptable_price_per_kg: "40.00",
    fallback_net_per_kg: "15.00",
  };
  const harvestsBase = {
    hoTab: "harvests",
    session: farmerSession,
    harvests: [lotSample],
    buyers: [],
    orders: [],
    busy: {},
    errors: {},
    notices: {},
  };

  const enHarvestHtml = renderHarvestsOrders({ ...harvestsBase, lang: "en" });
  assert.ok(enHarvestHtml.includes("Lowest selling price: ₹40.00/kg"));
  assert.ok(enHarvestHtml.includes("Alternative net price: ₹15.00/kg"));
  assert.ok(!enHarvestHtml.includes("Min ₹40.00") && !enHarvestHtml.includes("Fallback ₹15.00"));

  const bnHarvestHtml = renderHarvestsOrders({ ...harvestsBase, lang: "bn" });
  assert.ok(bnHarvestHtml.includes("সর্বনিম্ন বিক্রির দাম: ₹40.00/kg"));
  assert.ok(bnHarvestHtml.includes("বিকল্প বিক্রিতে খরচ বাদে দাম: ₹15.00/kg"));

  const hiHarvestHtml = renderHarvestsOrders({ ...harvestsBase, lang: "hi" });
  assert.ok(hiHarvestHtml.includes("न्यूनतम बिक्री मूल्य: ₹40.00/kg"));
  assert.ok(hiHarvestHtml.includes("वैकल्पिक बिक्री में खर्च के बाद की कीमत: ₹15.00/kg"));
  assert.ok(!hiHarvestHtml.includes("Min ₹") && !hiHarvestHtml.includes("Fallback ₹"));

  // 3. Humidity labels match selected language (no hardcoded RH)
  const inspectBase = {
    session: farmerSession,
    harvests: [lotSample],
    inspectLotId: lotSample.id,
    inspectImage: null,
    inspectResult: {
      observed_condition: "fresh",
      freshness_risk: "lower_risk",
      vision_gate1_is_flower: true,
      vision_gate2_clarity: "sufficient",
      detected_flower_type: "marigold",
      weather_temp_c: 24.1,
      weather_humidity_pct: 62,
      weather_rain_mm: 0,
    },
    busy: {},
    errors: {},
  };

  const enInsp = renderInspection({ ...inspectBase, lang: "en" });
  assert.ok(enInsp.includes("Humidity: 62%") && !enInsp.includes("% RH"));

  const bnInsp = renderInspection({ ...inspectBase, lang: "bn" });
  assert.ok(bnInsp.includes("আর্দ্রতা: 62%") && !bnInsp.includes("% RH"));

  const hiInsp = renderInspection({ ...inspectBase, lang: "hi" });
  assert.ok(hiInsp.includes("आर्द्रता: 62%") && !hiInsp.includes("% RH"));

  // 4. Switch EN -> BN -> HI -> EN without changing form values (and persist lang preference)
  const env = await bootUxApp({
    initialHash: "#harvests",
    lang: "en",
    fetchImpl: async (url) => {
      if (String(url).endsWith("/api/sessions/me")) return jsonResponse(farmerSession);
      return jsonResponse([]);
    },
  });

  env.getContactDetails().toggleOpen(true);
  env.getContactForm().setField("name", "Nadia Rose Trader");
  env.getContactForm().setField("phone", "9876543210");
  env.getContactForm().setField("max_capacity_kg", "42.500");

  for (const nextLang of ["bn", "hi", "en"]) {
    env.appEl.dispatchClick("set-lang", { "data-lang": nextLang });
    assert.equal(document.documentElement.lang, nextLang, `document lang updated to ${nextLang}`);
    const savedPrefs = JSON.parse(globalThis.localStorage.getItem("bloomreserve_prefs_v1") || "{}");
    assert.equal(savedPrefs.lang, nextLang, `localStorage persisted lang=${nextLang}`);
    assert.ok(env.appEl.innerHTML.includes('value="Nadia Rose Trader"'), `name preserved after switch to ${nextLang}`);
    assert.ok(env.appEl.innerHTML.includes('value="9876543210"'), `phone preserved after switch to ${nextLang}`);
    assert.ok(env.appEl.innerHTML.includes('value="42.500"'), `capacity preserved after switch to ${nextLang}`);
  }
});

test("P3-14 (Voice review technical field leakage): needsClarification suppresses raw backend confirmation & disclosures across EN, BN, HI while preserving complete drafts", () => {
  const farmerSession = { workspace_id: "ws-p314-leak", role: "farmer", mode: "demo", expires_at: "2026-12-26T00:00:00Z" };
  const INTERNAL_IDS = [
    "min_acceptable_price_per_kg",
    "total_kg",
    "flower_type",
    "storage_condition",
    "fallback_net_per_kg",
    "unknown_unit",
    "missing_unit",
    "ambiguous_quantity",
    "ambiguous_price",
    "multiple_numbers",
    "low_confidence_stt",
    "unmapped_secret_field_v9",
    "unmapped_flag_code_v9",
  ];

  const extractReviewCardHtml = (fullHtml) => fullHtml.split('<section id="review-form"')[0];
  const stripHtmlTags = (s) => s.replace(/<[^>]+>/g, " ");

  const baseForm = {
    client_request_id: "uuid-voice-leak",
    flower_type: "marigold",
    total_kg: "30",
    storage_condition: "shaded",
    district: "Panskura",
    min_acceptable_price_per_kg: "",
    fallback_net_per_kg: "0.00",
  };

  const leakyConfirmEn =
    "Draft extracted, but please provide missing fields: min_acceptable_price_per_kg, total_kg (flags: unknown_unit).";
  const leakyConfirmBn =
    "খসড়া তৈরি হয়েছে, অনুগ্রহ করে পূরণ করুন: min_acceptable_price_per_kg, total_kg (unknown_unit)।";

  const assertNoLeakInCardOrVisibleText = (fullHtml, label) => {
    const cardHtml = extractReviewCardHtml(fullHtml);
    const visibleText = stripHtmlTags(fullHtml);
    assert.ok(!cardHtml.includes("<details"), `${label}: incomplete draft must not expose expandable disclosures`);
    assert.ok(!cardHtml.includes(leakyConfirmEn), `${label}: raw EN backend confirmation suppressed`);
    assert.ok(!cardHtml.includes(leakyConfirmBn), `${label}: raw BN backend confirmation suppressed`);
    for (const id of INTERNAL_IDS) {
      assert.ok(!cardHtml.includes(id), `${label}: internal identifier "${id}" leaked in confirmation card`);
      assert.ok(!visibleText.includes(id), `${label}: internal identifier "${id}" leaked in visible text`);
    }
  };

  // 1. Missing required fields only
  const expectedMissingOnly = {
    en: "Please provide the missing information: Lowest selling price.",
    bn: "অনুগ্রহ করে অনুপস্থিত তথ্যটি দিন: সর্বনিম্ন বিক্রির দাম।",
    hi: "कृपया छूटी हुई जानकारी भरें: न्यूनतम बिक्री मूल्य।",
  };
  for (const lang of ["en", "bn", "hi"]) {
    const html = renderVoice({
      lang,
      speechLang: lang,
      session: farmerSession,
      harvestForm: baseForm,
      voiceResult: {
        transcript: "30 kg marigold Panskura",
        draft: { flower_type: "marigold", total_kg: "30.000", storage_condition: "shaded", district: "Panskura" },
        missing_required_fields: ["min_acceptable_price_per_kg"],
        ambiguity_flags: [],
        confirmation_text_en: leakyConfirmEn,
        confirmation_text_bn: leakyConfirmBn,
        confirmation_audio: { audio_base64: "UklGRg==", mime_type: "audio/mp3" },
      },
      voiceRecording: false,
      voiceSeconds: 0,
      busy: {},
      errors: {},
      notices: {},
    });
    assertNoLeakInCardOrVisibleText(html, `missing-only/${lang}`);
    assert.ok(html.includes(expectedMissingOnly[lang]), `missing-only/${lang}: localized prompt rendered`);
    assert.ok(html.includes('value="30"') && html.includes('value="Panskura"'), `missing-only/${lang}: extracted values preserved`);
    assert.ok(html.includes(getDict(lang).listenBn), `missing-only/${lang}: Bengali audio label preserved`);
  }

  // 2. Ambiguity flags only
  for (const lang of ["en", "bn", "hi"]) {
    const html = renderVoice({
      lang,
      speechLang: lang,
      session: farmerSession,
      harvestForm: { ...baseForm, min_acceptable_price_per_kg: "40.00" },
      voiceResult: {
        transcript: "30 marigold Panskura 40",
        draft: {
          flower_type: "marigold",
          total_kg: "30.000",
          storage_condition: "shaded",
          district: "Panskura",
          min_acceptable_price_per_kg: "40.00",
        },
        missing_required_fields: [],
        ambiguity_flags: ["unknown_unit", "ambiguous_price"],
        confirmation_text_en: leakyConfirmEn,
        confirmation_text_bn: leakyConfirmBn,
      },
      voiceRecording: false,
      voiceSeconds: 0,
      busy: {},
      errors: {},
      notices: {},
    });
    assertNoLeakInCardOrVisibleText(html, `ambiguity-only/${lang}`);
    assert.ok(html.includes(tAmbiguityFlag(lang, "unknown_unit")), `ambiguity-only/${lang}: mapped unit guidance shown`);
    assert.ok(html.includes(tAmbiguityFlag(lang, "ambiguous_price")), `ambiguity-only/${lang}: mapped price guidance shown`);
  }

  // 3. Both missing fields and ambiguity flags
  for (const lang of ["en", "bn", "hi"]) {
    const html = renderVoice({
      lang,
      speechLang: lang,
      session: farmerSession,
      harvestForm: { ...baseForm, total_kg: "" },
      voiceResult: {
        transcript: "marigold Panskura",
        draft: { flower_type: "marigold", storage_condition: "shaded", district: "Panskura" },
        missing_required_fields: ["total_kg", "min_acceptable_price_per_kg"],
        ambiguity_flags: ["multiple_numbers"],
        confirmation_text_en: leakyConfirmEn,
        confirmation_text_bn: leakyConfirmBn,
      },
      voiceRecording: false,
      voiceSeconds: 0,
      busy: {},
      errors: {},
      notices: {},
    });
    assertNoLeakInCardOrVisibleText(html, `both/${lang}`);
    assert.ok(html.includes(tFieldName(lang, "total_kg")), `both/${lang}: localized quantity field label shown`);
    assert.ok(html.includes(tFieldName(lang, "min_acceptable_price_per_kg")), `both/${lang}: localized price field label shown`);
    assert.ok(html.includes(tAmbiguityFlag(lang, "multiple_numbers")), `both/${lang}: localized ambiguity guidance shown`);
  }

  // 4. Unknown field identifiers and unknown ambiguity flags
  for (const lang of ["en", "bn", "hi"]) {
    const d = getDict(lang);
    const html = renderVoice({
      lang,
      speechLang: lang,
      session: farmerSession,
      harvestForm: baseForm,
      voiceResult: {
        transcript: "marigold Panskura",
        draft: { flower_type: "marigold", district: "Panskura" },
        missing_required_fields: ["unmapped_secret_field_v9"],
        ambiguity_flags: ["unmapped_flag_code_v9"],
        confirmation_text_en: "Missing unmapped_secret_field_v9 and unmapped_flag_code_v9",
        confirmation_text_bn: "বাকি unmapped_secret_field_v9",
      },
      voiceRecording: false,
      voiceSeconds: 0,
      busy: {},
      errors: {},
      notices: {},
    });
    assertNoLeakInCardOrVisibleText(html, `unknown-ids/${lang}`);
    assert.ok(!html.includes("unmapped_secret_field_v9"), `unknown-ids/${lang}: unknown field ID never rendered anywhere`);
    assert.ok(!html.includes("unmapped_flag_code_v9"), `unknown-ids/${lang}: unknown flag ID never rendered anywhere`);
    assert.ok(html.includes(d.provideMissingInfoPrompt(d.genericFieldLabel)), `unknown-ids/${lang}: generic localized field guidance rendered`);
  }

  // 5. Complete extraction preserves accepted confirmation-language behavior
  const completeVr = {
    transcript: "30 kg marigold Panskura 40 rupees",
    draft: {
      flower_type: "marigold",
      total_kg: "30.000",
      storage_condition: "shaded",
      district: "Panskura",
      min_acceptable_price_per_kg: "40.00",
    },
    missing_required_fields: [],
    ambiguity_flags: [],
    confirmation_text_en: "Confirmed draft: 30 kg marigold in Panskura at ₹40.00/kg.",
    confirmation_text_bn: "খসড়া প্রস্তুত: পান্সকুড়ায় ৩০ কেজি গাঁদা, ন্যূনতম দাম ₹৪০.০০/কেজি।",
    confirmation_audio: { audio_base64: "UklGRg==", mime_type: "audio/mp3" },
  };
  const completeForm = { ...baseForm, min_acceptable_price_per_kg: "40.00" };

  const enComplete = renderVoice({ lang: "en", speechLang: "en", session: farmerSession, harvestForm: completeForm, voiceResult: completeVr, voiceRecording: false, voiceSeconds: 0, busy: {}, errors: {}, notices: {} });
  assert.ok(enComplete.includes(completeVr.confirmation_text_en), "complete/en: renders confirmation_text_en");

  const bnComplete = renderVoice({ lang: "bn", speechLang: "bn", session: farmerSession, harvestForm: completeForm, voiceResult: completeVr, voiceRecording: false, voiceSeconds: 0, busy: {}, errors: {}, notices: {} });
  assert.ok(bnComplete.includes(completeVr.confirmation_text_bn), "complete/bn: renders confirmation_text_bn");

  const hiComplete = renderVoice({ lang: "hi", speechLang: "hi", session: farmerSession, harvestForm: completeForm, voiceResult: completeVr, voiceRecording: false, voiceSeconds: 0, busy: {}, errors: {}, notices: {} });
  assert.ok(!hiComplete.includes(completeVr.confirmation_text_bn), "complete/hi: never renders Bengali confirmation");
  assert.ok(hiComplete.includes(getDict("hi").voiceReviewPrompt), "complete/hi: renders Hindi review prompt");
  assert.ok(hiComplete.includes("मूल पुष्टि विवरण (English)") && hiComplete.includes(completeVr.confirmation_text_en), "complete/hi: renders optional English disclosure");
});
