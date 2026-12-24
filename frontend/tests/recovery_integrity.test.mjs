/**
 * Targeted regression tests for Phase 3 Correction 01 (P3-01, P3-02, P3-09).
 * Uses Node built-in `node:test` + `node:assert/strict` with zero extra dependencies.
 * Exercises actual production frontend modules with mocked DOM, storage, and fetch.
 */

import assert from "node:assert/strict";
import test from "node:test";

// --- Shared lightweight DOM/storage mock helpers ---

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

async function flush(ticks = 8) {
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

function installBrowserEnv({ fetchImpl, hash = "" }) {
  const listeners = new Map();
  const winListeners = new Map();
  const sessionStorage = createStorageMock();
  const localStorage = createStorageMock();
  localStorage.setItem("bloomreserve_prefs_v1", JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true }));

  const appEl = {
    innerHTML: "",
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchClick(attrs) {
      const btn = {
        getAttribute: (k) => (k in attrs ? String(attrs[k]) : null),
      };
      const ev = {
        target: { closest: (sel) => (sel === "[data-action]" ? btn : null) },
      };
      for (const fn of listeners.get("click") || []) fn(ev);
    },
    dispatchChange(attrs, value) {
      const el = {
        value,
        checked: Boolean(value),
        getAttribute: (k) => (k in attrs ? String(attrs[k]) : null),
      };
      const ev = { target: el };
      for (const fn of listeners.get("change") || []) fn(ev);
    },
    querySelector: () => null,
  };

  globalThis.document = {
    documentElement: { lang: "en" },
    getElementById: (id) => (id === "app" ? appEl : null),
    querySelectorAll: () => [],
  };
  globalThis.window = {
    location: { hash },
    scrollTo: () => {},
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    dispatchHashChange(newHash) {
      globalThis.window.location.hash = newHash;
      for (const fn of winListeners.get("hashchange") || []) fn();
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
  return { appEl, sessionStorage, localStorage };
}

function makeLot(id, wsId, flower = "marigold", total = "100.000", avail = "40.000") {
  return {
    id,
    workspace_id: wsId,
    client_request_id: `req-${id}`,
    flower_type: flower,
    total_kg: total,
    available_kg: avail,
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
  allocs = [],
  confirmed = "0.00",
  projected = "360.00",
  external = "0.00",
  fallbackKg = "90.000",
  fallbackNet = "900.00",
  totalNet = "1260.00",
  explanationEn = "Pending plan explanation",
}) {
  return {
    id,
    workspace_id: wsId,
    harvest_lot_id: lotId,
    trigger_reason: "order_cancelled",
    unallocated_kg: "100.000",
    status,
    allocations_json: allocs,
    total_net_inr: totalNet,
    fallback_remaining_kg: fallbackKg,
    fallback_net_inr: fallbackNet,
    confirmed_revenue_inr: confirmed,
    projected_standing_net_inr: projected,
    unconfirmed_external_offer_net_inr: external,
    explanation_en: explanationEn,
    explanation_bn: explanationEn,
    explanation_hi: explanationEn,
    expires_at: expiresAt,
    created_at: "2026-12-24T10:05:00Z",
    trace: null,
  };
}

const PENDING_10KG_ALLOC = {
  buyer_id: "buyer-1",
  buyer_name: "Ranaghat Hub",
  buyer_type: "standing_platform",
  revenue_classification: "projected_standing_unapproved",
  q_i: "10.000",
  p_i: "50.00",
  c_i: "2.00",
  F_i: "120.00",
  net_inr: "360.00",
};

// --- 1. Pure module tests (P3-01, P3-02, P3-09) ---

test("P3-01: store.js has zero cross-lot _latest fallback and isolates workspaces", async () => {
  const ss = createStorageMock();
  globalThis.sessionStorage = ss;
  const store = await import("../src/js/store.js");

  store.saveProposalRef("ws-1", "lot-a", "prop-a", null);
  assert.equal(store.getProposalRef("ws-1", "lot-a")?.proposalId, "prop-a");
  assert.equal(store.getProposalRef("ws-1", "lot-b"), null);
  assert.equal(store.getProposalRef("ws-1", null), null);
  assert.equal(store.getProposalRef("ws-1", "_latest"), null);
  assert.equal(store.getProposalRef("ws-2", "lot-a"), null);

  // Even a poisoned legacy `_latest` record must never be returned.
  ss.setItem(
    "bloomreserve_proposals_v1",
    JSON.stringify({
      "ws-1": {
        "lot-a": { proposalId: "prop-a" },
        _latest: { lotId: "lot-a", proposalId: "prop-a" },
      },
    })
  );
  assert.equal(store.getProposalRef("ws-1", "lot-b"), null);
  assert.equal(store.getProposalRef("ws-1", "_latest"), null);
});

test("P3-02: format.js never formats missing/invalid numbers as zero", async () => {
  const { fmtInr, fmtKg } = await import("../src/js/format.js");
  assert.equal(fmtInr(null), "—");
  assert.equal(fmtInr(undefined), "—");
  assert.equal(fmtInr(""), "—");
  assert.equal(fmtInr("not-a-number"), "—");
  assert.equal(fmtKg(null), "—");
  assert.equal(fmtKg(undefined), "—");
  assert.equal(fmtKg(""), "—");
  assert.equal(fmtKg("NaN"), "—");

  // Explicit zero from backend must still render as zero.
  assert.equal(fmtInr("0.00"), "₹0.00");
  assert.equal(fmtInr("360.00"), "₹360.00");
  assert.equal(fmtInr("1260.00"), "₹1,260.00");
  assert.equal(fmtKg("10.000"), "10 kg");
  assert.equal(fmtKg("0.000"), "0 kg");
});

test("P3-02: 10 kg at ₹50/kg shows ₹360 projected and ₹0 confirmed before approval (never mislabeled)", async () => {
  const { renderExplainability } = await import("../src/js/views/explainability.js");
  const { renderHome } = await import("../src/js/views/home.js");
  const wsId = "ws-p302";
  const lotA = makeLot("lot-a", wsId);
  const prop = makeProposal({
    id: "prop-10",
    wsId,
    lotId: "lot-a",
    status: "awaiting_farmer_approval",
    allocs: [PENDING_10KG_ALLOC],
    confirmed: "0.00",
    projected: "360.00",
    external: "0.00",
    fallbackKg: "90.000",
    fallbackNet: "900.00",
    totalNet: "1260.00",
  });
  const baseState = {
    lang: "en",
    session: { workspace_id: wsId, role: "farmer" },
    harvests: [lotA],
    selectedLotId: "lot-a",
    activeProposal: prop,
    activeProposalTrace: null,
    proposalNeedsReconcile: false,
    authoritativeTts: null,
    audioPlayingId: null,
    ttsNotice: null,
    busy: {},
    errors: {},
  };

  const auditHtml = renderExplainability(baseState);
  assert.match(auditHtml, /10 kg @ ₹50\.00\/kg/);
  assert.match(auditHtml, /Net ₹360\.00/);
  assert.match(auditHtml, /Projected Standing Net/);
  // Confirmed Platform Net appears ONLY in the summary row with ₹0.00, NOT on the pending allocation row.
  assert.match(auditHtml, /Confirmed Platform Net<\/span><span[^>]*>₹0\.00<\/span>/);
  const allocSection = auditHtml.slice(auditHtml.indexOf("Allocation Breakdown"));
  assert.doesNotMatch(allocSection, /Confirmed Platform Net/);
  assert.match(allocSection, /Projected Standing Net/);
  assert.doesNotMatch(auditHtml, /0 kg @ ₹0\.00\/kg/);

  const homeHtml = renderHome(baseState);
  assert.match(homeHtml, /Confirmed Platform Net[\s\S]*?₹0\.00/);
  assert.match(homeHtml, /Projected Standing Net[\s\S]*?₹360\.00/);
  assert.match(homeHtml, /data-action="approve-recovery" data-proposal-id="prop-10"/);

  // Approved plan strictly separates Confirmed Platform Net vs Unconfirmed External Offer.
  const approvedHtml = renderExplainability({
    ...baseState,
    activeProposal: makeProposal({
      id: "prop-approved-mix",
      wsId,
      lotId: "lot-a",
      status: "approved_executed",
      confirmed: "360.00",
      projected: "0.00",
      external: "200.00",
      allocs: [
        PENDING_10KG_ALLOC,
        {
          buyer_id: "ext-1",
          buyer_name: "Contai Local Trader",
          buyer_type: "external_farmer_contact",
          revenue_classification: "unconfirmed_external_offer",
          q_i: "5.000",
          p_i: "40.00",
          net_inr: "200.00",
        },
      ],
    }),
  });
  const approvedAllocSection = approvedHtml.slice(approvedHtml.indexOf("Allocation Breakdown"));
  assert.match(approvedAllocSection, /Ranaghat Hub[\s\S]*?Confirmed Platform Net[\s\S]*?10 kg @ ₹50\.00\/kg[\s\S]*?Net ₹360\.00/);
  assert.match(approvedAllocSection, /Contai Local Trader[\s\S]*?Unconfirmed External Offer[\s\S]*?5 kg @ ₹40\.00\/kg[\s\S]*?Net ₹200\.00/);

  // Missing allocation keys render Unavailable, never zero.
  const missingHtml = renderExplainability({
    ...baseState,
    activeProposal: makeProposal({
      id: "prop-missing",
      wsId,
      lotId: "lot-a",
      allocs: [{ buyer_name: "Mystery Buyer", buyer_type: "standing_platform" }],
      projected: null,
      confirmed: null,
    }),
  });
  assert.match(missingHtml, /Unavailable @ Unavailable/);
  assert.match(missingHtml, /Net Unavailable/);
  assert.doesNotMatch(missingHtml, /0 kg @ ₹0\.00\/kg/);

  // Historical / rejected / expired proposals show no active income claims.
  for (const histStatus of ["rejected_by_farmer", "expired", "stale_rejected", "no_feasible_recovery"]) {
    const histState = {
      ...baseState,
      activeProposal: makeProposal({
        id: `prop-${histStatus}`,
        wsId,
        lotId: "lot-a",
        status: histStatus,
        allocs: histStatus === "no_feasible_recovery" ? [] : [PENDING_10KG_ALLOC],
        confirmed: "0.00",
        projected: "0.00",
        external: "0.00",
        explanationEn: `Authoritative ${histStatus} explanation.`,
      }),
    };
    const hHome = renderHome(histState);
    const hAudit = renderExplainability(histState);
    assert.match(hHome, /no active confirmed, projected, or external pending income/i);
    assert.doesNotMatch(hHome, /data-action="approve-recovery"/);
    assert.doesNotMatch(hHome, /Total Plan Net/);
    assert.match(hAudit, /no active confirmed, projected, or external pending income/i);
    assert.doesNotMatch(hAudit, /Confirmed Platform Net/);
    assert.doesNotMatch(hAudit, /Projected Standing Net/);
    if (histStatus !== "no_feasible_recovery") {
      assert.match(hAudit, /Historical Standing Allocation \(Inactive\)/);
    }
  }
});

// --- 2. Full app.js controller regression tests ---

test("Mandatory #1 (P3-01): Selecting harvest B while harvest A has a proposal never displays or executes A", async () => {
  const wsId = "ws-ctrl-1";
  const lotA = makeLot("lot-a", wsId, "marigold", "100.000", "40.000");
  const lotB = makeLot("lot-b", wsId, "rose", "25.000", "25.000");
  const propA = makeProposal({ id: "prop-a", wsId, lotId: "lot-a", allocs: [PENDING_10KG_ALLOC] });
  const calls = [];

  const env = installBrowserEnv({
    hash: "#home",
    fetchImpl: async (url, init = {}) => {
      const method = init.method || "GET";
      calls.push(`${method} ${url}`);
      if (url === "/api/sessions/me") {
        return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo_isolated", expires_at: "2026-12-25T10:00:00Z" });
      }
      if (url === "/api/harvests") return jsonResponse([lotA, lotB]);
      if (url === "/api/buyers") return jsonResponse([]);
      if (url === "/api/orders") return jsonResponse([]);
      if (url === "/api/recovery/prop-a") return jsonResponse(propA);
      return jsonResponse({ detail: "unexpected" }, 500);
    },
  });

  // Seed lot A proposal + poisoned legacy `_latest` pointing to A.
  env.sessionStorage.setItem(
    "bloomreserve_proposals_v1",
    JSON.stringify({
      [wsId]: {
        "lot-a": { proposalId: "prop-a", lotId: "lot-a", workspaceId: wsId },
        _latest: { proposalId: "prop-a", lotId: "lot-a", workspaceId: wsId },
      },
    })
  );

  await import(`../src/js/app.js?case=p301_lot_switch_${Date.now()}`);
  await flush(12);

  // Initially lot A is selected and shows prop-a.
  assert.match(env.appEl.innerHTML, /data-proposal-id="prop-a"/);

  // Switch selected harvest to lot B -> prop-a must immediately vanish (even with poisoned `_latest`).
  env.appEl.dispatchChange({ "data-action": "select-lot" }, "lot-b");
  assert.doesNotMatch(env.appEl.innerHTML, /prop-a/);
  await flush(12);
  assert.doesNotMatch(env.appEl.innerHTML, /prop-a/);
  assert.doesNotMatch(env.appEl.innerHTML, /data-action="approve-recovery"/);
  assert.doesNotMatch(env.appEl.innerHTML, /data-action="reject-recovery"/);
  assert.doesNotMatch(env.appEl.innerHTML, /data-action="play-tts"/);

  // Attempt forged approve, reject, and TTS clicks carrying prop-a while lot B is selected -> zero requests sent!
  const beforeCount = calls.length;
  env.appEl.dispatchClick({ "data-action": "approve-recovery", "data-proposal-id": "prop-a" });
  env.appEl.dispatchClick({ "data-action": "reject-recovery", "data-proposal-id": "prop-a" });
  env.appEl.dispatchClick({ "data-action": "play-tts", "data-proposal-id": "prop-a", "data-tts-lang": "bn-IN" });
  await flush(6);
  assert.equal(calls.slice(beforeCount).filter((c) => /approve|reject|tts/.test(c)).length, 0);
});

test("Mandatory #2 (P3-01): Reversed async response order is ignored and failed recompute clears previous proposal", async () => {
  const wsId = "ws-ctrl-2";
  const lotA = makeLot("lot-a", wsId, "marigold");
  const lotB = makeLot("lot-b", wsId, "rose");
  const propA_late = makeProposal({ id: "prop-a-late", wsId, lotId: "lot-a", explanationEn: "STALE_A_RESPONSE" });
  const propB_fast = makeProposal({ id: "prop-b-fast", wsId, lotId: "lot-b", explanationEn: "FRESH_B_RESPONSE" });

  const defA = deferred();
  const defB = deferred();
  let bCalls = 0;

  const env = installBrowserEnv({
    hash: "#home",
    fetchImpl: async (url, init = {}) => {
      const method = init.method || "GET";
      if (url === "/api/sessions/me") {
        return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo_isolated", expires_at: "2026-12-25T10:00:00Z" });
      }
      if (url === "/api/harvests") return jsonResponse([lotA, lotB]);
      if (url === "/api/buyers") return jsonResponse([]);
      if (url === "/api/orders") return jsonResponse([]);
      if (method === "POST" && url === "/api/recovery/lot-a/propose") return defA.promise;
      if (method === "POST" && url === "/api/recovery/lot-b/propose") {
        bCalls += 1;
        if (bCalls === 1) return defB.promise;
        return jsonResponse({ detail: "Simulated optimizer failure" }, 500);
      }
      return jsonResponse({ detail: "unexpected" }, 500);
    },
  });

  await import(`../src/js/app.js?case=p301_async_race_${Date.now()}`);
  await flush(12);

  // Trigger propose on lot A (slow), then immediately trigger propose on lot B (fast).
  env.appEl.dispatchClick({ "data-action": "propose-recovery", "data-lot-id": "lot-a" });
  env.appEl.dispatchClick({ "data-action": "propose-recovery", "data-lot-id": "lot-b" });

  // Resolve B first -> B renders.
  defB.resolve(jsonResponse(propB_fast, 201));
  await flush(10);
  assert.match(env.appEl.innerHTML, /FRESH_B_RESPONSE/);
  assert.match(env.appEl.innerHTML, /data-proposal-id="prop-b-fast"/);

  // Now resolve A late -> MUST be ignored!
  defA.resolve(jsonResponse(propA_late, 201));
  await flush(10);
  assert.doesNotMatch(env.appEl.innerHTML, /STALE_A_RESPONSE/);
  assert.doesNotMatch(env.appEl.innerHTML, /prop-a-late/);
  assert.match(env.appEl.innerHTML, /FRESH_B_RESPONSE/);

  // Simulate failed recomputation on lot B -> previous prop-b-fast must be cleared, NOT left actionable!
  env.appEl.dispatchClick({ "data-action": "propose-recovery", "data-lot-id": "lot-b" });
  await flush(10);
  assert.doesNotMatch(env.appEl.innerHTML, /prop-b-fast/);
  assert.doesNotMatch(env.appEl.innerHTML, /FRESH_B_RESPONSE/);
  assert.doesNotMatch(env.appEl.innerHTML, /data-action="approve-recovery"/);
  assert.match(env.appEl.innerHTML, /Simulated optimizer failure/);
});

test("Mandatory #4 (P3-09): Audit entry refetches same ID, expiry disables controls, and TTS status disagreement reconciles & locks on refresh failure", async () => {
  const wsId = "ws-ctrl-4";
  const lotA = makeLot("lot-a", wsId);
  const futureExp = new Date(Date.now() + 10 * 60 * 1000).toISOString();
  const pastExp = new Date(Date.now() - 60 * 1000).toISOString();

  let getCount = 0;
  let serverMode = "awaiting";
  let approveCalls = 0;

  const env = installBrowserEnv({
    hash: "#home",
    fetchImpl: async (url, init = {}) => {
      const method = init.method || "GET";
      if (url === "/api/sessions/me") {
        return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo_isolated", expires_at: "2026-12-25T10:00:00Z" });
      }
      if (url === "/api/harvests") return jsonResponse([lotA]);
      if (url === "/api/buyers") return jsonResponse([]);
      if (url === "/api/orders") return jsonResponse([]);
      if (method === "GET" && url === "/api/recovery/prop-r") {
        getCount += 1;
        if (serverMode === "awaiting") {
          return jsonResponse(
            makeProposal({ id: "prop-r", wsId, lotId: "lot-a", status: "awaiting_farmer_approval", expiresAt: futureExp, allocs: [PENDING_10KG_ALLOC] })
          );
        }
        if (serverMode === "fail") {
          return jsonResponse({ detail: "Server temporarily unreachable" }, 503);
        }
        return jsonResponse(
          makeProposal({
            id: "prop-r",
            wsId,
            lotId: "lot-a",
            status: "expired",
            expiresAt: pastExp,
            allocs: [PENDING_10KG_ALLOC],
            confirmed: "0.00",
            projected: "0.00",
            explanationEn: "AUTHORITATIVE_EXPIRED_FROM_SERVER",
          })
        );
      }
      if (method === "POST" && url === "/api/voice/tts") {
        return jsonResponse({
          proposal_id: "prop-r",
          proposal_status: "expired",
          language: "bn-IN",
          text: "TTS_EXPIRED_AUTHORITATIVE_TEXT",
          spoken_text: "TTS_EXPIRED_AUTHORITATIVE_TEXT",
          tts_status: "unavailable",
          fallback_to_text: true,
          fallback_reason: "tts_disabled",
          audio: null,
        });
      }
      if (method === "POST" && url === "/api/recovery/prop-r/approve") {
        approveCalls += 1;
        return jsonResponse({ detail: "expired" }, 409);
      }
      return jsonResponse({ detail: "unexpected" }, 500);
    },
  });

  env.sessionStorage.setItem(
    "bloomreserve_proposals_v1",
    JSON.stringify({ [wsId]: { "lot-a": { proposalId: "prop-r", lotId: "lot-a", workspaceId: wsId } } })
  );

  await import(`../src/js/app.js?case=p309_tts_audit_${Date.now()}`);
  await flush(12);
  assert.equal(getCount, 1);

  // Trigger TTS status disagreement (memory says awaiting, TTS says expired) while refresh FAILS.
  serverMode = "fail";
  env.appEl.dispatchClick({ "data-action": "play-tts", "data-proposal-id": "prop-r", "data-tts-lang": "bn-IN" });
  await flush(14);

  // Refresh was attempted; because it failed, decision controls MUST be disabled and authoritative TTS text shown.
  assert.equal(getCount, 2);
  assert.match(env.appEl.innerHTML, /TTS_EXPIRED_AUTHORITATIVE_TEXT/);
  assert.match(env.appEl.innerHTML, /data-action="approve-recovery" data-proposal-id="prop-r" disabled/);
  assert.match(env.appEl.innerHTML, /data-action="reject-recovery" data-proposal-id="prop-r" disabled/);

  // Clicking approve while unreconciled must send zero approve POSTs.
  env.appEl.dispatchClick({ "data-action": "approve-recovery", "data-proposal-id": "prop-r" });
  await flush(6);
  assert.equal(approveCalls, 0);

  // Open audit for the SAME proposal ID — MUST refetch authoritative state (even though ID matches memory!).
  serverMode = "expired";
  env.appEl.dispatchClick({ "data-action": "open-audit", "data-proposal-id": "prop-r" });
  await flush(14);
  assert.equal(getCount, 3);
  assert.match(env.appEl.innerHTML, /AUTHORITATIVE_EXPIRED_FROM_SERVER/);
  assert.match(env.appEl.innerHTML, /Historical Standing Allocation \(Inactive\)/);
  assert.doesNotMatch(env.appEl.innerHTML, /Confirmed Platform Net/);
});

test("Mandatory #4b (P3-09): Client-expired awaiting proposal disables decision controls immediately and reconciles", async () => {
  const wsId = "ws-ctrl-exp";
  const lotA = makeLot("lot-a", wsId);
  const pastExp = new Date(Date.now() - 5000).toISOString();
  let getCount = 0;
  let approveCalls = 0;

  const env = installBrowserEnv({
    hash: "#home",
    fetchImpl: async (url, init = {}) => {
      const method = init.method || "GET";
      if (url === "/api/sessions/me") {
        return jsonResponse({ workspace_id: wsId, role: "farmer", mode: "demo_isolated", expires_at: "2026-12-25T10:00:00Z" });
      }
      if (url === "/api/harvests") return jsonResponse([lotA]);
      if (url === "/api/buyers") return jsonResponse([]);
      if (url === "/api/orders") return jsonResponse([]);
      if (method === "GET" && url === "/api/recovery/prop-exp") {
        getCount += 1;
        // Simulate server still returning awaiting with past expires_at on first load, failing closed.
        return jsonResponse(
          makeProposal({ id: "prop-exp", wsId, lotId: "lot-a", status: "awaiting_farmer_approval", expiresAt: pastExp, allocs: [PENDING_10KG_ALLOC] })
        );
      }
      if (method === "POST" && url === "/api/recovery/prop-exp/approve") {
        approveCalls += 1;
        return jsonResponse({ detail: "expired" }, 409);
      }
      return jsonResponse({ detail: "unexpected" }, 500);
    },
  });

  env.sessionStorage.setItem(
    "bloomreserve_proposals_v1",
    JSON.stringify({ [wsId]: { "lot-a": { proposalId: "prop-exp", lotId: "lot-a", workspaceId: wsId } } })
  );

  await import(`../src/js/app.js?case=p309_client_exp_${Date.now()}`);
  await flush(14);
  assert.ok(getCount >= 2, `expected auto-reconcile refresh, got ${getCount}`);
  assert.match(env.appEl.innerHTML, /data-action="approve-recovery" data-proposal-id="prop-exp" disabled/);
  assert.match(env.appEl.innerHTML, /data-action="reject-recovery" data-proposal-id="prop-exp" disabled/);

  env.appEl.dispatchClick({ "data-action": "approve-recovery", "data-proposal-id": "prop-exp" });
  await flush(6);
  assert.equal(approveCalls, 0);
});

// Correction 01.1: exercise real event handlers, including clicks queued before a re-render.
async function bootRecoveryProbe(onRequest) {
  const wsId = "probe-ws";
  const lotId = "lot-a";
  const id = "prop-r";
  const pending = makeProposal({ id, wsId, lotId, allocs: [PENDING_10KG_ALLOC] });
  const calls = [];
  const env = installBrowserEnv({
    hash: "#home",
    fetchImpl: async (url, init = {}) => {
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "farmer" });
      if (url === "/api/harvests") return jsonResponse([makeLot(lotId, wsId)]);
      if (url === "/api/buyers" || url === "/api/orders") return jsonResponse([]);
      const op = url.split("/").pop();
      calls.push(op);
      return onRequest(op, pending, calls);
    },
  });
  env.sessionStorage.setItem(
    "bloomreserve_proposals_v1",
    JSON.stringify({ [wsId]: { [lotId]: { proposalId: id, lotId, workspaceId: wsId, trace: { marker: "ONLY_R" } } } })
  );
  await import(`../src/js/app.js?probe=${crypto.randomUUID()}`);
  await flush(14);
  return {
    calls,
    html: () => env.appEl.innerHTML,
    click: (action, pid = id) => env.appEl.dispatchClick({
      "data-action": action, "data-proposal-id": pid, "data-tts-lang": "bn-IN",
    }),
  };
}

