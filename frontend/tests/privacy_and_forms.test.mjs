/**
 * Phase B — Targeted Regression Tests for P3-03, P3-04, P3-05, and P3-07.
 *
 * Exercises the actual application handlers (`app.js`), views (`buyer.js`, `voice.js`,
 * `settings.js`, `home.js`), and IndexedDB draft storage (`store.js`).
 */

import assert from "node:assert/strict";
import test from "node:test";

function createStorageMock() {
  const map = new Map();
  return {
    _map: map,
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(String(k), String(v));
    },
    removeItem(k) {
      map.delete(String(k));
    },
    clear() {
      map.clear();
    },
  };
}

/**
 * Minimal synchronous-to-microtask IndexedDB mock supporting objectStore put/get/getAll/delete.
 */
function createIndexedDbMock(backingMap = new Map()) {
  return {
    _store: backingMap,
    open() {
      const req = { result: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      queueMicrotask(() => {
        const db = {
          objectStoreNames: { contains: () => true },
          createObjectStore: () => {},
          close: () => {},
          transaction(_name, _mode) {
            const tx = { oncomplete: null, onerror: null };
            const store = {
              put(rec) {
                backingMap.set(rec.client_request_id, structuredClone(rec));
                queueMicrotask(() => tx.oncomplete && tx.oncomplete());
              },
              get(key) {
                const r = { result: backingMap.has(key) ? structuredClone(backingMap.get(key)) : undefined, onsuccess: null };
                queueMicrotask(() => {
                  if (r.onsuccess) r.onsuccess();
                });
                return r;
              },
              getAll() {
                const r = { result: Array.from(backingMap.values()).map((v) => structuredClone(v)), onsuccess: null, onerror: null };
                queueMicrotask(() => r.onsuccess && r.onsuccess());
                return r;
              },
              delete(key) {
                backingMap.delete(key);
              },
            };
            // Ensure readwrite transactions with get+delete complete after microtasks.
            if (_mode === "readwrite") {
              const origGet = store.get;
              store.get = (key) => {
                const r = origGet(key);
                queueMicrotask(() => queueMicrotask(() => tx.oncomplete && tx.oncomplete()));
                return r;
              };
            }
            tx.objectStore = () => store;
            return tx;
          },
        };
        req.result = db;
        if (req.onupgradeneeded) req.onupgradeneeded();
        if (req.onsuccess) req.onsuccess();
      });
      return req;
    },
  };
}

async function flush(ticks = 18) {
  for (let i = 0; i < ticks; i += 1) {
    await new Promise((r) => setImmediate(r));
  }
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

let importCounter = 0;

/**
 * Boots `app.js` with interactive mock forms for harvest, voice upload, place-order, and buyer-edit.
 */
async function bootInteractiveApp({ fetchImpl, idbBacking = new Map(), initialHash = "#home" }) {
  const localStorage = createStorageMock();
  localStorage.setItem(
    "bloomreserve_prefs_v1",
    JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true })
  );
  const sessionStorage = createStorageMock();
  const appListeners = new Map();
  const winListeners = new Map();
  const elementsById = new Map();
  let formBindings = { harvest: null, voiceFile: null, placeOrder: [], buyerEdit: [], buyerCreate: null };

  function makeMockForm(attrs = {}) {
    const fListeners = new Map();
    const fields = new Map();
    return {
      _fields: fields,
      getAttribute(k) {
        return Object.prototype.hasOwnProperty.call(attrs, k) ? String(attrs[k]) : null;
      },
      addEventListener(type, fn) {
        if (!fListeners.has(type)) fListeners.set(type, []);
        fListeners.get(type).push(fn);
      },
      setField(name, value, extra = {}) {
        fields.set(name, { name, value, ...extra });
        for (const fn of fListeners.get("input") || []) fn({ target: { name, value, ...extra } });
        for (const fn of fListeners.get("change") || []) fn({ target: { name, value, ...extra } });
      },
      querySelector(sel) {
        const m = sel.match(/name='([^']+)'/);
        if (!m) return null;
        const name = m[1];
        const f = fields.get(name);
        if (sel.startsWith("select")) {
          const val = f ? f.value : "";
          const opt = {
            value: val,
            getAttribute: (k) => (f && f.optAttrs && k in f.optAttrs ? String(f.optAttrs[k]) : null),
          };
          return { value: val, selectedIndex: 0, options: [opt] };
        }
        return { value: f ? f.value : "" };
      },
      submit() {
        for (const fn of fListeners.get("submit") || []) {
          fn({ preventDefault() {}, currentTarget: this });
        }
      },
    };
  }

  function rebuildBoundFormsFromHtml(html) {
    elementsById.clear();
    formBindings = { harvest: null, voiceFile: null, placeOrder: [], buyerEdit: [], buyerCreate: null };

    if (html.includes('id="harvest-form"')) {
      const hf = makeMockForm({ id: "harvest-form" });
      elementsById.set("harvest-form", hf);
      formBindings.harvest = hf;
    }
    if (html.includes('id="voice-file-input"')) {
      const vfListeners = [];
      const vf = {
        addEventListener(t, fn) {
          if (t === "change") vfListeners.push(fn);
        },
        triggerFile(file) {
          for (const fn of vfListeners) fn({ target: { files: [file] } });
        },
      };
      elementsById.set("voice-file-input", vf);
      formBindings.voiceFile = vf;
    }
    if (html.includes('id="buyer-create-form"')) {
      const bcf = makeMockForm({ id: "buyer-create-form" });
      elementsById.set("buyer-create-form", bcf);
      formBindings.buyerCreate = bcf;
    }

    // Parse place-order-form instances from rendered HTML
    const orderRe = /<form class="place-order-form[^"]*" data-lot-id="([^"]+)" data-lot-version="([^"]+)"[^>]*>([\s\S]*?)<\/form>/g;
    let om;
    while ((om = orderRe.exec(html)) !== null) {
      const [, lotId, lotVersion, inner] = om;
      const form = makeMockForm({ "data-lot-id": lotId, "data-lot-version": lotVersion });
      // Hydrate current selected buyer and quantity value from rendered HTML
      const selOpt = inner.match(/<option value="([^"]+)" data-buyer-version="([^"]+)" selected>/);
      const firstOpt = inner.match(/<option value="([^"]+)" data-buyer-version="([^"]+)"/);
      const opt = selOpt || firstOpt;
      if (opt) {
        form._fields.set("buyer_id", { name: "buyer_id", value: opt[1], optAttrs: { "data-buyer-version": opt[2] } });
      }
      const qtyM = inner.match(/name="quantity_kg"[^>]*value="([^"]*)"/);
      if (qtyM) {
        form._fields.set("quantity_kg", { name: "quantity_kg", value: qtyM[1] });
      }
      formBindings.placeOrder.push(form);
    }

    const editRe = /<form class="buyer-edit-form[^"]*" data-buyer-id="([^"]+)">([\s\S]*?)<\/form>/g;
    let em;
    while ((em = editRe.exec(html)) !== null) {
      const [, buyerId] = em;
      formBindings.buyerEdit.push(makeMockForm({ "data-buyer-id": buyerId }));
    }
  }

  let currentHtml = "";
  const appEl = {
    get innerHTML() {
      return currentHtml;
    },
    set innerHTML(val) {
      currentHtml = String(val);
      rebuildBoundFormsFromHtml(currentHtml);
    },
    addEventListener(type, fn) {
      if (!appListeners.has(type)) appListeners.set(type, []);
      appListeners.get(type).push(fn);
    },
    querySelector: () => null,
    dispatchClick(action, attrs = {}) {
      const allAttrs = { "data-action": action, ...attrs };
      const btn = {
        getAttribute(k) {
          return Object.prototype.hasOwnProperty.call(allAttrs, k) ? String(allAttrs[k]) : null;
        },
      };
      const ev = { target: { closest: (sel) => (sel === "[data-action]" ? btn : null) }, preventDefault() {} };
      for (const fn of appListeners.get("click") || []) fn(ev);
    },
  };

  globalThis.localStorage = localStorage;
  globalThis.sessionStorage = sessionStorage;
  globalThis.fetch = fetchImpl;
  globalThis.indexedDB = createIndexedDbMock(idbBacking);
  globalThis.URL = {
    createObjectURL: () => "blob:mock-preview",
    revokeObjectURL: () => {},
  };
  let onlineFlag = true;
  Object.defineProperty(globalThis, "navigator", {
    value: {
      get onLine() {
        return onlineFlag;
      },
      mediaDevices: {},
    },
    configurable: true,
    writable: true,
  });

  globalThis.document = {
    documentElement: { lang: "en" },
    getElementById(id) {
      if (id === "app") return appEl;
      return elementsById.get(id) || null;
    },
    querySelectorAll(sel) {
      if (sel === ".place-order-form") return formBindings.placeOrder;
      if (sel === ".buyer-edit-form") return formBindings.buyerEdit;
      return [];
    },
  };

  globalThis.window = {
    indexedDB: globalThis.indexedDB,
    location: { hash: initialHash },
    scrollTo() {},
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
  };

  importCounter += 1;
  await import(`../src/js/app.js?phase_b=${importCounter}`);
  await flush(18);

  return {
    appEl,
    getForms: () => formBindings,
    triggerHash(hash) {
      globalThis.window.location.hash = hash;
      for (const fn of winListeners.get("hashchange") || []) fn();
    },
    setOnline(val) {
      onlineFlag = Boolean(val);
      const evName = onlineFlag ? "online" : "offline";
      for (const fn of winListeners.get(evName) || []) fn();
    },
  };
}

