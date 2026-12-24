/**
 * Phase E — Systematic Regression & Deterministic Model-Based State-Transition Tests
 * for Correction 01.2 (Phases B, C, D).
 *
 * Explicitly verifies all 5 invariants:
 *   1. Wrong-proposal actions are impossible.
 *   2. Unresolved decisions cannot be repeated (no duplicate mutation POST).
 *   3. Older responses cannot reverse verified newer outcomes.
 *   4. Storage failures cannot change transaction correctness.
 *   5. Uncertain status cannot produce misleading financial claims.
 */

import assert from "node:assert/strict";
import test from "node:test";

import { createRecoveryStore } from "../src/js/recovery_state.js";
import { shouldSuppressActiveFinancialClaims } from "../src/js/recovery.js";

function createStorageMock({ failWrite = false, failRead = false, initial = null } = {}) {
  const map = new Map();
  if (initial) {
    for (const [k, v] of Object.entries(initial)) map.set(k, v);
  }
  return {
    _map: map,
    failWrite,
    failRead,
    getItem(k) {
      if (this.failRead) throw new DOMException("SecurityError: storage blocked", "SecurityError");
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

async function flush(ticks = 12) {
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
    explanation_bn: explanation,
    explanation_hi: explanation,
    expires_at: expiresAt,
    created_at: "2026-12-24T10:05:00Z",
    trace: { marker: `TRACE_${id}` },
  };
}

function installEnv({ fetchImpl, sessionStorage }) {
  const listeners = new Map();
  const winListeners = new Map();
  const localStorage = createStorageMock({
    initial: {
      bloomreserve_prefs_v1: JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true }),
    },
  });

  const appEl = {
    innerHTML: "",
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchClick(attrs) {
      const btn = { getAttribute: (k) => (k in attrs ? String(attrs[k]) : null) };
      const ev = { target: { closest: (sel) => (sel === "[data-action]" ? btn : null) } };
      for (const fn of listeners.get("click") || []) fn(ev);
    },
    dispatchChange(attrs, value) {
      const el = { value, checked: Boolean(value), getAttribute: (k) => (k in attrs ? String(attrs[k]) : null) };
      for (const fn of listeners.get("change") || []) fn({ target: el });
    },
    querySelector: () => null,
  };

  globalThis.document = {
    documentElement: { lang: "en" },
    getElementById: (id) => (id === "app" ? appEl : null),
    querySelectorAll: () => [],
  };
  globalThis.window = {
    location: { hash: "#home" },
    scrollTo: () => {},
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
  };
  Object.defineProperty(globalThis, "navigator", {
    value: { onLine: true },
    configurable: true,
    writable: true,
  });
  globalThis.sessionStorage = sessionStorage;
  globalThis.localStorage = localStorage;
  globalThis.fetch = fetchImpl;
  return { appEl, sessionStorage };
}

// --- Phase B: Storage failure & proposal reference integrity ---