test("P3-01: same-lot wrong ID cannot inherit trace or authorize actions on workspace load, approve or reject", async () => {
  for (const kind of ["load", "approve", "reject"]) {
    const ui = await bootRecoveryProbe((op, pending, calls) => {
      const wrong = { ...pending, id: "wrong-id", explanation_en: "WRONG_PLAN" };
      if (kind === "load") return jsonResponse(wrong);
      if (calls.length === 1) return jsonResponse(pending);
      if (op === kind) {
        // Even a plausible terminal outcome must have the requested ID.
        wrong.status = kind === "approve" ? "approved_executed" : "rejected_by_farmer";
        return jsonResponse(kind === "approve" ? { proposal: wrong } : wrong);
      }
      return jsonResponse({ detail: "offline" }, 503);
    });
    if (kind !== "load") ui.click(kind + "-recovery");
    await flush(14);
    assert.doesNotMatch(ui.html(), /wrong-id|WRONG_PLAN/);
    if (kind === "load") {
      ui.click("open-audit");
      await flush();
      assert.doesNotMatch(ui.html(), /ONLY_R|WRONG_PLAN|wrong-id/);
    }
    const controls = ui.html().match(/data-action="(?:approve-recovery|reject-recovery|play-tts)"[^>]*>/g) || [];
    assert.ok(controls.every(tag => tag.includes(" disabled")), kind);
    const before = ui.calls.length;
    for (const action of ["approve-recovery", "reject-recovery", "play-tts"]) ui.click(action, "wrong-id");
    await flush();
    assert.equal(ui.calls.length, before);
    assert.deepEqual(ui.calls, kind === "load" ? ["prop-r", "prop-r"] : ["prop-r", kind, "prop-r"]);
  }
});

