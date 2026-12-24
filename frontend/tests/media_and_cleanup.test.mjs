/**
 * Phase B — Handler & Unit Regression Tests for Media Integrity (P3-08, P3-11, P3-12, P3-13).
 */

import assert from "node:assert/strict";
import test from "node:test";

import { compressImageToJpeg, ImageValidationError } from "../src/js/media.js";

function createStorageMock() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(String(k), String(v)),
    removeItem: (k) => map.delete(String(k)),
    clear: () => map.clear(),
  };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function flush(ticks = 16) {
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

function makeMockCanvas(blobSizeFn) {
  return {
    width: 0,
    height: 0,
    getContext: () => ({ fillStyle: "", fillRect() {}, drawImage() {} }),
    toBlob(cb, mime, quality) {
      const sz = typeof blobSizeFn === "function" ? blobSizeFn(this.width, this.height, quality) : 1200;
      cb(new Blob([new Uint8Array(sz)], { type: mime || "image/jpeg" }));
    },
  };
}

test("P3-12: Retains smaller valid JPEG, rejects 2000x50 panorama & invalid MIME, compresses oversized photos", async () => {
  const createdUrls = [];
  globalThis.URL = {
    createObjectURL: () => {
      const u = `blob:img-${createdUrls.length + 1}`;
      createdUrls.push(u);
      return u;
    },
    revokeObjectURL: () => {},
  };

  // 1. Small valid 950-byte JPEG while canvas produces 1800 bytes -> retain original 950 bytes!
  globalThis.createImageBitmap = async () => ({ width: 400, height: 300, close() {} });
  globalThis.document = { createElement: () => makeMockCanvas(() => 1800) };
  const smallJpeg = new Blob([new Uint8Array(950)], { type: "image/jpeg" });
  smallJpeg.name = "small.jpg";
  const resSmall = await compressImageToJpeg(smallJpeg);
  assert.equal(resSmall.retainedOriginal, true);
  assert.equal(resSmall.compressedBytes, 950, "Valid small JPEG must not grow from 950 to 1800 bytes");
  assert.equal(resSmall.width, 400);
  assert.equal(resSmall.height, 300);

  // 2. 2000x50 panorama -> rejected as unsuitable (never stretched to 1280x64!)
  globalThis.createImageBitmap = async () => ({ width: 2000, height: 50, close() {} });
  const pano = new Blob([new Uint8Array(2000)], { type: "image/jpeg" });
  pano.name = "pano.jpg";
  await assert.rejects(
    () => compressImageToJpeg(pano),
    (err) => err instanceof ImageValidationError && err.code === "invalid_dimensions"
  );

  // 3. Unsupported MIME type -> rejected before decoding
  const svg = new Blob(["<svg></svg>"], { type: "image/svg+xml" });
  svg.name = "bad.svg";
  await assert.rejects(
    () => compressImageToJpeg(svg),
    (err) => err instanceof ImageValidationError && err.code === "unsupported_type"
  );

  // 4. Oversized photo -> iteratively reduced until <= maxBytes
  globalThis.createImageBitmap = async () => ({ width: 2400, height: 1800, close() {} });
  globalThis.document = {
    createElement: () => makeMockCanvas((w, _h, q) => Math.round(w * 2000 * q)),
  };
  const big = new Blob([new Uint8Array(6 * 1024 * 1024)], { type: "image/jpeg" });
  big.name = "big.jpg";
  const resBig = await compressImageToJpeg(big, { maxBytes: 1_000_000 });
  assert.ok(resBig.compressedBytes <= 1_000_000, "Large photo compressed under limit");
  assert.ok(resBig.width >= 64 && resBig.height >= 64);
});

let bootCounter = 0;

async function bootApp({
  fetchImpl,
  initialHash = "#inspect",
  getUserMediaImpl,
  MediaRecorderCtor,
  createBitmapImpl,
  idbMock,
  localStorageMock = null,
}) {
  const ls = localStorageMock || createStorageMock();
  if (!ls.getItem("bloomreserve_prefs_v1")) {
    ls.setItem("bloomreserve_prefs_v1", JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true }));
  }
  const ss = createStorageMock();
  const appListeners = new Map();
  const elementsById = new Map();
  let cameraInput = null;
  let harvestForm = null;
  const revokedUrls = new Set();
  const renderedUrls = [];
  let urlSeq = 0;

  let html = "";
  const appEl = {
    get innerHTML() {
      return html;
    },
    set innerHTML(val) {
      html = String(val);
      // Assert NO revoked Blob URL is ever rendered in an <img>!
      const imgs = html.match(/<img[^>]*src="(blob:[^"]+)"/g) || [];
      for (const tag of imgs) {
        const u = tag.match(/src="(blob:[^"]+)"/)?.[1];
        if (u) {
          renderedUrls.push(u);
          assert.equal(revokedUrls.has(u), false, `Revoked Blob URL rendered in DOM: ${u}`);
        }
      }
      elementsById.clear();
      cameraInput = null;
      harvestForm = null;
      if (html.includes('id="inspect-camera-input"')) {
        const lsArr = [];
        cameraInput = {
          addEventListener: (t, fn) => t === "change" && lsArr.push(fn),
          pickFile: (file) => lsArr.forEach((fn) => fn({ target: { files: [file] } })),
        };
        elementsById.set("inspect-camera-input", cameraInput);
      }
      if (html.includes('id="harvest-form"')) {
        const fL = new Map();
        harvestForm = {
          addEventListener: (t, fn) => {
            if (!fL.has(t)) fL.set(t, []);
            fL.get(t).push(fn);
          },
          setField: (name, value) => (fL.get("input") || []).forEach((fn) => fn({ target: { name, value } })),
          submit: () => (fL.get("submit") || []).forEach((fn) => fn({ preventDefault() {}, currentTarget: harvestForm })),
        };
        elementsById.set("harvest-form", harvestForm);
      }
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
    dispatchChange(action, value) {
      const el = { value, checked: Boolean(value), getAttribute: (k) => (k === "data-action" ? action : null) };
      for (const fn of appListeners.get("change") || []) fn({ target: el });
    },
  };

  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.fetch = fetchImpl;
  globalThis.indexedDB = idbMock;
  globalThis.MediaRecorder = MediaRecorderCtor || class { static isTypeSupported() { return true; } };
  globalThis.createImageBitmap = createBitmapImpl || (async () => ({ width: 400, height: 300, close() {} }));
  globalThis.URL = {
    createObjectURL: () => `blob:preview-${++urlSeq}`,
    revokeObjectURL: (u) => revokedUrls.add(u),
  };
  Object.defineProperty(globalThis, "navigator", {
    value: {
      onLine: true,
      mediaDevices: { getUserMedia: getUserMediaImpl || (async () => ({ getTracks: () => [] })) },
    },
    configurable: true,
    writable: true,
  });
  globalThis.document = {
    documentElement: { lang: "en" },
    getElementById: (id) => (id === "app" ? appEl : elementsById.get(id) || null),
    querySelectorAll: () => [],
    createElement: () => makeMockCanvas(() => 1500),
  };
  globalThis.window = {
    indexedDB: idbMock,
    location: { hash: initialHash },
    scrollTo: () => {},
    addEventListener: () => {},
  };

  bootCounter += 1;
  await import(`../src/js/app.js?media_phase_b=${bootCounter}`);
  await flush(16);
  return { appEl, getCamera: () => cameraInput, getHarvestForm: () => harvestForm, revokedUrls };
}

