/**
 * Phase A — Handler-Level Regression Tests for Recovery Persistence (P3-01, P3-09).
 *
 * Recreates full application state across simulated reloads while retaining
 * browser sessionStorage, including storage read/write failures.
 */

import assert from "node:assert/strict";
import test from "node:test";

function createStorageMock({ failWrite = false, failRead = false } = {}) {
  const map = new Map();
  return {
    _map: map,
    failWrite,
    failRead,
    getItem(k) {
      if (this.failRead) throw new DOMException("SecurityError", "SecurityError");
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      if (this.failWrite) throw new DOMException("QuotaExceededError", "QuotaExceededError");
      map.set(String(k), String(v));
    },
    removeItem(k) {
      if (this.failWrite) throw new DOMException("QuotaExceededError", "QuotaExceededError");
      map.delete(String(k));
    },
    clear() {
      map.clear();
    },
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

function makeLot(id, wsId) {
  return {
    id,
    workspace_id: wsId,
    client_request_id: `req-${id}`,
    flower_type: "marigold",
    total_kg: "100.000",
    available_kg: "40.000",
    reserved_kg: "0.000",
    confirmed_sold_kg: "0.000",
    pending_external_offer_kg: "0.000",
    storage_condition: "shaded",
    district: "Panskura",
    min_acceptable_price_per_kg: "35.00",
    fallback_net_per_kg: "10.00",
    freshness_risk: "lower_risk",
    version: 1,
  };
}

function makeProposal({
  id,
  wsId,
  lotId,
  status = "awaiting_farmer_approval",
  projected = "360.00",
  confirmed = "0.00",
  explanation = "PLAN_EXPLANATION",
}) {
  return {
    id,
    workspace_id: wsId,
    harvest_lot_id: lotId,
    trigger_reason: "order_cancelled",
    unallocated_kg: "100.000",
    status,
    allocations_json: [
      {
        buyer_id: "b1",
        buyer_name: "Ranaghat Hub",
        buyer_type: "standing_platform",
        revenue_classification: "projected_standing_unapproved",
        q_i: "10.000",
        p_i: "50.00",
        c_i: "2.00",
        F_i: "120.00",
        net_inr: "360.00",
      },
    ],
    total_net_inr: "1260.00",
    fallback_remaining_kg: "90.000",
    fallback_net_inr: "900.00",
    confirmed_revenue_inr: confirmed,
    projected_standing_net_inr: projected,
    unconfirmed_external_offer_net_inr: "0.00",
    explanation_en: explanation,
    explanation_bn: "পরিকল্পনার ব্যাখ্যা",
    explanation_hi: "योजना विवरण",
    expires_at: new Date(Date.now() + 15 * 60 * 1000).toISOString(),
    created_at: "2026-12-24T10:05:00Z",
    trace: { marker: `TRACE_${id}` },
  };
}

let bootCounter = 0;

/**
 * Boots a fresh `app.js` instance (simulating a full page reload) while retaining
 * the caller's `sessionStorage` and `localStorage`.
 */
async function bootApp({ fetchImpl, sessionStorage, localStorage = null }) {
  const ls = localStorage || createStorageMock();
  if (!ls.getItem("bloomreserve_prefs_v1")) {
    ls.setItem("bloomreserve_prefs_v1", JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true }));
  }
  const appListeners = new Map();
  const appEl = {
    innerHTML: "",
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
  globalThis.sessionStorage = sessionStorage;
  globalThis.fetch = fetchImpl;
  Object.defineProperty(globalThis, "navigator", {
    value: { onLine: true, mediaDevices: {} },
    configurable: true,
    writable: true,
  });
  globalThis.document = {
    documentElement: { lang: "en" },
    getElementById: (id) => (id === "app" ? appEl : null),
    querySelectorAll: () => [],
  };
  globalThis.window = {
    location: { hash: "#home" },
    scrollTo: () => {},
    addEventListener: () => {},
  };

  bootCounter += 1;
  await import(`../src/js/app.js?persist_reload=${bootCounter}`);
  await flush(16);
  return { appEl, sessionStorage, localStorage: ls };
}

function assertButtonDisabledOrAbsent(html, action, label) {
  const re = new RegExp(`<button[^>]*data-action="${action}"[^>]*>`, "g");
  for (const tag of html.match(re) || []) {
    assert.ok(/\bdisabled\b/.test(tag), `${label}: ${action} must be disabled (got: ${tag})`);
  }
}

test("P3-01: Failed recomputation -> delayed old GET -> reload leaves old proposal unavailable", async () => {
  const wsId = "ws-p301-reload";
  const lotA = makeLot("lot-a", wsId);
  const propOld = makeProposal({ id: "prop-old", wsId, lotId: "lot-a", explanation: "STALE_OLD_PLAN" });
  const ss = createStorageMock();

  let heldAuditGet = deferred();
  let failPropose = false;
  let oldGetCallsAfterReload = 0;
  let reloaded = false;

  const fetchImpl = async (url, opts = {}) => {
    const method = (opts.method || "GET").toUpperCase();
    if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
    if (url === "/api/harvests") return jsonResponse([lotA]);
    if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
    if (url === "/api/recovery/lot-a/propose" && method === "POST") {
      if (failPropose) return jsonResponse({ detail: "Recompute failed" }, 500);
      return jsonResponse(propOld, 201);
    }
    if (url === "/api/recovery/prop-old" && method === "GET") {
      if (reloaded) {
        oldGetCallsAfterReload += 1;
        return jsonResponse(propOld);
      }
      return heldAuditGet.promise;
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  };

  // 1. Propose prop-old (persisted in sessionStorage)
  const app1 = await bootApp({ fetchImpl, sessionStorage: ss });
  app1.appEl.dispatchClick("propose-recovery", { "data-lot-id": "lot-a" });
  await flush(14);
  assert.ok(app1.appEl.innerHTML.includes("STALE_OLD_PLAN"));

  // 2. Open audit (starts GET prop-old, held)
  app1.appEl.dispatchClick("open-audit", { "data-proposal-id": "prop-old" });
  await flush(6);

  // 3. Recompute fails -> persisted ref removed synchronously BEFORE POST, generation bumped
  failPropose = true;
  app1.appEl.dispatchClick("propose-recovery", { "data-lot-id": "lot-a" });
  await flush(12);

  // 4. Delayed old GET resolves after failed recompute -> ignored
  heldAuditGet.resolve(jsonResponse(propOld));
  await flush(12);
  assert.ok(!app1.appEl.innerHTML.includes("STALE_OLD_PLAN"));

  // 5. Simulate full page reload retaining browser sessionStorage -> prop-old MUST remain unavailable!
  reloaded = true;
  const app2 = await bootApp({ fetchImpl, sessionStorage: ss });
  assert.equal(oldGetCallsAfterReload, 0, "Reload must not fetch invalidated prop-old from sessionStorage");
  assert.ok(!app2.appEl.innerHTML.includes("STALE_OLD_PLAN"), "Old proposal must remain unavailable after reload");
  assert.ok(!app2.appEl.innerHTML.includes('data-proposal-id="prop-old"'));
});

for (const kind of ["approve", "reject"]) {
  const actionName = `${kind}-recovery`;
  const terminalStatus = kind === "approve" ? "approved_executed" : "rejected_by_farmer";

  test(`P3-09 (${kind}): Lost response -> failed GET -> reload -> pending GET preserves lock, 0 duplicate POSTs, 0 active earnings`, async () => {
    const wsId = `ws-p309-${kind}`;
    const lotA = makeLot("lot-a", wsId);
    const propPending = makeProposal({ id: "prop-m1", wsId, lotId: "lot-a", status: "awaiting_farmer_approval" });
    const propTerminal = makeProposal({
      id: "prop-m1",
      wsId,
      lotId: "lot-a",
      status: terminalStatus,
      confirmed: kind === "approve" ? "360.00" : "0.00",
      projected: "0.00",
      explanation: `TERMINAL_${kind.toUpperCase()}`,
    });
    const ss = createStorageMock();

    let mutationPosts = 0;
    let proposePosts = 0;
    let getPhase = "fail_503";

    const fetchImpl = async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
      if (url === "/api/harvests") return jsonResponse([lotA]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (url === "/api/recovery/lot-a/propose" && method === "POST") {
        proposePosts += 1;
        return jsonResponse(propPending, 201);
      }
      if (url === `/api/recovery/prop-m1/${kind}` && method === "POST") {
        mutationPosts += 1;
        throw new TypeError("Failed to fetch");
      }
      if (url === "/api/recovery/prop-m1" && method === "GET") {
        if (getPhase === "fail_503") return jsonResponse({ detail: "503" }, 503);
        if (getPhase === "pending") return jsonResponse(propPending);
        return jsonResponse(propTerminal);
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    };

    // 1. Propose and trigger approve/reject -> write-ahead marker persisted -> network drop -> failed GET (503)
    const app1 = await bootApp({ fetchImpl, sessionStorage: ss });
    app1.appEl.dispatchClick("propose-recovery", { "data-lot-id": "lot-a" });
    await flush(14);
    assert.equal(proposePosts, 1);

    app1.appEl.dispatchClick(actionName, { "data-proposal-id": "prop-m1" });
    await flush(16);
    assert.equal(mutationPosts, 1, "Exactly one decision POST");
    assert.ok(app1.appEl.innerHTML.includes("We couldn&#39;t confirm your decision. Please check the status again."));

    // 2. Simulate full page reload while retaining sessionStorage; server returns awaiting_farmer_approval
    getPhase = "pending";
    const app2 = await bootApp({ fetchImpl, sessionStorage: ss });
    assert.ok(
      app2.appEl.innerHTML.includes("We couldn&#39;t confirm your decision. Please check the status again."),
      "Reload must restore write-ahead marker guidance"
    );
    assert.ok(!app2.appEl.innerHTML.includes("₹360.00"), "Active earnings suppressed after reload + pending GET");
    assertButtonDisabledOrAbsent(app2.appEl.innerHTML, "approve-recovery", `${kind} after reload`);
    assertButtonDisabledOrAbsent(app2.appEl.innerHTML, "reject-recovery", `${kind} after reload`);
    assertButtonDisabledOrAbsent(app2.appEl.innerHTML, "propose-recovery", `${kind} after reload`);

    // 3. Attempt duplicate decision and recompute after reload -> MUST be blocked (0 additional POSTs)
    app2.appEl.dispatchClick(actionName, { "data-proposal-id": "prop-m1" });
    app2.appEl.dispatchClick("propose-recovery", { "data-lot-id": "lot-a" });
    await flush(10);
    assert.equal(mutationPosts, 1, "Zero second decision POST after reload");
    assert.equal(proposePosts, 1, "Zero recomputation POST while marker is unresolved");

    // 4. Test conservative lock when marker removal fails on terminal GET
    getPhase = "terminal";
    ss.failWrite = true;
    app2.appEl.dispatchClick("refresh-proposal", { "data-proposal-id": "prop-m1" });
    await flush(14);
    assert.ok(!app2.appEl.innerHTML.includes("₹360.00"), "Remains conservatively locked if marker removal fails");
    assertButtonDisabledOrAbsent(app2.appEl.innerHTML, "propose-recovery", `${kind} marker remove fail`);

    // 5. Storage recovers -> Check Status clears marker and shows committed terminal outcome
    ss.failWrite = false;
    app2.appEl.dispatchClick("refresh-proposal", { "data-proposal-id": "prop-m1" });
    await flush(14);
    assert.ok(app2.appEl.innerHTML.includes(`TERMINAL_${kind.toUpperCase()}`), "Terminal outcome displayed once marker clears");
    assert.equal(mutationPosts, 1, "Still exactly one mutation POST total");
  });
}

test("P3-09: Marker persistence failure aborts decision POST before sending", async () => {
  const wsId = "ws-p309-marker-fail";
  const lotA = makeLot("lot-a", wsId);
  const propPending = makeProposal({ id: "prop-mf", wsId, lotId: "lot-a" });
  const ss = createStorageMock();
  let approvePosts = 0;

  const fetchImpl = async (url, opts = {}) => {
    const method = (opts.method || "GET").toUpperCase();
    if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
    if (url === "/api/harvests") return jsonResponse([lotA]);
    if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
    if (url === "/api/recovery/lot-a/propose" && method === "POST") return jsonResponse(propPending, 201);
    if (url === "/api/recovery/prop-mf/approve" && method === "POST") {
      approvePosts += 1;
      return jsonResponse({ proposal: propPending });
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  };

  const app = await bootApp({ fetchImpl, sessionStorage: ss });
  app.appEl.dispatchClick("propose-recovery", { "data-lot-id": "lot-a" });
  await flush(14);

  // Storage write now fails -> write-ahead marker cannot be persisted -> MUST NOT send POST!
  ss.failWrite = true;
  app.appEl.dispatchClick("approve-recovery", { "data-proposal-id": "prop-mf" });
  await flush(12);
  assert.equal(approvePosts, 0, "Approve POST must not be sent when marker persistence fails");
  assert.ok(app.appEl.innerHTML.includes("Browser storage is unavailable"));
});