test("P3-09: delayed approval survives TTS and audit clicks without losing the committed decision", async () => {
  const gate = deferred();
  let committed = false;
  const ui = await bootRecoveryProbe((op, p) => {
    if (op === "approve") return gate.promise;
    if (op === "tts") return jsonResponse({ proposal_id: p.id, proposal_status: p.status, text: "OLD_SPEECH", audio: null });
    return jsonResponse(committed ? { ...p, status: "approved_executed", confirmed_revenue_inr: "360.00", projected_standing_net_inr: "0.00" } : p);
  });
  ui.click("approve-recovery");
  await flush();
  const audioDisabled = ui.html().match(/data-action="play-tts"[^>]+>/)?.[0].includes("disabled");
  ui.click("play-tts");
  await flush();
  ui.click("open-audit");
  await flush();
  committed = true;
  gate.resolve(jsonResponse({ proposal: makeProposal({ id: "prop-r", wsId: "probe-ws", lotId: "lot-a", status: "approved_executed", confirmed: "360.00", projected: "0.00" }) }));
  await flush(24);
  assert.match(ui.html(), /Approved &amp; Executed/);
  assert.doesNotMatch(ui.html(), /Awaiting Farmer Approval|OLD_SPEECH/);
  assert.equal(audioDisabled, true);
  assert.equal(ui.calls.filter(x => x === "approve").length, 1);
  assert.ok(!ui.calls.includes("tts"));
});