test("P3-08: Image A then B with reversed decode leaves only B, never renders revoked URL, and lot change drops old inspection result", async () => {
  const wsId = "ws-p308";
  const lotA = { id: "lot-a", workspace_id: wsId, flower_type: "marigold", total_kg: "50.000", available_kg: "50.000", version: 1 };
  const lotB = { id: "lot-b", workspace_id: wsId, flower_type: "rose", total_kg: "30.000", available_kg: "30.000", version: 1 };

  const decodeA = deferred();
  const decodeB = deferred();
  const inspectDeferred = deferred();
  const submittedFilenames = [];

  const env = await bootApp({
    initialHash: "#inspect",
    createBitmapImpl: (file) => (file.name === "photoA.jpg" ? decodeA.promise : decodeB.promise),
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo" });
      if (url === "/api/harvests") return jsonResponse([lotA, lotB]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (url.includes("/inspect") && method === "POST") {
        submittedFilenames.push(opts.body.get("image")?.name || "unknown");
        return inspectDeferred.promise;
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  const fileA = new Blob([new Uint8Array(800)], { type: "image/jpeg" });
  fileA.name = "photoA.jpg";
  const fileB = new Blob([new Uint8Array(900)], { type: "image/jpeg" });
  fileB.name = "photoB.jpg";

  // 1. Pick A, then pick B before A decodes; resolve B first, then A last
  env.getCamera().pickFile(fileA);
  env.getCamera().pickFile(fileB);
  decodeB.resolve({ width: 500, height: 400, close() {} });
  await flush(10);
  decodeA.resolve({ width: 400, height: 300, close() {} });
  await flush(10);

  assert.ok(env.appEl.innerHTML.includes("photoB.jpg"), "Only image B remains");
  assert.ok(!env.appEl.innerHTML.includes("photoA.jpg"), "Obsolete image A must be discarded");
  assert.equal(env.revokedUrls.size, 1, "Obsolete image A preview URL must be revoked");

  // 2. Start inspection on lot-a, then switch to lot-b before response resolves
  env.appEl.dispatchClick("run-inspection");
  await flush(6);
  assert.deepEqual(submittedFilenames, ["photoB.jpg"]);

  env.appEl.dispatchChange("set-inspect-lot", "lot-b");
  await flush(6);
  assert.ok(!env.appEl.innerHTML.includes("photoB.jpg"), "Switching lot immediately clears image & rerenders");

  // 3. Delayed inspection result for lot-a arrives -> MUST NOT appear on lot-b!
  inspectDeferred.resolve(
    jsonResponse({
      observed_condition: "fresh",
      freshness_risk: "lower_risk",
      vision_gate1_is_flower: true,
      vision_gate2_clarity: "sufficient",
      visual_notes_en: "LOT_A_ONLY_RESULT",
      risk_summary_en: "Lower risk",
    })
  );
  await flush(12);
  assert.ok(!env.appEl.innerHTML.includes("LOT_A_ONLY_RESULT"), "Old lot-a result must never appear under lot-b");
});

test("P3-11: MediaRecorder constructor failure, start failure, and route departure stop all tracks with 0 uploads", async () => {
  for (const mode of ["ctor_fail", "start_fail", "route_leave"]) {
    const tracks = [{ stopped: false, stop() { this.stopped = true; } }];
    let uploadCount = 0;

    class TestRecorder {
      static isTypeSupported() { return true; }
      constructor() {
        if (mode === "ctor_fail") {
          const e = new Error("Unsupported codec");
          e.name = "NotSupportedError";
          throw e;
        }
        this.state = "inactive";
      }
      start() {
        if (mode === "start_fail") throw new Error("Encoder crash");
        this.state = "recording";
      }
      stop() {
        this.state = "inactive";
      }
    }

    const env = await bootApp({
      initialHash: "#voice",
      getUserMediaImpl: async () => ({ getTracks: () => tracks }),
      MediaRecorderCtor: TestRecorder,
      fetchImpl: async (url) => {
        if (url === "/api/sessions/me") return jsonResponse({ workspace_id: `ws-mic-${mode}`, role: "farmer", mode: "demo" });
        if (url === "/api/harvests" || url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
        if (url === "/api/voice/stt-extract") {
          uploadCount += 1;
          return jsonResponse({});
        }
        throw new Error(`Unexpected fetch: ${url}`);
      },
    });

    env.appEl.dispatchClick("voice-start");
    await flush(10);

    if (mode === "route_leave") {
      env.appEl.dispatchClick("nav", { "data-route": "home" });
      await flush(8);
    }

    assert.equal(tracks[0].stopped, true, `${mode}: all media tracks must be stopped`);
    assert.equal(uploadCount, 0, `${mode}: zero unintended uploads`);
    if (mode === "ctor_fail") {
      assert.ok(env.appEl.innerHTML.includes("does not support voice recording format"), "Distinguishes unsupported format");
    }
    if (mode === "start_fail") {
      assert.ok(env.appEl.innerHTML.includes("Could not start voice recording"), "Distinguishes encoder start failure");
    }
  }
});

test("P3-13: IndexedDB delete failure after HTTP 201 keeps harvest visibly registered with nonblocking warning and 0 duplicates", async () => {
  const wsId = "ws-p313-cleanup";
  const serverLots = [];
  let createPosts = 0;
  const leftoverDrafts = new Map();

  // IndexedDB mock where delete always fails with an error!
  const failingDeleteIdb = {
    open() {
      const req = { result: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      queueMicrotask(() => {
        const db = {
          objectStoreNames: { contains: () => true },
          createObjectStore: () => {},
          close: () => {},
          transaction(_n, mode) {
            const tx = { oncomplete: null, onerror: null, error: null };
            const store = {
              put(rec) {
                leftoverDrafts.set(rec.client_request_id, structuredClone(rec));
                queueMicrotask(() => tx.oncomplete && tx.oncomplete());
              },
              get(key) {
                const r = { result: leftoverDrafts.get(key), onsuccess: null, onerror: null };
                queueMicrotask(() => {
                  if (mode === "readwrite") {
                    tx.error = new Error("Simulated IndexedDB delete failure");
                    if (tx.onerror) tx.onerror();
                  } else if (r.onsuccess) {
                    r.onsuccess();
                  }
                });
                return r;
              },
              getAll() {
                const r = { result: Array.from(leftoverDrafts.values()), onsuccess: null };
                queueMicrotask(() => r.onsuccess && r.onsuccess());
                return r;
              },
              delete() {},
            };
            tx.objectStore = () => store;
            return tx;
          },
        };
        req.result = db;
        if (req.onsuccess) req.onsuccess();
      });
      return req;
    },
  };

  const env = await bootApp({
    initialHash: "#voice",
    idbMock: failingDeleteIdb,
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo" });
      if (url === "/api/harvests" && method === "GET") return jsonResponse(serverLots);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (url === "/api/harvests" && method === "POST") {
        createPosts += 1;
        const body = JSON.parse(opts.body);
        const created = { id: "lot-201-ok", workspace_id: wsId, ...body, available_kg: body.total_kg, version: 1 };
        serverLots.push(created);
        return jsonResponse(created, 201);
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  env.getHarvestForm().setField("total_kg", "60");
  env.getHarvestForm().setField("district", "Panskura");
  env.getHarvestForm().setField("min_acceptable_price_per_kg", "42.00");
  env.getHarvestForm().submit();
  await flush(18);

  assert.equal(createPosts, 1, "Exactly one harvest POST sent");
  assert.ok(env.appEl.innerHTML.includes("Harvest registered on server!"), "Confirmed server success remains visible");
  assert.ok(env.appEl.innerHTML.includes("local draft cleanup had an issue"), "Nonblocking local cleanup warning displayed");
  assert.ok(!env.appEl.innerHTML.includes('role="alert"'), "No false submission error alert after HTTP 201");
});

test("P3-13 (Persistent reconciliation): Save offline draft -> HTTP 201 -> IDB delete fails -> reload (online & 503 offline) hides confirmed draft with total POST = 1", async () => {
  const wsId = "ws-p313-reload";
  const sharedLs = createStorageMock();
  const idbBacking = new Map();
  let failDelete = true;
  let harvestsUnavailable = false;
  const serverLots = [];
  let createPosts = 0;

  const idbMock = {
    open() {
      const req = { result: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      queueMicrotask(() => {
        const db = {
          objectStoreNames: { contains: () => true },
          createObjectStore: () => {},
          close: () => {},
          transaction(_n, mode) {
            const tx = { oncomplete: null, onerror: null, error: null };
            const store = {
              put(rec) {
                idbBacking.set(rec.client_request_id, structuredClone(rec));
                queueMicrotask(() => tx.oncomplete && tx.oncomplete());
              },
              get(key) {
                const r = { result: idbBacking.get(key), onsuccess: null, onerror: null };
                queueMicrotask(() => {
                  if (mode === "readwrite" && failDelete) {
                    tx.error = new Error("Simulated IDB delete failure");
                    if (tx.onerror) tx.onerror();
                  } else {
                    if (r.onsuccess) r.onsuccess();
                    if (mode === "readwrite") queueMicrotask(() => tx.oncomplete && tx.oncomplete());
                  }
                });
                return r;
              },
              getAll() {
                const r = { result: Array.from(idbBacking.values()).map((v) => structuredClone(v)), onsuccess: null };
                queueMicrotask(() => r.onsuccess && r.onsuccess());
                return r;
              },
              delete(key) {
                if (!failDelete) idbBacking.delete(key);
              },
            };
            tx.objectStore = () => store;
            return tx;
          },
        };
        req.result = db;
        if (req.onsuccess) req.onsuccess();
      });
      return req;
    },
  };

  const fetchImpl = async (url, opts = {}) => {
    const method = (opts.method || "GET").toUpperCase();
    if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo" });
    if (url === "/api/harvests" && method === "GET") {
      if (harvestsUnavailable) return jsonResponse({ detail: "Service Unavailable" }, 503);
      return jsonResponse(serverLots);
    }
    if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
    if (url === "/api/harvests" && method === "POST") {
      createPosts += 1;
      const body = JSON.parse(opts.body);
      const created = { id: "lot-persisted-1", workspace_id: wsId, ...body, available_kg: body.total_kg, version: 1 };
      serverLots.push(created);
      return jsonResponse(created, 201);
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  };

  // 1. Save a real offline draft
  const app1 = await bootApp({ fetchImpl, initialHash: "#voice", idbMock, localStorageMock: sharedLs });
  app1.getHarvestForm().setField("total_kg", "45");
  app1.getHarvestForm().setField("district", "Kolaghat");
  app1.getHarvestForm().setField("min_acceptable_price_per_kg", "44.00");
  app1.appEl.dispatchClick("save-draft-offline");
  await flush(14);
  assert.equal(idbBacking.size, 1);
  const [draftUuid] = Array.from(idbBacking.keys());

  // 2. Open draft from Settings and submit -> HTTP 201, IDB delete fails!
  app1.appEl.dispatchClick("nav", { "data-route": "settings" });
  await flush(8);
  app1.appEl.dispatchClick("submit-draft", { "data-draft-id": draftUuid });
  await flush(8);
  app1.getHarvestForm().submit();
  await flush(18);
  assert.equal(createPosts, 1);
  assert.equal(idbBacking.size, 1, "Leftover draft still in IDB after failed delete");

  // 3. Reload app (online): confirmed harvest visible once, NO Submit/Retry for confirmed draft, POST count stays 1
  const appReloadOnline = await bootApp({ fetchImpl, initialHash: "#settings", idbMock, localStorageMock: sharedLs });
  assert.ok(!appReloadOnline.appEl.innerHTML.includes(`data-draft-id="${draftUuid}"`), "Confirmed draft hidden after reload");
  assert.ok(!appReloadOnline.appEl.innerHTML.includes('data-action="submit-draft"'));
  assert.ok(!appReloadOnline.appEl.innerHTML.includes('data-action="retry-ambiguous-draft"'));
  assert.equal(serverLots.length, 1);

  // 4. Reload app with harvest-list endpoint unavailable (503): locally confirmed draft STILL hidden!
  harvestsUnavailable = true;
  const appReloadOffline = await bootApp({ fetchImpl, initialHash: "#settings", idbMock, localStorageMock: sharedLs });
  assert.ok(!appReloadOffline.appEl.innerHTML.includes(`data-draft-id="${draftUuid}"`), "Confirmed draft hidden even when /api/harvests is 503");
  // Handler-level guard blocks spoofed submission
  appReloadOffline.appEl.dispatchClick("submit-draft", { "data-draft-id": draftUuid });
  appReloadOffline.appEl.dispatchClick("retry-ambiguous-draft", { "data-draft-id": draftUuid });
  await flush(10);
  assert.equal(createPosts, 1, "Total POST count remains 1");

  // 5. IDB deletion recovers on next reload -> leftover draft deleted AND confirmation record cleaned up
  failDelete = false;
  harvestsUnavailable = false;
  await bootApp({ fetchImpl, initialHash: "#settings", idbMock, localStorageMock: sharedLs });
  assert.equal(idbBacking.size, 0, "Leftover confirmed draft deleted once IDB recovers");
});

test("P3-13 (Safe draft replay): HTTP 201 -> confirm write fails -> IDB delete fails -> reload 503 locks replay, failed intent write sends 0 POSTs, unsent draft stays usable", async () => {
  const wsId = "ws-p313-safe-replay";
  const lsMap = new Map();
  let failConfirmWrite = false;
  let failIntentWrite = false;
  const sharedLs = {
    getItem: (k) => (lsMap.has(k) ? lsMap.get(k) : null),
    setItem(k, v) {
      if (failConfirmWrite && k === "bloomreserve_draft_confirmations_v1") {
        throw new DOMException("QuotaExceededError", "QuotaExceededError");
      }
      if (failIntentWrite && k === "bloomreserve_draft_intents_v1") {
        throw new DOMException("QuotaExceededError", "QuotaExceededError");
      }
      lsMap.set(String(k), String(v));
    },
    removeItem: (k) => lsMap.delete(String(k)),
    clear: () => lsMap.clear(),
  };

  const idbBacking = new Map();
  let failDelete = true;
  let harvestsStatus = 200;
  const serverLots = [];
  let createPosts = 0;

  const idbMock = {
    open() {
      const req = { result: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      queueMicrotask(() => {
        const db = {
          objectStoreNames: { contains: () => true },
          createObjectStore: () => {},
          close: () => {},
          transaction(_n, mode) {
            const tx = { oncomplete: null, onerror: null, error: null };
            const store = {
              put(rec) {
                idbBacking.set(rec.client_request_id, structuredClone(rec));
                queueMicrotask(() => tx.oncomplete && tx.oncomplete());
              },
              get(key) {
                const r = { result: idbBacking.get(key), onsuccess: null, onerror: null };
                queueMicrotask(() => {
                  if (mode === "readwrite" && failDelete) {
                    tx.error = new Error("Simulated IDB delete failure");
                    if (tx.onerror) tx.onerror();
                  } else {
                    if (r.onsuccess) r.onsuccess();
                    if (mode === "readwrite") queueMicrotask(() => tx.oncomplete && tx.oncomplete());
                  }
                });
                return r;
              },
              getAll() {
                const r = { result: Array.from(idbBacking.values()).map((v) => structuredClone(v)), onsuccess: null };
                queueMicrotask(() => r.onsuccess && r.onsuccess());
                return r;
              },
              delete(key) {
                if (!failDelete) idbBacking.delete(key);
              },
            };
            tx.objectStore = () => store;
            return tx;
          },
        };
        req.result = db;
        if (req.onsuccess) req.onsuccess();
      });
      return req;
    },
  };

  const fetchImpl = async (url, opts = {}) => {
    const method = (opts.method || "GET").toUpperCase();
    if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo" });
    if (url === "/api/harvests" && method === "GET") {
      if (harvestsStatus !== 200) return jsonResponse({ detail: "Unavailable" }, harvestsStatus);
      return jsonResponse(serverLots);
    }
    if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
    if (url === "/api/harvests" && method === "POST") {
      createPosts += 1;
      const body = JSON.parse(opts.body);
      const created = { id: `lot-${createPosts}`, workspace_id: wsId, ...body, available_kg: body.total_kg, version: 1 };
      serverLots.push(created);
      return jsonResponse(created, 201);
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  };

  // 1. Failed intent persistence produces ZERO POSTs
  const app0 = await bootApp({ fetchImpl, initialHash: "#voice", idbMock, localStorageMock: sharedLs });
  failIntentWrite = true;
  app0.getHarvestForm().setField("total_kg", "30");
  app0.getHarvestForm().setField("district", "Nadia");
  app0.getHarvestForm().setField("min_acceptable_price_per_kg", "40.00");
  app0.getHarvestForm().submit();
  await flush(14);
  assert.equal(createPosts, 0, "Failed intent persistence must produce 0 POSTs");
  failIntentWrite = false;

  // 2. Save Draft 1 (will be submitted) AND Draft 2 (genuinely unsent)
  app0.appEl.dispatchClick("save-draft-offline");
  await flush(14);
  app0.getHarvestForm().setField("total_kg", "55");
  app0.getHarvestForm().setField("district", "Hooghly");
  app0.getHarvestForm().setField("min_acceptable_price_per_kg", "45.00");
  app0.appEl.dispatchClick("save-draft-offline");
  await flush(14);
  assert.equal(idbBacking.size, 2);
  const [draft1Id, draft2Id] = Array.from(idbBacking.keys());

  // 3. Submit Draft 1: HTTP 201 succeeds, confirmation write fails, IDB delete fails!
  failConfirmWrite = true;
  app0.appEl.dispatchClick("nav", { "data-route": "settings" });
  await flush(8);
  app0.appEl.dispatchClick("submit-draft", { "data-draft-id": draft1Id });
  await flush(8);
  app0.getHarvestForm().submit();
  await flush(16);
  assert.equal(createPosts, 1);

  // 4. Reload while /api/harvests returns 503 -> Draft 1 locked (Check submission status only), Draft 2 still usable!
  harvestsStatus = 503;
  const appReload = await bootApp({ fetchImpl, initialHash: "#settings", idbMock, localStorageMock: sharedLs });
  assert.ok(
    appReload.appEl.innerHTML.includes(`data-action="check-draft-status" data-draft-id="${draft1Id}"`),
    "Unreconciled Draft 1 shows Check submission status when server is 503"
  );
  assert.ok(
    !appReload.appEl.innerHTML.includes(`data-action="submit-draft" data-draft-id="${draft1Id}"`),
    "Submit unavailable for unreconciled Draft 1"
  );
  assert.ok(
    !appReload.appEl.innerHTML.includes(`data-action="retry-ambiguous-draft" data-draft-id="${draft1Id}"`),
    "Retry unavailable for unreconciled Draft 1 while server is 503"
  );
  assert.ok(
    appReload.appEl.innerHTML.includes(`data-action="submit-draft" data-draft-id="${draft2Id}"`),
    "Genuinely unsent Draft 2 remains usable"
  );

  // Spoofed retry on Draft 1 must send 0 additional POSTs
  appReload.appEl.dispatchClick("retry-ambiguous-draft", { "data-draft-id": draft1Id });
  await flush(10);
  assert.equal(createPosts, 1, "Total POST count remains 1");

  // 5. Server recovers -> Check submission status reconciles Draft 1 against server list and hides it!
  harvestsStatus = 200;
  failDelete = false;
  appReload.appEl.dispatchClick("check-draft-status", { "data-draft-id": draft1Id });
  await flush(16);
  assert.ok(!appReload.appEl.innerHTML.includes(draft1Id), "Reconciled Draft 1 hidden & cleaned up");
  assert.equal(createPosts, 1, "Zero duplicate POST after reconciliation");
});
