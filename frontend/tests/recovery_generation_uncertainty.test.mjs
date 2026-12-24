/**
 * Phase A4 — Handler-Level Regression Tests for Generation-Based Invalidation
 * and Persistent Mutation Uncertainty (Correction 01.3).
 *
 * Exercises the actual application handlers in `frontend/src/js/app.js`
 * alongside the real DOM renderers (`home.js`, `explainability.js`),
 * recovery selectors (`recovery.js`), and entity FSM (`recovery_state.js`).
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

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function flush(ticks = 14) {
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

function makeLot(id, wsId, flower = "marigold") {
  return {
    id,
    workspace_id: wsId,
    client_request_id: `req-${id}`,
    flower_type: flower,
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
    created_at: "2026-12-24T10:00:00Z",
    updated_at: "2026-12-24T10:00:00Z",
  };
}

function makeProposal({
  id,
  wsId,
  lotId,
  status = "awaiting_farmer_approval",
  expiresAt = new Date(Date.now() + 15 * 60 * 1000).toISOString(),
  confirmed = "0.00",
  projected = "360.00",
  explanation = "Plan explanation",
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
    expires_at: expiresAt,
    created_at: "2026-12-24T10:05:00Z",
    trace: { marker: `TRACE_${id}` },
  };
}

let importCounter = 0;

async function bootAppWithFetch(fetchImpl) {
  const localStorage = createStorageMock();
  localStorage.setItem(
    "bloomreserve_prefs_v1",
    JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true })
  );
  const sessionStorage = createStorageMock();
  const listeners = new Map();
  const appListeners = new Map();
  const hashListeners = [];

  const appEl = {
    innerHTML: "",
    addEventListener(type, fn) {
      if (!appListeners.has(type)) appListeners.set(type, []);
      appListeners.get(type).push(fn);
    },
    dispatchClick(action, dataset = {}) {
      const attrs = {
        "data-action": action,
      };
      for (const [k, v] of Object.entries(dataset)) {
        const kebab = k.replace(/[A-Z]/g, (m) => `-${m.toLowerCase()}`);
        attrs[`data-${kebab}`] = v;
      }
      const targetEl = {
        dataset: { action, ...dataset },
        disabled: false,
        getAttribute(name) {
          return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null;
        },
        closest(sel) {
          if (sel === "[data-action]") return this;
          return null;
        },
      };
      for (const fn of [...(appListeners.get("click") || []), ...(listeners.get("click") || [])]) {
        fn({ target: targetEl, preventDefault() {} });
      }
    },
    dispatchChange(action, value) {
      const el = {
        value,
        checked: Boolean(value),
        getAttribute(name) {
          return name === "data-action" ? action : null;
        },
      };
      for (const fn of appListeners.get("change") || []) {
        fn({ target: el });
      }
    },
  };

  globalThis.localStorage = localStorage;
  globalThis.sessionStorage = sessionStorage;
  globalThis.fetch = fetchImpl;
  Object.defineProperty(globalThis, "navigator", {
    value: { onLine: true, mediaDevices: {} },
    configurable: true,
    writable: true,
  });
  globalThis.URL = {
    createObjectURL: () => "blob:mock-audio",
    revokeObjectURL: () => {},
  };
  globalThis.Audio = class MockAudio {
    constructor(src) {
      this.src = src;
    }
    play() {
      return Promise.resolve();
    }
    pause() {}
  };
  globalThis.document = {
    documentElement: { lang: "en" },
    getElementById(id) {
      if (id === "app") return appEl;
      return null;
    },
    querySelectorAll() {
      return [];
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
  };
  globalThis.window = {
    location: { hash: "#home" },
    scrollTo() {},
    addEventListener(type, fn) {
      if (type === "hashchange") hashListeners.push(fn);
    },
  };

  importCounter += 1;
  await import(`../src/js/app.js?gen_uncert=${importCounter}`);
  for (const fn of listeners.get("DOMContentLoaded") || []) {
    fn();
  }
  await flush(16);
  return { appEl, localStorage, sessionStorage };
}

function assertActionDisabledOrAbsent(html, action, label) {
  const re = new RegExp(`<button[^>]*data-action="${action}"[^>]*>`, "g");
  const matches = html.match(re) || [];
  for (const tag of matches) {
    assert.ok(
      /\bdisabled\b/.test(tag),
      `${label}: ${action} button must be disabled while uncertain (got: ${tag})`
    );
  }
}

function assertNoActiveFinancials(html, label = "") {
  assert.ok(
    !html.includes("₹360.00"),
    `${label}: must not render active projected earnings ₹360.00 while uncertain`
  );
  assert.ok(
    !html.includes("Ranaghat Hub"),
    `${label}: must not render active allocation rows while uncertain`
  );
  assert.ok(
    !html.includes("Plan explanation"),
    `${label}: must not render outdated explanation while uncertain`
  );
  assertActionDisabledOrAbsent(html, "approve-recovery", label);
  assertActionDisabledOrAbsent(html, "reject-recovery", label);
  assertActionDisabledOrAbsent(html, "propose-recovery", label);
}

test("A4.1: Old audit GET arriving during recomputation is ignored and never restores old proposal", async () => {
  const wsId = "ws-a4-1";
  const lotA = makeLot("lot-a", wsId);
  const propOld = makeProposal({ id: "prop-old", wsId, lotId: "lot-a", projected: "360.00" });
  const propNew = makeProposal({ id: "prop-new", wsId, lotId: "lot-a", projected: "520.00", explanation: "Fresh plan" });

  let auditGetDeferred = null;
  let proposeDeferred = null;
  let getCount = 0;

  const { appEl } = await bootAppWithFetch(async (url, opts = {}) => {
    const method = (opts.method || "GET").toUpperCase();
    if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
    if (url === "/api/harvests") return jsonResponse([lotA]);
    if (url === "/api/buyers") return jsonResponse([]);
    if (url === "/api/orders") return jsonResponse([]);
    if (url === "/api/recovery/lot-a/propose" && method === "POST") {
      if (!proposeDeferred) {
        return jsonResponse(propOld, 201);
      }
      return proposeDeferred.promise;
    }
    if (url === "/api/recovery/prop-old" && method === "GET") {
      getCount += 1;
      if (auditGetDeferred) return auditGetDeferred.promise;
      return jsonResponse(propOld);
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  });

  // 1. Generate prop-old on lot-a
  appEl.dispatchClick("propose-recovery", { lotId: "lot-a" });
  await flush(16);
  assert.ok(appEl.innerHTML.includes('data-proposal-id="prop-old"'));

  // 2. Open audit for prop-old (starts GET /api/recovery/prop-old), hold response
  auditGetDeferred = deferred();
  appEl.dispatchClick("open-audit", { proposalId: "prop-old", lotId: "lot-a" });
  await flush(6);
  assert.equal(getCount, 1);

  // 3. Start recomputation while old audit GET is still in flight
  proposeDeferred = deferred();
  appEl.dispatchClick("propose-recovery", { lotId: "lot-a" });
  await flush(6);

  // 4. Old audit GET resolves during recomputation -> MUST be ignored by generation guard
  auditGetDeferred.resolve(jsonResponse(propOld));
  await flush(12);

  assert.ok(!appEl.innerHTML.includes('data-proposal-id="prop-old"'), "Old GET during recompute must not restore prop-old");
  assert.ok(!appEl.innerHTML.includes('data-action="approve-recovery"'), "No stale approval control during recompute");

  // 5. Recomputation completes with prop-new
  proposeDeferred.resolve(jsonResponse(propNew, 201));
  await flush(14);
  assert.ok(appEl.innerHTML.includes('data-proposal-id="prop-new"'));
  assert.ok(appEl.innerHTML.includes("Fresh plan"));
});

test("A4.2: Old audit GET arriving after recomputation fails is ignored and cannot recreate invalidated ref", async () => {
  const wsId = "ws-a4-2";
  const lotA = makeLot("lot-a", wsId);
  const propOld = makeProposal({ id: "prop-old", wsId, lotId: "lot-a" });

  let auditGetDeferred = null;
  let failPropose = false;
  let approveCalls = 0;

  const { appEl } = await bootAppWithFetch(async (url, opts = {}) => {
    const method = (opts.method || "GET").toUpperCase();
    if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
    if (url === "/api/harvests") return jsonResponse([lotA]);
    if (url === "/api/buyers") return jsonResponse([]);
    if (url === "/api/orders") return jsonResponse([]);
    if (url === "/api/recovery/lot-a/propose" && method === "POST") {
      if (failPropose) return jsonResponse({ detail: "Optimizer failed" }, 500);
      return jsonResponse(propOld, 201);
    }
    if (url === "/api/recovery/prop-old" && method === "GET") {
      return auditGetDeferred.promise;
    }
    if (url.endsWith("/approve") && method === "POST") {
      approveCalls += 1;
      return jsonResponse({ proposal: propOld });
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  });

  // 1. Propose prop-old
  appEl.dispatchClick("propose-recovery", { lotId: "lot-a" });
  await flush(14);
  assert.ok(appEl.innerHTML.includes('data-proposal-id="prop-old"'));

  // 2. Start audit GET and hold it
  auditGetDeferred = deferred();
  appEl.dispatchClick("open-audit", { proposalId: "prop-old", lotId: "lot-a" });
  await flush(6);

  // 3. Recompute fails -> lot generation incremented and ref invalidated
  failPropose = true;
  appEl.dispatchClick("propose-recovery", { lotId: "lot-a" });
  await flush(12);

  // 4. Old audit GET resolves AFTER failed recompute -> must NOT recreate prop-old
  auditGetDeferred.resolve(jsonResponse(propOld));
  await flush(14);

  assert.ok(!appEl.innerHTML.includes('data-proposal-id="prop-old"'), "Old GET must not recreate invalidated ref");
  assert.ok(!appEl.innerHTML.includes('data-action="approve-recovery"'), "Zero stale approve buttons");

  // Even a direct spoofed approve click must do nothing
  appEl.dispatchClick("approve-recovery", { proposalId: "prop-old", lotId: "lot-a" });
  await flush(10);
  assert.equal(approveCalls, 0, "Spoofed approve on invalidated proposal must send 0 POSTs");
});

for (const mode of ["approve", "reject"]) {
  const actionName = mode === "approve" ? "approve-recovery" : "reject-recovery";
  const endpointSuffix = mode === "approve" ? "/approve" : "/reject";
  const terminalStatus = mode === "approve" ? "approved_executed" : "rejected_by_farmer";
  const terminalConfirmed = mode === "approve" ? "360.00" : "0.00";

  test(`A4.3/4 (${mode}): Lost ${mode} response -> held GET -> 503 -> pending GET -> terminal GET`, async () => {
    const wsId = `ws-a4-${mode}`;
    const lotA = makeLot("lot-a", wsId);
    const propPending = makeProposal({ id: "prop-u1", wsId, lotId: "lot-a", status: "awaiting_farmer_approval" });
    const propTerminal = makeProposal({
      id: "prop-u1",
      wsId,
      lotId: "lot-a",
      status: terminalStatus,
      confirmed: terminalConfirmed,
      projected: "0.00",
      explanation: `Final ${terminalStatus}`,
    });

    let mutationPosts = 0;
    let proposePosts = 0;
    let getStep = 0;
    let heldGet = deferred();

    const { appEl } = await bootAppWithFetch(async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
      if (url === "/api/harvests") return jsonResponse([lotA]);
      if (url === "/api/buyers") return jsonResponse([]);
      if (url === "/api/orders") return jsonResponse([]);
      if (url === "/api/recovery/lot-a/propose" && method === "POST") {
        proposePosts += 1;
        return jsonResponse(propPending, 201);
      }
      if (url === `/api/recovery/prop-u1${endpointSuffix}` && method === "POST") {
        mutationPosts += 1;
        // Simulate lost network response (ambiguous failure)
        throw new TypeError("Failed to fetch");
      }
      if (url === "/api/recovery/prop-u1" && method === "GET") {
        getStep += 1;
        if (getStep === 1) return heldGet.promise; // Automatic reconciliation GET held
        if (getStep === 2) return jsonResponse({ detail: "Service Unavailable" }, 503);
        if (getStep === 3) return jsonResponse(propPending); // Still awaiting_farmer_approval
        return jsonResponse(propTerminal); // Authoritative terminal outcome
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    // Setup proposal
    appEl.dispatchClick("propose-recovery", { lotId: "lot-a" });
    await flush(14);
    assert.equal(proposePosts, 1);

    // 1. Trigger approve/reject -> network error -> decisionUnresolved = true, auto GET #1 starts (held)
    appEl.dispatchClick(actionName, { proposalId: "prop-u1", lotId: "lot-a" });
    await flush(10);
    assert.equal(mutationPosts, 1, "Exactly one mutation POST");
    assert.equal(getStep, 1, "Auto reconciliation GET started");
    // Even while FSM phase is "reconciling", active financials MUST be suppressed!
    assertNoActiveFinancials(appEl.innerHTML, `${mode} during held GET`);

    // 2. Held GET #1 fails with 503
    heldGet.resolve(jsonResponse({ detail: "Service Unavailable" }, 503));
    await flush(12);
    assertNoActiveFinancials(appEl.innerHTML, `${mode} after 503`);
    assert.ok(appEl.innerHTML.includes('data-action="refresh-proposal"'), "Read-only Check Status must be available");

    // 3. Click Check Status -> GET #2 fails with 503 -> stays unresolved
    appEl.dispatchClick("refresh-proposal", { proposalId: "prop-u1", lotId: "lot-a" });
    await flush(12);
    assert.equal(getStep, 2);
    assertNoActiveFinancials(appEl.innerHTML, `${mode} after manual 503`);

    // 4. Click Check Status -> GET #3 returns awaiting_farmer_approval -> MUST STAY UNRESOLVED!
    appEl.dispatchClick("refresh-proposal", { proposalId: "prop-u1", lotId: "lot-a" });
    await flush(12);
    assert.equal(getStep, 3);
    assertNoActiveFinancials(appEl.innerHTML, `${mode} after pending GET`);
    assert.ok(appEl.innerHTML.includes('data-action="refresh-proposal"'), "Check Status remains available while uncertain");

    // 5. Attempted recomputation and duplicate mutation during uncertainty -> MUST BE BLOCKED
    appEl.dispatchClick("propose-recovery", { lotId: "lot-a" });
    appEl.dispatchClick(actionName, { proposalId: "prop-u1", lotId: "lot-a" });
    await flush(10);
    assert.equal(proposePosts, 1, "Recomputation must be blocked while decision is unresolved");
    assert.equal(mutationPosts, 1, "Never repeat an unresolved mutation");

    // 6. Click Check Status -> GET #4 returns terminal outcome -> clears uncertainty
    appEl.dispatchClick("refresh-proposal", { proposalId: "prop-u1", lotId: "lot-a" });
    await flush(14);
    assert.equal(getStep, 4);
    assert.equal(mutationPosts, 1, "Still exactly one mutation POST total");
    assert.ok(appEl.innerHTML.includes(`Final ${terminalStatus}`), "Committed terminal outcome is shown");
    assert.ok(!appEl.innerHTML.includes('data-action="approve-recovery"'), "No approve button on terminal proposal");
    assert.ok(!appEl.innerHTML.includes('data-action="reject-recovery"'), "No reject button on terminal proposal");
  });
}

test("A4.5/6: Navigation (A -> B -> A, open-audit) and language toggle (EN <-> BN) during uncertainty preserve lock and guidance", async () => {
  const wsId = "ws-a4-nav";
  const lotA = makeLot("lot-a", wsId, "marigold");
  const lotB = makeLot("lot-b", wsId, "rose");
  const propA = makeProposal({ id: "prop-a", wsId, lotId: "lot-a", status: "awaiting_farmer_approval" });

  let approvePosts = 0;
  let proposePosts = 0;

  const { appEl } = await bootAppWithFetch(async (url, opts = {}) => {
    const method = (opts.method || "GET").toUpperCase();
    if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
    if (url === "/api/harvests") return jsonResponse([lotA, lotB]);
    if (url === "/api/buyers") return jsonResponse([]);
    if (url === "/api/orders") return jsonResponse([]);
    if (url === "/api/recovery/lot-a/propose" && method === "POST") {
      proposePosts += 1;
      return jsonResponse(propA, 201);
    }
    if (url === "/api/recovery/prop-a/approve" && method === "POST") {
      approvePosts += 1;
      throw new TypeError("Network dropped");
    }
    if (url === "/api/recovery/prop-a" && method === "GET") {
      // Server still reports awaiting_farmer_approval
      return jsonResponse(propA);
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  });

  // 1. Propose on lot-a, then ambiguous approve failure
  appEl.dispatchClick("propose-recovery", { lotId: "lot-a" });
  await flush(14);
  appEl.dispatchClick("approve-recovery", { proposalId: "prop-a", lotId: "lot-a" });
  await flush(14);
  assert.equal(approvePosts, 1);
  assertNoActiveFinancials(appEl.innerHTML, "lot-a home EN");
  assert.ok(appEl.innerHTML.includes("Check Status"), "EN Check Status label");

  // 2. Toggle language to Bengali while uncertain -> guidance localizes, lock stays intact
  appEl.dispatchClick("set-lang", { lang: "bn" });
  await flush(10);
  assertNoActiveFinancials(appEl.innerHTML, "lot-a home BN");
  assert.ok(appEl.innerHTML.includes("অবস্থা যাচাই করুন"), "BN Check Status label");

  // 3. Navigate A -> B -> A
  appEl.dispatchChange("select-lot", "lot-b");
  await flush(10);
  assert.ok(!appEl.innerHTML.includes("prop-a"), "Lot B never displays lot A proposal");

  appEl.dispatchChange("select-lot", "lot-a");
  await flush(14);
  assertNoActiveFinancials(appEl.innerHTML, "lot-a after B -> A");

  // 4. Open audit view during uncertainty -> still locked, no active financials
  appEl.dispatchClick("open-audit", { proposalId: "prop-a", lotId: "lot-a" });
  await flush(14);
  assertNoActiveFinancials(appEl.innerHTML, "lot-a audit BN");

  // 5. Toggle back to EN on audit view
  appEl.dispatchClick("set-lang", { lang: "en" });
  await flush(10);
  assertNoActiveFinancials(appEl.innerHTML, "lot-a audit EN");
  assert.ok(appEl.innerHTML.includes("Check Status"), "EN Check Status label on audit");

  // 6. Attempted recompute and re-approve remain blocked
  appEl.dispatchClick("propose-recovery", { lotId: "lot-a" });
  appEl.dispatchClick("approve-recovery", { proposalId: "prop-a", lotId: "lot-a" });
  await flush(10);
  assert.equal(proposePosts, 1, "No recompute POST during uncertainty");
  assert.equal(approvePosts, 1, "No duplicate approve POST during uncertainty");
});