test("P3-09: audit GET supersedes delayed speech and releases both audio controls", async () => {
  const gate = deferred();
  const ui = await bootRecoveryProbe((op, p, calls) => {
    if (op === "tts") return gate.promise;
    return jsonResponse(calls.length === 1 ? p : { ...p, status: "expired", explanation_en: "SERVER_EXPIRED" });
  });
  ui.click("play-tts");
  await flush();
  ui.click("open-audit");
  await flush(14);
  gate.resolve(jsonResponse({ proposal_id: "prop-r", proposal_status: "awaiting_farmer_approval", text: "OLD_SPEECH", audio: null }));
  await flush(12);
  assert.match(ui.html(), /SERVER_EXPIRED/);
  assert.doesNotMatch(ui.html(), /OLD_SPEECH/);
  const buttons = ui.html().match(/data-action="play-tts"[^>]+>/g);
  assert.equal(buttons.length, 2);
  assert.ok(buttons.every(b => !b.includes("disabled")));
});

test("P3-09: terminal TTS plus failed GET suppresses pending badge, active earnings and old trace in both views", async () => {
  const ui = await bootRecoveryProbe((op, p, calls) => {
    if (calls.length === 1) return jsonResponse(p);
    if (op === "tts") return jsonResponse({
      proposal_id: p.id, proposal_status: "expired", language: "bn-IN", text: "SERVER_EXPIRED", audio: null,
    });
    if (calls.length === 4) return jsonResponse(p); // stale audit read after failed refresh
    return jsonResponse({ detail: "offline" }, 503);
  });
  ui.click("play-tts");
  await flush(16);
  for (const view of ["home", "audit"]) {
    if (view === "audit") {
      ui.click("open-audit");
      await flush(14);
    }
    assert.match(ui.html(), />\s*Expired\s*</);
    assert.match(ui.html(), /SERVER_EXPIRED/);
    assert.match(ui.html(), /Could not refresh/);
    assert.ok(ui.html().match(/data-action="play-tts"[^>]*>/g).every(b => b.includes("disabled")));
    assert.doesNotMatch(ui.html(), /Awaiting Farmer Approval|Projected Standing Net|Confirmed Platform Net|₹360[.]00|ONLY_R|Pending plan explanation/);
  }
});