test("Phase B (Invariant 4): Failed sessionStorage writes fail closed before recompute and never restore older ref after successful removal", async () => {
  const wsId = "ws-storage-1";
  const lotA = makeLot("lot-a", wsId, "marigold");
  const lotB = makeLot("lot-b", wsId, "rose");
  const oldProp = makeProposal({ id: "prop-old", wsId, lotId: "lot-a", explanation: "OLD_ACTIONABLE_PLAN" });
  const newProp = makeProposal({
    id: "prop-new",
    wsId,
    lotId: "lot-a",
    status: "no_feasible_recovery",
    confirmed: "0.00",
    projected: "0.00",
    explanation: "NEW_NO_FEASIBLE_PLAN",
  });

  // 1. While sessionStorage write fails, recompute MUST abort before POST so storage never contradicts memory.
  const ss = createStorageMock({
    failWrite: true,
    initial: {
      bloomreserve_proposals_v1: JSON.stringify({
        [wsId]: { "lot-a": { proposalId: "prop-old", lotId: "lot-a", workspaceId: wsId } },
      }),
    },
  });
  let proposeCalls = 0;

  const env = installEnv({
    sessionStorage: ss,
    fetchImpl: async (url, init = {}) => {
      const method = init.method || "GET";
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
      if (url === "/api/harvests") return jsonResponse([lotA, lotB]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (method === "GET" && url === "/api/recovery/prop-old") return jsonResponse(oldProp);
      if (method === "POST" && url === "/api/recovery/lot-a/propose") {
        proposeCalls += 1;
        // Now simulate storage write failure AFTER removal succeeded!
        ss.failWrite = true;
        return jsonResponse(newProp, 201);
      }
      if (method === "GET" && url === "/api/recovery/prop-new") return jsonResponse(newProp);
      return jsonResponse({ detail: "unexpected" }, 500);
    },
  });

  await import(`../src/js/app.js?phaseB_storage=${crypto.randomUUID()}`);
  await flush(14);
  assert.match(env.appEl.innerHTML, /OLD_ACTIONABLE_PLAN/);

  // Attempt recompute while storage removal fails -> aborts with 0 POSTs and localized error.
  env.appEl.dispatchClick({ "data-action": "propose-recovery", "data-lot-id": "lot-a" });
  await flush(12);
  assert.equal(proposeCalls, 0);
  assert.match(env.appEl.innerHTML, /Browser storage is unavailable/);

  // 2. Allow removal to succeed, then fail write when saving prop-new -> in-memory authoritative store holds prop-new.
  ss.failWrite = false;
  env.appEl.dispatchClick({ "data-action": "propose-recovery", "data-lot-id": "lot-a" });
  await flush(14);
  assert.equal(proposeCalls, 1);
  assert.match(env.appEl.innerHTML, /data-proposal-id="prop-new"/);
  assert.match(env.appEl.innerHTML, /No profitable backup buyer found/);
  assert.doesNotMatch(env.appEl.innerHTML, /OLD_ACTIONABLE_PLAN|prop-old/);

  // Navigate A -> B -> A: in-memory authoritative store MUST return prop-new, NEVER prop-old!
  env.appEl.dispatchChange({ "data-action": "select-lot" }, "lot-b");
  await flush(12);
  env.appEl.dispatchChange({ "data-action": "select-lot" }, "lot-a");
  await flush(14);
  assert.match(env.appEl.innerHTML, /data-proposal-id="prop-new"/);
  assert.match(env.appEl.innerHTML, /No profitable backup buyer found/);
  assert.doesNotMatch(env.appEl.innerHTML, /OLD_ACTIONABLE_PLAN|prop-old|data-action="approve-recovery"/);
});

test("Phase B (Invariant 4): Failed sessionStorage read/write fails closed for recovery mutations", async () => {
  for (const kind of ["approve", "reject"]) {
    const wsId = `ws-storage-${kind}`;
    const lotA = makeLot("lot-a", wsId);
    const pending = makeProposal({ id: "prop-1", wsId, lotId: "lot-a", explanation: "PENDING_1" });
    const ss = createStorageMock({ failWrite: true, failRead: true });
    let mutationCalls = 0;
    let proposeCalls = 0;

    const env = installEnv({
      sessionStorage: ss,
      fetchImpl: async (url, init = {}) => {
        const method = init.method || "GET";
        if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
        if (url === "/api/harvests") return jsonResponse([lotA]);
        if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
        if (method === "POST" && url === "/api/recovery/lot-a/propose") {
          proposeCalls += 1;
          return jsonResponse(pending, 201);
        }
        if (method === "POST" && url === `/api/recovery/prop-1/${kind}`) {
          mutationCalls += 1;
          return jsonResponse({ detail: "must not be called" }, 500);
        }
        return jsonResponse({ detail: "unexpected" }, 500);
      },
    });

    await import(`../src/js/app.js?phaseB_${kind}=${crypto.randomUUID()}`);
    await flush(12);
    assert.match(env.appEl.innerHTML, /Browser storage is unavailable/);
    env.appEl.dispatchClick({ "data-action": "propose-recovery", "data-lot-id": "lot-a" });
    env.appEl.dispatchClick({ "data-action": `${kind}-recovery`, "data-proposal-id": "prop-1" });
    await flush(12);
    assert.equal(proposeCalls, 0, "Unreadable storage must fail closed for recompute");
    assert.equal(mutationCalls, 0, "Unreadable storage must fail closed for approve/reject");
  }
});

// --- Phase C: Independent decision lifecycle across navigation ---

test("Phase C (Invariants 2 & 3): A -> B -> A navigation during in-flight approval/rejection keeps controls locked, reflects committed outcome, and never sends duplicate POST", async () => {
  for (const kind of ["approve", "reject"]) {
    const wsId = `ws-nav-${kind}`;
    const lotA = makeLot("lot-a", wsId, "marigold");
    const lotB = makeLot("lot-b", wsId, "rose");
    const pendingA = makeProposal({ id: "prop-a", wsId, lotId: "lot-a", explanation: "PENDING_A" });
    const committedA = makeProposal({
      id: "prop-a",
      wsId,
      lotId: "lot-a",
      status: kind === "approve" ? "approved_executed" : "rejected_by_farmer",
      confirmed: kind === "approve" ? "360.00" : "0.00",
      projected: "0.00",
      explanation: `COMMITTED_A_${kind.toUpperCase()}`,
    });

    const gate = deferred();
    let mutationPosts = 0;

    const ss = createStorageMock({
      initial: {
        bloomreserve_proposals_v1: JSON.stringify({
          [wsId]: { "lot-a": { proposalId: "prop-a", lotId: "lot-a", workspaceId: wsId } },
        }),
      },
    });

    const env = installEnv({
      sessionStorage: ss,
      fetchImpl: async (url, init = {}) => {
        const method = init.method || "GET";
        if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
        if (url === "/api/harvests") return jsonResponse([lotA, lotB]);
        if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
        if (method === "GET" && url === "/api/recovery/prop-a") return jsonResponse(pendingA); // even stale awaiting GET!
        if (method === "POST" && url === `/api/recovery/prop-a/${kind}`) {
          mutationPosts += 1;
          return gate.promise;
        }
        return jsonResponse({ detail: "unexpected" }, 500);
      },
    });

    await import(`../src/js/app.js?phaseC_nav_${kind}=${crypto.randomUUID()}`);
    await flush(14);
    assert.match(env.appEl.innerHTML, /PENDING_A/);

    // 1. Start approve/reject on lot A (held in flight).
    env.appEl.dispatchClick({ "data-action": `${kind}-recovery`, "data-proposal-id": "prop-a" });
    await flush(6);
    assert.equal(mutationPosts, 1);

    // 2. Navigate A -> B while mutation is in flight.
    env.appEl.dispatchChange({ "data-action": "select-lot" }, "lot-b");
    await flush(10);
    assert.doesNotMatch(env.appEl.innerHTML, /prop-a|PENDING_A/);

    // 3. Navigate back B -> A BEFORE mutation settles -> controls MUST stay disabled, NO duplicate POST!
    env.appEl.dispatchChange({ "data-action": "select-lot" }, "lot-a");
    await flush(10);
    assert.match(env.appEl.innerHTML, /data-action="approve-recovery" data-proposal-id="prop-a" disabled/);
    assert.match(env.appEl.innerHTML, /data-action="reject-recovery" data-proposal-id="prop-a" disabled/);
    env.appEl.dispatchClick({ "data-action": `${kind}-recovery`, "data-proposal-id": "prop-a" });
    await flush(6);
    assert.equal(mutationPosts, 1, "Must NEVER send duplicate mutation POST after A -> B -> A");

    // 4. Navigate to B again, resolve the mutation WHILE on B, then return to A!
    env.appEl.dispatchChange({ "data-action": "select-lot" }, "lot-b");
    await flush(8);
    gate.resolve(jsonResponse(kind === "approve" ? { proposal: committedA } : committedA));
    await flush(16);

    // Return to A -> committed outcome MUST be reflected even though GET returns stale pendingA!
    env.appEl.dispatchChange({ "data-action": "select-lot" }, "lot-a");
    await flush(16);
    assert.match(env.appEl.innerHTML, new RegExp(`COMMITTED_A_${kind.toUpperCase()}`));
    assert.doesNotMatch(env.appEl.innerHTML, /data-action="approve-recovery"/);
    assert.equal(mutationPosts, 1);
  }
});

test("Phase C (Invariant 2): Ambiguous mutation failure while navigated to lot B locks lot A on return with zero duplicate POST", async () => {
  const wsId = "ws-nav-ambig";
  const lotA = makeLot("lot-a", wsId, "marigold");
  const lotB = makeLot("lot-b", wsId, "rose");
  const pendingA = makeProposal({ id: "prop-a", wsId, lotId: "lot-a", explanation: "PENDING_A" });
  const gate = deferred();
  let approvePosts = 0;
  let getCalls = 0;

  const ss = createStorageMock({
    initial: {
      bloomreserve_proposals_v1: JSON.stringify({
        [wsId]: { "lot-a": { proposalId: "prop-a", lotId: "lot-a", workspaceId: wsId } },
      }),
    },
  });

  const env = installEnv({
    sessionStorage: ss,
    fetchImpl: async (url, init = {}) => {
      const method = init.method || "GET";
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
      if (url === "/api/harvests") return jsonResponse([lotA, lotB]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (method === "GET" && url === "/api/recovery/prop-a") {
        getCalls += 1;
        return getCalls === 1 ? jsonResponse(pendingA) : jsonResponse({ detail: "offline" }, 503);
      }
      if (method === "POST" && url === "/api/recovery/prop-a/approve") {
        approvePosts += 1;
        return gate.promise;
      }
      return jsonResponse({ detail: "unexpected" }, 500);
    },
  });

  await import(`../src/js/app.js?phaseC_ambig=${crypto.randomUUID()}`);
  await flush(12);

  env.appEl.dispatchClick({ "data-action": "approve-recovery", "data-proposal-id": "prop-a" });
  await flush(4);
  env.appEl.dispatchChange({ "data-action": "select-lot" }, "lot-b");
  await flush(8);

  // Ambiguous network drop while on B + background reconciliation GET 503s.
  gate.reject(new TypeError("network dropped"));
  await flush(16);

  // Return to A: MUST remain locked, suppress active projected income, and refuse duplicate POST!
  env.appEl.dispatchChange({ "data-action": "select-lot" }, "lot-a");
  await flush(14);
  assert.match(env.appEl.innerHTML, /data-action="approve-recovery" data-proposal-id="prop-a" disabled/);
  assert.doesNotMatch(env.appEl.innerHTML, /Projected Standing Net|₹360\.00/);
  env.appEl.dispatchClick({ "data-action": "approve-recovery", "data-proposal-id": "prop-a" });
  await flush(6);
  assert.equal(approvePosts, 1);
});

// --- Phase D: Separated audio playback vs terminal TTS status evidence ---

test("Phase D (Invariant 5): Late expired TTS arriving after cancelled audio + failed GET still suppresses active projected income", async () => {
  const wsId = "ws-phaseD-tts";
  const lotA = makeLot("lot-a", wsId);
  const pending = makeProposal({ id: "prop-d", wsId, lotId: "lot-a", explanation: "PENDING_ACTIVE_PLAN" });
  const ttsGate = deferred();
  let getCount = 0;

  const ss = createStorageMock({
    initial: {
      bloomreserve_proposals_v1: JSON.stringify({
        [wsId]: { "lot-a": { proposalId: "prop-d", lotId: "lot-a", workspaceId: wsId } },
      }),
    },
  });

  const env = installEnv({
    sessionStorage: ss,
    fetchImpl: async (url, init = {}) => {
      const method = init.method || "GET";
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
      if (url === "/api/harvests") return jsonResponse([lotA]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (method === "GET" && url === "/api/recovery/prop-d") {
        getCount += 1;
        return getCount === 1 ? jsonResponse(pending) : jsonResponse({ detail: "offline" }, 503);
      }
      if (method === "POST" && url === "/api/voice/tts") {
        return ttsGate.promise;
      }
      return jsonResponse({ detail: "unexpected" }, 500);
    },
  });

  await import(`../src/js/app.js?phaseD_late_tts=${crypto.randomUUID()}`);
  await flush(12);

  // Start TTS, then open Audit (which invalidates audioPlaySeq) while Audit GET fails 503.
  env.appEl.dispatchClick({ "data-action": "play-tts", "data-proposal-id": "prop-d", "data-tts-lang": "bn-IN" });
  await flush(4);
  env.appEl.dispatchClick({ "data-action": "open-audit", "data-proposal-id": "prop-d" });
  await flush(12);

  // Now late TTS resolves with terminal status "expired" (and subsequent reconciliation GET also 503s).
  ttsGate.resolve(
    jsonResponse({
      proposal_id: "prop-d",
      proposal_status: "expired",
      language: "bn-IN",
      text: "LATE_TTS_EXPIRED_EVIDENCE",
      spoken_text: "LATE_TTS_EXPIRED_EVIDENCE",
      tts_status: "unavailable",
      fallback_to_text: true,
      audio: null,
    })
  );
  await flush(16);

  // Terminal status evidence MUST be preserved and suppress active projected income!
  assert.match(env.appEl.innerHTML, />\s*Expired\s*</);
  assert.match(env.appEl.innerHTML, /LATE_TTS_EXPIRED_EVIDENCE/);
  assert.doesNotMatch(env.appEl.innerHTML, /Projected Standing Net|Confirmed Platform Net|₹360\.00|PENDING_ACTIVE_PLAN/);
});

test("Phase D (Invariant 3): Newer successful authoritative GET takes precedence over older TTS status evidence", async () => {
  const wsId = "ws-phaseD-prec";
  const lotA = makeLot("lot-a", wsId);
  const pending = makeProposal({ id: "prop-p", wsId, lotId: "lot-a", explanation: "PENDING_PLAN" });
  const approved = makeProposal({
    id: "prop-p",
    wsId,
    lotId: "lot-a",
    status: "approved_executed",
    confirmed: "360.00",
    projected: "0.00",
    explanation: "AUTHORITATIVE_APPROVED_SNAPSHOT",
  });
  const ttsGate = deferred();
  let getCount = 0;

  const ss = createStorageMock({
    initial: {
      bloomreserve_proposals_v1: JSON.stringify({
        [wsId]: { "lot-a": { proposalId: "prop-p", lotId: "lot-a", workspaceId: wsId } },
      }),
    },
  });

  const env = installEnv({
    sessionStorage: ss,
    fetchImpl: async (url, init = {}) => {
      const method = init.method || "GET";
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
      if (url === "/api/harvests") return jsonResponse([lotA]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (method === "GET" && url === "/api/recovery/prop-p") {
        getCount += 1;
        return jsonResponse(getCount === 1 ? pending : approved);
      }
      if (method === "POST" && url === "/api/voice/tts") return ttsGate.promise;
      return jsonResponse({ detail: "unexpected" }, 500);
    },
  });

  await import(`../src/js/app.js?phaseD_prec=${crypto.randomUUID()}`);
  await flush(12);

  env.appEl.dispatchClick({ "data-action": "play-tts", "data-proposal-id": "prop-p", "data-tts-lang": "bn-IN" });
  await flush(4);
  env.appEl.dispatchClick({ "data-action": "open-audit", "data-proposal-id": "prop-p" });
  await flush(14);
  assert.match(env.appEl.innerHTML, /AUTHORITATIVE_APPROVED_SNAPSHOT/);

  // Older TTS arrives late with a different terminal status ("expired") -> MUST NOT override newer authoritative GET!
  ttsGate.resolve(
    jsonResponse({
      proposal_id: "prop-p",
      proposal_status: "expired",
      language: "bn-IN",
      text: "OLDER_TTS_EXPIRED",
      audio: null,
    })
  );
  await flush(12);
  assert.match(env.appEl.innerHTML, /AUTHORITATIVE_APPROVED_SNAPSHOT/);
  assert.match(env.appEl.innerHTML, /Approved &amp; Executed/);
  assert.doesNotMatch(env.appEl.innerHTML, /OLDER_TTS_EXPIRED/);
});

test("Phase B/C (Invariant 1): Workspace transition clears previous workspace proposals and ignores late responses", async () => {
  const ws1 = "ws-old-1";
  const ws2 = "ws-new-2";
  const lot1 = makeLot("lot-1", ws1);
  const prop1 = makeProposal({ id: "prop-1", wsId: ws1, lotId: "lot-1", explanation: "WS1_PLAN" });
  const gate = deferred();

  const ss = createStorageMock({
    failWrite: true, // even with failing storage clear!
    initial: {
      bloomreserve_proposals_v1: JSON.stringify({
        [ws1]: { "lot-1": { proposalId: "prop-1", lotId: "lot-1", workspaceId: ws1 } },
      }),
    },
  });

  let currentWs = ws1;
  const env = installEnv({
    sessionStorage: ss,
    fetchImpl: async (url, init = {}) => {
      const method = init.method || "GET";
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: currentWs, role: "farmer" });
      if (method === "POST" && url === "/api/sessions/demo") {
        currentWs = ws2;
        return jsonResponse({ workspace_id: ws2, role: "farmer", mode: "demo_isolated", expires_at: "2026-12-25T10:00:00Z" }, 201);
      }
      if (url === "/api/harvests") return jsonResponse(currentWs === ws1 ? [lot1] : []);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      if (method === "GET" && url === "/api/recovery/prop-1") return jsonResponse(prop1);
      if (method === "POST" && url === "/api/recovery/prop-1/approve") return gate.promise;
      return jsonResponse({ detail: "unexpected" }, 500);
    },
  });

  await import(`../src/js/app.js?phaseBC_ws=${crypto.randomUUID()}`);
  await flush(12);
  assert.match(env.appEl.innerHTML, /WS1_PLAN/);

  // Start approve in ws1, then start a brand new demo workspace ws2.
  env.appEl.dispatchClick({ "data-action": "approve-recovery", "data-proposal-id": "prop-1" });
  await flush(4);
  env.appEl.dispatchClick({ "data-action": "start-demo-session" });
  await flush(12);

  // Resolve ws1's approve late -> must be completely ignored in ws2.
  gate.resolve(jsonResponse({ proposal: { ...prop1, status: "approved_executed" } }));
  await flush(12);
  assert.doesNotMatch(env.appEl.innerHTML, /WS1_PLAN|prop-1/);
});

// --- Phase E: Deterministic Model-Based State-Transition Test (500 seeded operations) ---

test("Phase E (Model-Based): 500 deterministic seeded state transitions uphold all 5 recovery invariants", () => {
  // Deterministic PRNG (Mulberry32) so failures are 100% reproducible.
  let seed = 0x20261225;
  function rand() {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }
  function pick(arr) {
    return arr[Math.floor(rand() * arr.length)];
  }

  const ss = createStorageMock({ failWrite: false, failRead: false });
  globalThis.sessionStorage = ss;

  const store = createRecoveryStore();
  const workspaces = ["ws-a", "ws-b"];
  const lots = ["lot-1", "lot-2"];
  const proposals = ["prop-1", "prop-2"];
  const terminalStatuses = ["approved_executed", "rejected_by_farmer", "expired", "stale_rejected", "no_feasible_recovery"];

  // Oracle tracks verified terminal outcomes per (ws, lot, prop) and in-flight mutation counts.
  const verifiedTerminal = new Map();
  const inFlightMutations = new Map();
  let opCount = 0;

  for (let step = 0; step < 500; step += 1) {
    opCount += 1;
    // Randomly flip storage read/write faults to test Invariant 4 continuously.
    ss.failWrite = rand() < 0.35;
    ss.failRead = rand() < 0.2;

    const ws = pick(workspaces);
    const lot = pick(lots);
    const propId = pick(proposals);
    const eKey = `${ws}::${lot}::${propId}`;
    const action = pick([
      "propose_ok",
      "propose_fail",
      "refresh_ok_awaiting",
      "refresh_ok_terminal",
      "refresh_ok_wrong_id",
      "refresh_fail",
      "decision_start",
      "decision_ok",
      "decision_ambiguous",
      "tts_terminal",
      "clear_ws",
    ]);

    if (action === "propose_ok") {
      const seq = store.beginPropose(ws, lot);
      if (seq && seq.ok !== false) {
        const status = rand() < 0.7 ? "awaiting_farmer_approval" : pick(terminalStatuses);
        const res = store.completeProposeSuccess(ws, lot, seq, makeProposal({ id: propId, wsId: ws, lotId: lot, status }));
        assert.equal(res.ok, true);
        if (status !== "awaiting_farmer_approval") {
          verifiedTerminal.set(eKey, status);
        } else {
          verifiedTerminal.delete(eKey);
        }
        inFlightMutations.delete(eKey);
      }
    } else if (action === "propose_fail") {
      const seq = store.beginPropose(ws, lot);
      if (seq && seq.ok !== false) {
        store.completeProposeFailure(ws, lot, seq, "500");
        // Failed propose must leave lot ref empty even when sessionStorage fails!
        assert.equal(store.getLotRef(ws, lot), null);
      }
    } else if (action === "refresh_ok_awaiting" || action === "refresh_ok_terminal" || action === "refresh_ok_wrong_id") {
      const started = store.beginRefresh(ws, lot, propId);
      if (started) {
        const respId = action === "refresh_ok_wrong_id" ? "wrong-id" : propId;
        const status = action === "refresh_ok_terminal" ? pick(terminalStatuses) : "awaiting_farmer_approval";
        const res = store.completeRefreshSuccess(
          ws,
          lot,
          propId,
          started.seq,
          makeProposal({ id: respId, wsId: ws, lotId: lot, status }),
          { reconcileFailedMsg: "reconcile failed" }
        );
        if (action === "refresh_ok_wrong_id") {
          assert.equal(res.mismatched, true);
          if (!verifiedTerminal.has(eKey)) {
            assert.equal(res.entity.snapshot, null);
          }
        } else if (action === "refresh_ok_terminal" && res.applied && !res.mismatched) {
          verifiedTerminal.set(eKey, status);
        }
      }
    } else if (action === "refresh_fail") {
      const started = store.beginRefresh(ws, lot, propId);
      if (started) {
        store.completeRefreshFailure(ws, lot, propId, started.seq, "503");
      }
    } else if (action === "decision_start") {
      const kind = pick(["approve", "reject"]);
      const started = store.beginDecision(ws, lot, propId, kind);
      if (started && started.ok !== false) {
        // Invariant 2: Can NEVER start a second decision while one is in flight or after terminal verification!
        assert.equal(inFlightMutations.has(eKey), false, "Duplicate decision started!");
        assert.equal(verifiedTerminal.has(eKey), false, "Decision started on verified terminal entity!");
        inFlightMutations.set(eKey, { mutationSeq: started.mutationSeq, kind });
      }
    } else if (action === "decision_ok") {
      const mut = inFlightMutations.get(eKey);
      if (mut) {
        const expected = mut.kind === "approve" ? "approved_executed" : "rejected_by_farmer";
        const res = store.completeDecisionSuccess(
          ws,
          lot,
          propId,
          mut.mutationSeq,
          mut.kind,
          makeProposal({ id: propId, wsId: ws, lotId: lot, status: expected }),
          { reconcileFailedMsg: "reconcile failed" }
        );
        inFlightMutations.delete(eKey);
        if (res.applied && !res.needsReconcile && !res.markerRemoveFailed) {
          verifiedTerminal.set(eKey, expected);
        }
      }
    } else if (action === "decision_ambiguous") {
      const mut = inFlightMutations.get(eKey);
      if (mut) {
        store.completeDecisionAmbiguous(ws, lot, propId, mut.mutationSeq, "timeout");
        inFlightMutations.delete(eKey);
        // Immediately attempting another decision while unresolved_locked MUST be refused (Invariant 2)!
        assert.equal(store.beginDecision(ws, lot, propId, "approve"), null);
      }
    } else if (action === "tts_terminal") {
      store.applyTtsStatusEvidence(ws, lot, propId, {
        ttsStartAuthSeq: 0,
        proposalStatus: pick(terminalStatuses),
        text: "TTS_TERM",
        spokenText: "TTS_TERM",
        language: "bn-IN",
        mismatchNotice: "Mismatch",
      });
    } else if (action === "clear_ws") {
      store.clearWorkspace(ws);
      for (const k of Array.from(verifiedTerminal.keys())) {
        if (k.startsWith(`${ws}::`)) verifiedTerminal.delete(k);
      }
      for (const k of Array.from(inFlightMutations.keys())) {
        if (k.startsWith(`${ws}::`)) inFlightMutations.delete(k);
      }
    }

    // Check global invariants after EVERY transition!
    for (const w of workspaces) {
      for (const l of lots) {
        const ref = store.getLotRef(w, l);
        if (ref) {
          // Invariant 1: Ref always matches its (workspace, lot).
          assert.equal(ref.workspaceId, w);
          assert.equal(ref.lotId, l);
        }
        for (const p of proposals) {
          const ent = store.getEntity(w, l, p);
          if (!ent) continue;
          const k = `${w}::${l}::${p}`;
          // Invariant 3: Verified terminal outcomes can NEVER regress to awaiting_farmer_approval / ready.
          if (verifiedTerminal.has(k)) {
            assert.equal(ent.phase, "terminal_verified");
            assert.notEqual(ent.snapshot?.status, "awaiting_farmer_approval");
          }
          // Invariant 5: Unresolved locked or terminal-evidenced entities MUST suppress active financial claims.
          if (ent.phase === "unresolved_locked" || ent.terminalEvidence) {
            const viewState = {
              proposalNeedsReconcile: true,
              proposalUnresolvedLocked: ent.phase === "unresolved_locked",
              reportedTerminalStatus: ent.terminalEvidence ? ent.terminalEvidence.status : null,
            };
            assert.equal(shouldSuppressActiveFinancialClaims(viewState, ent.snapshot), true);
          }
        }
      }
    }
  }

  assert.equal(opCount, 500);
});