test("P3-03: Role switch, direct farmer hashes, session expiry, and workspace change clear private farmer state", async () => {
  let currentSession = { workspace_id: "ws-farmer-1", role: "farmer", mode: "demo", expires_at: "2026-12-25T00:00:00Z" };
  const idb = new Map();

  const env = await bootInteractiveApp({
    idbBacking: idb,
    initialHash: "#voice",
    fetchImpl: async (url, init = {}) => {
      const method = (init.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") {
        if (!currentSession) return jsonResponse({ detail: "Expired" }, 401);
        return jsonResponse(currentSession);
      }
      if (url === "/api/sessions/demo/switch-role" && method === "POST") {
        const body = JSON.parse(init.body);
        currentSession = { ...currentSession, role: body.role };
        return jsonResponse(currentSession);
      }
      if (url === "/api/sessions/demo" && method === "POST") {
        currentSession = { workspace_id: "ws-farmer-2", role: "farmer", mode: "demo", expires_at: "2026-12-25T01:00:00Z" };
        return jsonResponse(currentSession, 201);
      }
      if (url === "/api/voice/stt-extract" && method === "POST") {
        return jsonResponse({
          stt_provider: "gnani",
          detected_language: "bn",
          transcript: "SECRET_FARMER_TRANSCRIPT_NADIA",
          draft: { flower_type: "marigold", total_kg: "90", district: "PRIVATE_DISTRICT_NADIA", min_acceptable_price_per_kg: "82.00" },
          missing_required_fields: [],
          ambiguity_flags: [],
        });
      }
      if (url === "/api/harvests" || url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  // 1. Farmer extracts voice transcript and saves an offline draft
  const clipBlob = new Blob(["RIFFmock"], { type: "audio/wav" });
  clipBlob.name = "clip.wav";
  env.getForms().voiceFile.triggerFile(clipBlob);
  await flush(16);
  assert.ok(env.appEl.innerHTML.includes("SECRET_FARMER_TRANSCRIPT_NADIA"));
  assert.ok(env.appEl.innerHTML.includes("PRIVATE_DISTRICT_NADIA"));

  env.appEl.dispatchClick("save-draft-offline");
  await flush(14);
  assert.equal(idb.size, 1);

  // 2. Switch farmer -> buyer
  env.appEl.dispatchClick("switch-role", { "data-role": "buyer" });
  await flush(18);
  assert.ok(!env.appEl.innerHTML.includes("SECRET_FARMER_TRANSCRIPT_NADIA"), "Transcript must be cleared in buyer mode");
  assert.ok(!env.appEl.innerHTML.includes("PRIVATE_DISTRICT_NADIA"), "Private district must be cleared in buyer mode");

  // 3. Direct hash navigation to farmer-only routes (#voice, #inspect, #audit, #home) must redirect to buyer
  for (const forbidden of ["#voice", "#inspect", "#audit", "#home"]) {
    env.triggerHash(forbidden);
    await flush(8);
    assert.ok(!env.appEl.innerHTML.includes("SECRET_FARMER_TRANSCRIPT_NADIA"));
    assert.ok(!env.appEl.innerHTML.includes('id="harvest-form"'), `Buyer must not render harvest form on ${forbidden}`);
    assert.ok(!env.appEl.innerHTML.includes('data-action="propose-recovery"'), `Buyer must not render recovery controls on ${forbidden}`);
  }

  // 4. Settings in buyer mode must not display farmer offline drafts
  env.triggerHash("#settings");
  await flush(8);
  assert.ok(!env.appEl.innerHTML.includes("PRIVATE_DISTRICT_NADIA"), "Buyer settings must not leak farmer drafts");
  assert.ok(!env.appEl.innerHTML.includes('data-action="submit-draft"'), "Buyer settings must not offer draft submission");

  // 5. Start a second workspace -> zero private fields or drafts from ws-farmer-1
  env.appEl.dispatchClick("start-demo-session");
  await flush(18);
  env.triggerHash("#settings");
  await flush(10);
  assert.ok(!env.appEl.innerHTML.includes("PRIVATE_DISTRICT_NADIA"), "Second workspace must not see ws-farmer-1 drafts");
});

test("P3-04: Second voice extraction with missing quantity/price clears previous values and uses a fresh UUID", async () => {
  let extractCount = 0;
  let createCalls = 0;

  const env = await bootInteractiveApp({
    initialHash: "#voice",
    fetchImpl: async (url, init = {}) => {
      const method = (init.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: "ws-p304", role: "farmer", mode: "demo" });
      if (url === "/api/harvests" && method === "GET") return jsonResponse([]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (url === "/api/voice/stt-extract" && method === "POST") {
        extractCount += 1;
        if (extractCount === 1) {
          return jsonResponse({
            stt_provider: "gnani",
            detected_language: "bn",
            transcript: "90 kg marigold 82 taka",
            draft: {
              flower_type: "marigold",
              total_kg: "90",
              storage_condition: "shaded",
              district: "Panskura",
              min_acceptable_price_per_kg: "82.00",
              fallback_net_per_kg: "15.00",
            },
            missing_required_fields: [],
            ambiguity_flags: [],
          });
        }
        // Second recording omits quantity and min price!
        return jsonResponse({
          stt_provider: "gnani",
          detected_language: "bn",
          transcript: "rose from Jalpaiguri",
          draft: {
            flower_type: "rose",
            total_kg: null,
            storage_condition: "ambient",
            district: "Jalpaiguri",
            min_acceptable_price_per_kg: null,
            fallback_net_per_kg: null,
          },
          missing_required_fields: ["total_kg", "min_acceptable_price_per_kg"],
          ambiguity_flags: [],
        });
      }
      if (url === "/api/harvests" && method === "POST") {
        createCalls += 1;
        return jsonResponse({ id: "lot-unexpected" }, 201);
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  // 1. First extraction populates 90 kg and 82.00
  const b1 = new Blob(["RIFFfirst"], { type: "audio/wav" });
  b1.name = "first.wav";
  env.getForms().voiceFile.triggerFile(b1);
  await flush(14);
  const firstUuidMatch = env.appEl.innerHTML.match(/Idempotency ID: <code[^>]*>([^<]+)<\/code>/);
  assert.ok(firstUuidMatch, "First extraction must display an idempotency UUID");
  const firstUuid = firstUuidMatch[1];
  assert.ok(env.appEl.innerHTML.includes('value="90"'));
  assert.ok(env.appEl.innerHTML.includes('value="82.00"'));

  // 2. Second extraction omits total_kg and min_acceptable_price_per_kg
  const b2 = new Blob(["RIFFsecond"], { type: "audio/wav" });
  b2.name = "second.wav";
  env.getForms().voiceFile.triggerFile(b2);
  await flush(14);
  const secondUuidMatch = env.appEl.innerHTML.match(/Idempotency ID: <code[^>]*>([^<]+)<\/code>/);
  assert.ok(secondUuidMatch, "Second extraction must display an idempotency UUID");
  const secondUuid = secondUuidMatch[1];
  assert.notEqual(secondUuid, firstUuid, "Second voice recording must receive a brand-new client_request_id");
  assert.ok(!env.appEl.innerHTML.includes('value="90"'), "Old quantity 90 must NOT survive second extraction");
  assert.ok(!env.appEl.innerHTML.includes('value="82.00"'), "Old min price 82.00 must NOT survive second extraction");
  assert.ok(env.appEl.innerHTML.includes('value="Jalpaiguri"'), "New district Jalpaiguri is applied");

  // 3. Attempting to submit the incomplete second draft must fail client validation (0 POSTs)
  env.getForms().harvest.submit();
  await flush(10);
  assert.equal(createCalls, 0, "Second incomplete voice draft must not submit using first recording's values");
});

test("P3-05: Unsent order quantity (7 kg) and 2nd buyer selection survive language & connectivity toggles", async () => {
  const wsId = "ws-p305";
  const lot1 = {
    id: "lot-1",
    workspace_id: wsId,
    flower_type: "marigold",
    total_kg: "100.000",
    available_kg: "100.000",
    district: "Panskura",
    version: 2,
  };
  const futureIso = new Date(Date.now() + 4 * 3600 * 1000).toISOString();
  const buyer1 = {
    id: "buyer-1",
    name: "First Hub",
    buyer_type: "standing_platform",
    flower_type: "marigold",
    price_per_kg: "45.00",
    max_capacity_kg: "80.000",
    remaining_capacity_kg: "60.000",
    deadline_at: futureIso,
    expires_at: futureIso,
    is_active: true,
    version: 1,
  };
  const buyer2 = {
    id: "buyer-2",
    name: "Second Hub",
    buyer_type: "standing_platform",
    flower_type: "marigold",
    price_per_kg: "52.00",
    max_capacity_kg: "50.000",
    remaining_capacity_kg: "30.000",
    deadline_at: futureIso,
    expires_at: futureIso,
    is_active: true,
    version: 3,
  };

  let submittedOrderPayload = null;

  const env = await bootInteractiveApp({
    initialHash: "#buyer",
    fetchImpl: async (url, init = {}) => {
      const method = (init.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "buyer", mode: "demo" });
      if (url === "/api/harvests") return jsonResponse([lot1]);
      if (url === "/api/buyers") return jsonResponse([buyer1, buyer2]);
      if (url === "/api/orders" && method === "GET") return jsonResponse([]);
      if (url === "/api/orders" && method === "POST") {
        submittedOrderPayload = JSON.parse(init.body);
        return jsonResponse({ id: "ord-1", ...submittedOrderPayload }, 201);
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  // 1. User enters 7 kg and selects buyer-2
  const orderForm = env.getForms().placeOrder[0];
  assert.ok(orderForm, "Order form must be rendered");
  orderForm.setField("quantity_kg", "7");
  orderForm.setField("buyer_id", "buyer-2", { optAttrs: { "data-buyer-version": "3" } });

  // 2. Toggle language EN -> BN -> EN and network offline -> online -> offline -> online
  env.appEl.dispatchClick("toggle-lang");
  env.setOnline(false);
  env.setOnline(true);
  env.appEl.dispatchClick("toggle-lang");
  env.setOnline(false);
  env.setOnline(true);
  await flush(10);

  // 3. Rendered DOM must STILL hold 7 kg and buyer-2 selected (never reset to 40)
  assert.ok(env.appEl.innerHTML.includes('name="quantity_kg"'), "Order form still mounted");
  assert.ok(env.appEl.innerHTML.includes('value="7"'), "Quantity 7 must survive language & connectivity rerenders");
  assert.ok(
    env.appEl.innerHTML.includes('<option value="buyer-2" data-buyer-version="3" selected>'),
    "Second buyer selection must survive rerenders"
  );

  // 4. Submit order -> verify exact preserved payload with buyer-2 ID and version 3
  env.getForms().placeOrder[0].submit();
  await flush(14);
  assert.ok(submittedOrderPayload, "Order POST must be sent");
  assert.equal(submittedOrderPayload.quantity_kg, "7");
  assert.equal(submittedOrderPayload.buyer_id, "buyer-2");
  assert.equal(submittedOrderPayload.expected_buyer_version, 3);
  assert.equal(submittedOrderPayload.expected_lot_version, 2);
});

test("P3-07: Two distinct offline drafts survive reload, stay workspace-isolated, and ambiguous failure replays exact payload + UUID", async () => {
  const sharedIdb = new Map();
  let currentWs = "ws-draft-1";
  let postCount = 0;
  const submittedPayloads = [];

  const fetchImpl = async (url, init = {}) => {
    const method = (init.method || "GET").toUpperCase();
    if (url === "/api/sessions/me") return jsonResponse({ workspace_id: currentWs, role: "farmer", mode: "demo" });
    if (url === "/api/harvests" && method === "GET") return jsonResponse([]);
    if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
    if (url === "/api/harvests" && method === "POST") {
      postCount += 1;
      const body = JSON.parse(init.body);
      submittedPayloads.push(body);
      if (postCount === 1) {
        // First submission suffers ambiguous network drop!
        throw new TypeError("Failed to fetch");
      }
      // Second submission (exact replay) succeeds idempotently!
      return jsonResponse({ id: "lot-idempotent-1", ...body, version: 1 }, 201);
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  };

  const env1 = await bootInteractiveApp({ fetchImpl, idbBacking: sharedIdb, initialHash: "#voice" });

  // 1. Save Draft #1 (50 kg Panskura)
  env1.getForms().harvest.setField("total_kg", "50");
  env1.getForms().harvest.setField("district", "Panskura");
  env1.getForms().harvest.setField("min_acceptable_price_per_kg", "40.00");
  env1.appEl.dispatchClick("save-draft-offline");
  await flush(14);

  // 2. Edit form into Draft #2 (75 kg Ranaghat) and save again -> must NOT overwrite Draft #1!
  env1.getForms().harvest.setField("total_kg", "75");
  env1.getForms().harvest.setField("district", "Ranaghat");
  env1.getForms().harvest.setField("min_acceptable_price_per_kg", "45.00");
  env1.appEl.dispatchClick("save-draft-offline");
  await flush(14);

  assert.equal(sharedIdb.size, 2, "Two distinct offline harvests must be stored under two distinct UUIDs");

  // 3. Reload under same workspace ws-draft-1 -> both drafts appear in Settings
  const envReload = await bootInteractiveApp({ fetchImpl, idbBacking: sharedIdb, initialHash: "#settings" });
  assert.ok(envReload.appEl.innerHTML.includes("Panskura"), "Draft #1 survives reload");
  assert.ok(envReload.appEl.innerHTML.includes("Ranaghat"), "Draft #2 survives reload");

  // 4. Boot under different workspace ws-draft-2 -> zero drafts from ws-draft-1 visible!
  currentWs = "ws-draft-2";
  const envWs2 = await bootInteractiveApp({ fetchImpl, idbBacking: sharedIdb, initialHash: "#settings" });
  assert.ok(!envWs2.appEl.innerHTML.includes("Panskura"), "ws-draft-2 must not see ws-draft-1 Draft #1");
  assert.ok(!envWs2.appEl.innerHTML.includes("Ranaghat"), "ws-draft-2 must not see ws-draft-1 Draft #2");

  // 5. Return to ws-draft-1, submit a new harvest that fails ambiguously on network drop
  currentWs = "ws-draft-1";
  const envAmbig = await bootInteractiveApp({ fetchImpl, idbBacking: sharedIdb, initialHash: "#voice" });
  envAmbig.getForms().harvest.setField("total_kg", "60");
  envAmbig.getForms().harvest.setField("district", "Kolaghat");
  envAmbig.getForms().harvest.setField("min_acceptable_price_per_kg", "42.00");
  envAmbig.getForms().harvest.submit();
  await flush(16);

  assert.equal(postCount, 1);
  const firstPayload = submittedPayloads[0];
  // Form is now locked in ambiguous state with "Retry Exact Submission"
  assert.ok(envAmbig.appEl.innerHTML.includes("Retry Exact Submission"));
  assert.ok(envAmbig.appEl.innerHTML.includes('name="district" type="text" required disabled'));

  // 6. Retry from Settings via retry-ambiguous-draft -> replays EXACT same payload and client_request_id!
  envAmbig.triggerHash("#settings");
  await flush(10);
  envAmbig.appEl.dispatchClick("retry-ambiguous-draft", { "data-draft-id": firstPayload.client_request_id });
  await flush(16);

  assert.equal(postCount, 2);
  assert.deepEqual(
    submittedPayloads[1],
    firstPayload,
    "Ambiguous failure replay must transmit the exact immutable submitted payload and UUID"
  );
});

test("P3-07 (Phase C): Save A -> edit and save A -> create B -> reload leaves exactly two distinct records", async () => {
  const sharedIdb = new Map();
  const wsId = "ws-p307-edit-cycle";

  const fetchImpl = async (url, init = {}) => {
    const method = (init.method || "GET").toUpperCase();
    if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo" });
    if (url === "/api/harvests" || url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  };

  const env = await bootInteractiveApp({ fetchImpl, idbBacking: sharedIdb, initialHash: "#voice" });

  // 1. Save Draft A (40 kg Panskura)
  env.getForms().harvest.setField("total_kg", "40");
  env.getForms().harvest.setField("district", "Panskura");
  env.getForms().harvest.setField("min_acceptable_price_per_kg", "38.00");
  env.appEl.dispatchClick("save-draft-offline");
  await flush(14);
  assert.equal(sharedIdb.size, 1);
  const [idA] = Array.from(sharedIdb.keys());

  // Form should have reset to a fresh blank working form with a new UUID
  const freshUuidAfterSaveA = env.appEl.innerHTML.match(/Idempotency ID: <code[^>]*>([^<]+)<\/code>/)?.[1];
  assert.ok(freshUuidAfterSaveA && freshUuidAfterSaveA !== idA, "Working form must get a fresh UUID after saving A");

  // 2. Open Draft A from Settings, edit it to 55 kg Kolaghat, and save A again
  env.triggerHash("#settings");
  await flush(10);
  env.appEl.dispatchClick("submit-draft", { "data-draft-id": idA });
  await flush(10);
  env.getForms().harvest.setField("total_kg", "55");
  env.getForms().harvest.setField("district", "Kolaghat");
  env.appEl.dispatchClick("save-draft-offline");
  await flush(14);

  assert.equal(sharedIdb.size, 1, "Editing and saving A must preserve A's existing UUID");
  assert.equal(sharedIdb.get(idA).total_kg, "55");
  assert.equal(sharedIdb.get(idA).district, "Kolaghat");

  // Working form MUST have rotated to a fresh UUID after saving edited A!
  const freshUuidAfterEditA = env.appEl.innerHTML.match(/Idempotency ID: <code[^>]*>([^<]+)<\/code>/)?.[1];
  assert.ok(freshUuidAfterEditA && freshUuidAfterEditA !== idA, "Working form must get a fresh UUID after editing A");

  // 3. Create Draft B (80 kg Ranaghat) directly in the new working form and save
  env.getForms().harvest.setField("total_kg", "80");
  env.getForms().harvest.setField("district", "Ranaghat");
  env.getForms().harvest.setField("min_acceptable_price_per_kg", "46.00");
  env.appEl.dispatchClick("save-draft-offline");
  await flush(14);

  assert.equal(sharedIdb.size, 2, "Creating B after editing A must produce exactly two distinct records");

  // 4. Reload app retaining IndexedDB -> both A (55 kg Kolaghat) and B (80 kg Ranaghat) remain distinct
  const reloaded = await bootInteractiveApp({ fetchImpl, idbBacking: sharedIdb, initialHash: "#settings" });
  assert.ok(reloaded.appEl.innerHTML.includes("Kolaghat"), "Edited Draft A survives reload");
  assert.ok(reloaded.appEl.innerHTML.includes("Ranaghat"), "New Draft B survives reload");
  assert.equal(sharedIdb.size, 2);
});