test("P3-09: ambiguous decisions reconcile by ID with a single mutation", async () => {
  for (const op of ["approve", "reject"]) {
    const status = op === "approve" ? "approved_executed" : "rejected_by_farmer";
    const ui = await bootRecoveryProbe((action, p, calls) => {
      if (action === op) throw new TypeError("response lost");
      return jsonResponse(calls.length === 1 ? p : { ...p, status, explanation_en: "COMMITTED_OUTCOME" });
    });
    ui.click(op + "-recovery");
    await flush(18);
    assert.deepEqual(ui.calls, ["prop-r", op, "prop-r"]);
    assert.match(ui.html(), /COMMITTED_OUTCOME/);
    assert.doesNotMatch(ui.html(), /data-action="approve-recovery"/);
  }
});

test("P3-09: a late pending workspace snapshot cannot reverse a committed approval", async () => {
  const ui = await bootRecoveryProbe((op, p) => {
    if (op === "approve") return jsonResponse({ proposal: {
      ...p, status: "approved_executed", confirmed_revenue_inr: "360.00",
      projected_standing_net_inr: "0.00", explanation_en: "DECISION_COMMITTED",
    } });
    return jsonResponse(p);
  });
  ui.click("approve-recovery");
  await flush(24);
  assert.match(ui.html(), /DECISION_COMMITTED/);
  assert.doesNotMatch(ui.html(), /Awaiting Farmer Approval|data-action="approve-recovery"/);
  assert.equal(ui.calls.filter(op => op === "approve").length, 1);
});

test("P3-09: newer audit GET wins even if the old GET fails last", async () => {
  const slow = deferred();
  const fast = deferred();
  const ui = await bootRecoveryProbe((op, p, calls) => {
    if (calls.length === 1) return jsonResponse(p);
    return calls.length === 2 ? slow.promise : fast.promise;
  });
  ui.click("open-audit");
  await flush();
  ui.click("play-tts");
  ui.click("refresh-proposal");
  await flush();
  assert.deepEqual(ui.calls, ["prop-r", "prop-r", "prop-r"]);
  fast.resolve(jsonResponse(makeProposal({
    id: "prop-r", wsId: "probe-ws", lotId: "lot-a", status: "expired", explanationEn: "LATEST_SNAPSHOT",
  })));
  await flush(12);
  slow.resolve(jsonResponse({ detail: "OLD_ERROR" }, 503));
  await flush(12);
  assert.match(ui.html(), /LATEST_SNAPSHOT/);
  assert.doesNotMatch(ui.html(), /OLD_ERROR|Awaiting Farmer Approval/);
  assert.doesNotMatch(ui.html(), /data-action="play-tts"[^>]+ disabled/);
});
