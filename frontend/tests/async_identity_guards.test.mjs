/**
 * Phase B — Handler-Level Regression Tests for Asynchronous Identity Guards (P3-03, P3-04).
 */

import assert from "node:assert/strict";
import test from "node:test";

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

let bootSeq = 0;

async function bootVoiceApp({ fetchImpl, getUserMediaImpl, MediaRecorderCtor }) {
  const ls = createStorageMock();
  ls.setItem("bloomreserve_prefs_v1", JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true }));
  const ss = createStorageMock();
  const appListeners = new Map();
  const elementsById = new Map();
  let harvestForm = null;
  let voiceFile = null;

  function makeHarvestForm() {
    const fListeners = new Map();
    return {
      addEventListener(type, fn) {
        if (!fListeners.has(type)) fListeners.set(type, []);
        fListeners.get(type).push(fn);
      },
      setField(name, value) {
        for (const fn of fListeners.get("input") || []) fn({ target: { name, value } });
      },
      submit() {
        for (const fn of fListeners.get("submit") || []) fn({ preventDefault() {}, currentTarget: this });
      },
    };
  }

  let html = "";
  const appEl = {
    get innerHTML() {
      return html;
    },
    set innerHTML(val) {
      html = String(val);
      elementsById.clear();
      harvestForm = null;
      voiceFile = null;
      if (html.includes('id="harvest-form"')) {
        harvestForm = makeHarvestForm();
        elementsById.set("harvest-form", harvestForm);
      }
      if (html.includes('id="voice-file-input"')) {
        const listeners = [];
        voiceFile = {
          addEventListener: (t, fn) => t === "change" && listeners.push(fn),
          triggerFile: (file) => listeners.forEach((fn) => fn({ target: { files: [file] } })),
        };
        elementsById.set("voice-file-input", voiceFile);
      }
    },
    addEventListener(type, fn) {
      if (!appListeners.has(type)) appListeners.set(type, []);
      appListeners.get(type).push(fn);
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
  globalThis.fetch = fetchImpl;
  globalThis.MediaRecorder = MediaRecorderCtor;
  Object.defineProperty(globalThis, "navigator", {
    value: {
      onLine: true,
      mediaDevices: {
        getUserMedia: getUserMediaImpl,
      },
    },
    configurable: true,
    writable: true,
  });
  globalThis.document = {
    documentElement: { lang: "en" },
    getElementById: (id) => (id === "app" ? appEl : elementsById.get(id) || null),
    querySelectorAll: () => [],
  };
  globalThis.window = {
    location: { hash: "#voice" },
    scrollTo: () => {},
    addEventListener: () => {},
  };

  bootSeq += 1;
  await import(`../src/js/app.js?async_guard=${bootSeq}`);
  await flush(16);
  return { appEl, getHarvestForm: () => harvestForm, getVoiceFile: () => voiceFile };
}

test("P3-03: Farmer requests mic -> switches to buyer -> permission granted: 0 MediaRecorder starts, all tracks stopped, 0 uploads", async () => {
  let currentRole = "farmer";
  const permDeferred = deferred();
  let recorderConstructed = 0;
  let recorderStarted = 0;
  let voiceUploadCalls = 0;

  const track1 = { stopped: false, stop() { this.stopped = true; } };
  const track2 = { stopped: false, stop() { this.stopped = true; } };
  const mockStream = { getTracks: () => [track1, track2] };

  class SpyMediaRecorder {
    static isTypeSupported() {
      return true;
    }
    constructor() {
      recorderConstructed += 1;
      this.state = "inactive";
    }
    start() {
      recorderStarted += 1;
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
    }
  }

  const env = await bootVoiceApp({
    getUserMediaImpl: () => permDeferred.promise,
    MediaRecorderCtor: SpyMediaRecorder,
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") {
        return jsonResponse({ workspace_id: "ws-mic-race", role: currentRole, mode: "demo" });
      }
      if (url === "/api/sessions/demo/switch-role" && method === "POST") {
        const body = JSON.parse(opts.body);
        currentRole = body.role;
        return jsonResponse({ workspace_id: "ws-mic-race", role: currentRole, mode: "demo" });
      }
      if (url === "/api/voice/stt-extract") {
        voiceUploadCalls += 1;
        return jsonResponse({ transcript: "should not happen" });
      }
      if (url === "/api/harvests" || url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  // 1. Farmer requests microphone (getUserMedia is pending)
  env.appEl.dispatchClick("voice-start");
  await flush(6);

  // 2. Farmer switches to buyer BEFORE permission resolves
  env.appEl.dispatchClick("switch-role", { "data-role": "buyer" });
  await flush(14);
  assert.equal(currentRole, "buyer");

  // 3. Microphone permission resolves AFTER switch to buyer
  permDeferred.resolve(mockStream);
  await flush(14);

  assert.equal(recorderConstructed, 0, "MediaRecorder must NOT be constructed after role switch");
  assert.equal(recorderStarted, 0, "MediaRecorder.start() must NOT be called after role switch");
  assert.equal(track1.stopped, true, "Track 1 must be stopped immediately");
  assert.equal(track2.stopped, true, "Track 2 must be stopped immediately");
  assert.equal(voiceUploadCalls, 0, "Zero voice uploads may occur");
});

test("P3-04: Hold extraction for draft A -> create draft B (20 kg) -> release A (93 kg): B retains values and UUID through submission", async () => {
  const extractADeferred = deferred();
  let submittedPayload = null;

  const env = await bootVoiceApp({
    getUserMediaImpl: async () => ({ getTracks: () => [] }),
    MediaRecorderCtor: class { static isTypeSupported() { return true; } },
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") {
        return jsonResponse({ workspace_id: "ws-draft-race", role: "farmer", mode: "demo" });
      }
      if (url === "/api/harvests" && method === "GET") return jsonResponse([]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (url === "/api/voice/stt-extract" && method === "POST") {
        return extractADeferred.promise;
      }
      if (url === "/api/harvests" && method === "POST") {
        submittedPayload = JSON.parse(opts.body);
        return jsonResponse({ id: "lot-b-created", ...submittedPayload, version: 1 }, 201);
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  // 1. Start extraction for draft A (held)
  const blobA = new Blob(["RIFF-A"], { type: "audio/wav" });
  blobA.name = "draftA.wav";
  env.getVoiceFile().triggerFile(blobA);
  await flush(6);
  const uuidA = env.appEl.innerHTML.match(/Idempotency ID: <code[^>]*>([^<]+)<\/code>/)?.[1];
  assert.ok(uuidA, "Draft A must have an idempotency UUID");

  // 2. User creates draft B with 20 kg while extraction A is still in flight
  env.appEl.dispatchClick("new-harvest-form");
  await flush(6);
  const uuidB = env.appEl.innerHTML.match(/Idempotency ID: <code[^>]*>([^<]+)<\/code>/)?.[1];
  assert.ok(uuidB && uuidB !== uuidA, "Draft B must have a distinct UUID");

  env.getHarvestForm().setField("total_kg", "20");
  env.getHarvestForm().setField("district", "Ranaghat");
  env.getHarvestForm().setField("min_acceptable_price_per_kg", "50.00");

  // 3. Release extraction A containing 93 kg -> MUST be discarded!
  extractADeferred.resolve(
    jsonResponse({
      stt_provider: "gnani",
      detected_language: "bn",
      transcript: "93 kg marigold Panskura",
      draft: {
        flower_type: "marigold",
        total_kg: "93",
        storage_condition: "shaded",
        district: "Panskura",
        min_acceptable_price_per_kg: "75.00",
      },
      missing_required_fields: [],
      ambiguity_flags: [],
    })
  );
  await flush(14);

  assert.ok(!env.appEl.innerHTML.includes("93 kg marigold Panskura"), "Stale transcript A must be discarded");
  assert.ok(!env.appEl.innerHTML.includes('value="93"'), "Stale 93 kg from A must not overwrite B");

  // 4. Submit draft B -> verify payload has 20 kg, Ranaghat, 50.00, and uuidB
  env.getHarvestForm().submit();
  await flush(14);
  assert.ok(submittedPayload, "Draft B submission must succeed");
  assert.equal(submittedPayload.client_request_id, uuidB, "Submission must carry draft B's UUID");
  assert.equal(submittedPayload.total_kg, "20");
  assert.equal(submittedPayload.district, "Ranaghat");
  assert.equal(submittedPayload.min_acceptable_price_per_kg, "50.00");
});

test("P3-04 (Manual precedence): Hold 93 kg extraction -> manually submit 20 kg @ ₹24/kg -> lost response -> release 93 kg -> locked UI & retry keep 20 kg @ ₹24/kg + UUID", async () => {
  const extractDeferred = deferred();
  const idbBacking = new Map();
  let harvestPosts = 0;
  const postedPayloads = [];

  // Minimal IndexedDB mock for ambiguous submission persistence
  globalThis.indexedDB = {
    open() {
      const req = { result: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      queueMicrotask(() => {
        const db = {
          objectStoreNames: { contains: () => true },
          createObjectStore: () => {},
          close: () => {},
          transaction(_n, mode) {
            const tx = { oncomplete: null, onerror: null };
            const store = {
              put(rec) {
                idbBacking.set(rec.client_request_id, structuredClone(rec));
                queueMicrotask(() => tx.oncomplete && tx.oncomplete());
              },
              get(key) {
                const r = { result: idbBacking.has(key) ? structuredClone(idbBacking.get(key)) : undefined, onsuccess: null };
                queueMicrotask(() => {
                  if (r.onsuccess) r.onsuccess();
                  if (mode === "readwrite") queueMicrotask(() => tx.oncomplete && tx.oncomplete());
                });
                return r;
              },
              getAll() {
                const r = { result: Array.from(idbBacking.values()).map((v) => structuredClone(v)), onsuccess: null };
                queueMicrotask(() => r.onsuccess && r.onsuccess());
                return r;
              },
              delete(key) {
                idbBacking.delete(key);
              },
            };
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

  const env = await bootVoiceApp({
    getUserMediaImpl: async () => ({ getTracks: () => [] }),
    MediaRecorderCtor: class { static isTypeSupported() { return true; } },
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") {
        return jsonResponse({ workspace_id: "ws-manual-prec", role: "farmer", mode: "demo" });
      }
      if (url === "/api/harvests" && method === "GET") return jsonResponse([]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (url === "/api/voice/stt-extract" && method === "POST") {
        return extractDeferred.promise;
      }
      if (url === "/api/harvests" && method === "POST") {
        harvestPosts += 1;
        const body = JSON.parse(opts.body);
        postedPayloads.push(body);
        if (harvestPosts === 1) throw new TypeError("Failed to fetch");
        return jsonResponse({ id: "lot-manual-ok", ...body, version: 1 }, 201);
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });
  globalThis.window.indexedDB = globalThis.indexedDB;

  // 1. Start extraction (held with 93 kg)
  const blob = new Blob(["RIFF-93"], { type: "audio/wav" });
  blob.name = "held93.wav";
  env.getVoiceFile().triggerFile(blob);
  await flush(6);
  const originalUuid = env.appEl.innerHTML.match(/Idempotency ID: <code[^>]*>([^<]+)<\/code>/)?.[1];
  assert.ok(originalUuid);

  // 2. Farmer manually fills 20 kg at ₹24/kg on the same form and submits -> lost response!
  env.getHarvestForm().setField("total_kg", "20");
  env.getHarvestForm().setField("district", "Panskura");
  env.getHarvestForm().setField("min_acceptable_price_per_kg", "24");
  env.getHarvestForm().submit();
  await flush(16);

  assert.equal(harvestPosts, 1);
  assert.equal(postedPayloads[0].client_request_id, originalUuid);
  assert.equal(postedPayloads[0].total_kg, "20");
  assert.equal(postedPayloads[0].min_acceptable_price_per_kg, "24");
  assert.ok(env.appEl.innerHTML.includes("Retry Exact Submission"));

  // 3. Release delayed extraction containing 93 kg at ₹88/kg -> MUST be ignored!
  extractDeferred.resolve(
    jsonResponse({
      stt_provider: "gnani",
      detected_language: "bn",
      transcript: "93 kg marigold 88 taka",
      draft: {
        flower_type: "marigold",
        total_kg: "93",
        storage_condition: "shaded",
        district: "Howrah",
        min_acceptable_price_per_kg: "88.00",
      },
      missing_required_fields: [],
      ambiguity_flags: [],
    })
  );
  await flush(14);

  // 4. Locked UI must STILL display 20 kg at ₹24/kg (never 93 kg or ₹88)
  assert.ok(env.appEl.innerHTML.includes('value="20"'), "Locked UI must still display 20 kg");
  assert.ok(env.appEl.innerHTML.includes('value="24"'), "Locked UI must still display ₹24/kg");
  assert.ok(!env.appEl.innerHTML.includes('value="93"'), "Delayed 93 kg must not overwrite locked retry UI");
  assert.ok(!env.appEl.innerHTML.includes("93 kg marigold 88 taka"), "Delayed transcript must be discarded");

  // 5. Retry exact submission -> sends identical original payload and UUID
  env.getHarvestForm().submit();
  await flush(16);
  assert.equal(harvestPosts, 2);
  assert.deepEqual(postedPayloads[1], postedPayloads[0], "Retry must send identical original payload and UUID");
});

test("P3-04 (Cleanup): Clicking New Harvest immediately stops capture and resets recording indicator", async () => {
  let trackStopped = false;
  let recorderStopped = false;

  class ActiveMediaRecorder {
    static isTypeSupported() {
      return true;
    }
    constructor() {
      this.state = "inactive";
    }
    start() {
      this.state = "recording";
    }
    stop() {
      recorderStopped = true;
      this.state = "inactive";
    }
  }

  const env = await bootVoiceApp({
    getUserMediaImpl: async () => ({
      getTracks: () => [{ stop() { trackStopped = true; } }],
    }),
    MediaRecorderCtor: ActiveMediaRecorder,
    fetchImpl: async (url) => {
      if (url === "/api/sessions/me") {
        return jsonResponse({ workspace_id: "ws-rec-reset", role: "farmer", mode: "demo" });
      }
      if (url === "/api/harvests" || url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      throw new Error(`Unexpected fetch: ${url}`);
    },
  });

  // 1. Start recording -> recording indicator visible
  env.appEl.dispatchClick("voice-start");
  await flush(10);
  assert.ok(env.appEl.innerHTML.includes('data-action="voice-stop"'), "Recording indicator should be active");

  // 2. Click New Harvest -> immediately stops capture & resets recording indicator
  env.appEl.dispatchClick("new-harvest-form");
  await flush(6);
  assert.equal(trackStopped, true, "Active media track must be stopped immediately");
  assert.equal(recorderStopped, true, "Active MediaRecorder must be stopped immediately");
  assert.ok(!env.appEl.innerHTML.includes('data-action="voice-stop"'), "Recording indicator must reset immediately");
  assert.ok(env.appEl.innerHTML.includes('data-action="voice-start"'), "Tap to Record button restored immediately");
});
