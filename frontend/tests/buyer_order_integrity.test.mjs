/**
 * Batch 3 — Targeted Regression Tests for Buyer Order Integrity (P3-06, P3-10).
 */

import assert from "node:assert/strict";
import test from "node:test";

import { getDict } from "../src/js/i18n.js";
import { formatStructuredOrderConflict, isBuyerEligibleForLot } from "../src/js/orders.js";

function createStorageMock() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(String(k), String(v)),
    removeItem: (k) => map.delete(String(k)),
    clear: () => map.clear(),
  };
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

const FUTURE_ISO = () => new Date(Date.now() + 4 * 3600 * 1000).toISOString();
const PAST_ISO = () => new Date(Date.now() - 3600 * 1000).toISOString();

let bootSeq = 0;

async function bootBuyerApp({ fetchImpl, initialHash = "#buyer" }) {
  const ls = createStorageMock();
  ls.setItem("bloomreserve_prefs_v1", JSON.stringify({ lang: "en", onboarded: true, audioEnabled: true }));
  const ss = createStorageMock();
  const appListeners = new Map();
  let placeOrderForms = [];

  function parseForms(html) {
    placeOrderForms = [];
    const orderRe = /<form class="place-order-form[^"]*" data-lot-id="([^"]+)" data-lot-version="([^"]+)"[^>]*>([\s\S]*?)<\/form>/g;
    let m;
    while ((m = orderRe.exec(html)) !== null) {
      const [, lotId, lotVersion, inner] = m;
      const fListeners = new Map();
      const fields = new Map();
      const unavailOpt = inner.match(/<option value="" selected disabled>/);
      const selOpt = inner.match(/<option value="([^"]+)" data-buyer-version="([^"]+)" selected>/);
      const firstOpt = inner.match(/<option value="([^"]+)" data-buyer-version="([^"]+)"/);
      if (unavailOpt) {
        fields.set("buyer_id", { name: "buyer_id", value: "", optAttrs: {} });
      } else {
        const opt = selOpt || firstOpt;
        if (opt) fields.set("buyer_id", { name: "buyer_id", value: opt[1], optAttrs: { "data-buyer-version": opt[2] } });
      }
      const qtyM = inner.match(/name="quantity_kg"[^>]*value="([^"]*)"/);
      if (qtyM) fields.set("quantity_kg", { name: "quantity_kg", value: qtyM[1] });
      const form = {
        _inner: inner,
        getAttribute: (k) => ({ "data-lot-id": lotId, "data-lot-version": lotVersion }[k] ?? null),
        addEventListener(t, fn) {
          if (!fListeners.has(t)) fListeners.set(t, []);
          fListeners.get(t).push(fn);
        },
        setField(name, value, extra = {}) {
          fields.set(name, { name, value, ...extra });
          for (const fn of fListeners.get("input") || []) fn({ target: { name, value, ...extra } });
          for (const fn of fListeners.get("change") || []) fn({ target: { name, value, ...extra } });
        },
        querySelector(sel) {
          const nm = sel.match(/name='([^']+)'/)?.[1];
          const f = fields.get(nm);
          if (sel.startsWith("select")) {
            const val = f ? f.value : "";
            return {
              value: val,
              selectedIndex: 0,
              options: [{ value: val, getAttribute: (k) => (f?.optAttrs?.[k] ? String(f.optAttrs[k]) : null) }],
            };
          }
          return { value: f ? f.value : "" };
        },
        submit() {
          for (const fn of fListeners.get("submit") || []) fn({ preventDefault() {}, currentTarget: this });
        },
      };
      placeOrderForms.push(form);
    }
  }

  let html = "";
  const appEl = {
    get innerHTML() {
      return html;
    },
    set innerHTML(v) {
      html = String(v);
      parseForms(html);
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
  };

  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.fetch = fetchImpl;
  Object.defineProperty(globalThis, "navigator", { value: { onLine: true, mediaDevices: {} }, configurable: true, writable: true });
  globalThis.document = {
    documentElement: { lang: "en" },
    getElementById: (id) => (id === "app" ? appEl : null),
    querySelectorAll: (sel) => (sel === ".place-order-form" ? placeOrderForms : []),
  };
  globalThis.window = { location: { hash: initialHash }, scrollTo: () => {}, addEventListener: () => {} };

  bootSeq += 1;
  await import(`../src/js/app.js?batch3=${bootSeq}`);
  await flush(16);
  return { appEl, getOrderForms: () => placeOrderForms };
}

test("P3-06: 10 kg buyer defaults to 10 (never 40), excludes expired/exhausted demands, and preserves entered qty on buyer switch", async () => {
  const wsId = "ws-p306-cap";
  const lot1 = {
    id: "lot-100kg-aaaa",
    workspace_id: wsId,
    flower_type: "marigold",
    total_kg: "100.000",
    available_kg: "100.000",
    district: "Panskura",
    version: 1,
  };
  const buyer10 = {
    id: "b-10kg",
    name: "TenKg Hub",
    buyer_type: "standing_platform",
    flower_type: "marigold",
    price_per_kg: "50.00",
    max_capacity_kg: "10.000",
    remaining_capacity_kg: "10.000",
    deadline_at: FUTURE_ISO(),
    expires_at: FUTURE_ISO(),
    is_active: true,
    version: 1,
  };
  const buyer30 = {
    id: "b-30kg",
    name: "ThirtyKg Hub",
    buyer_type: "standing_platform",
    flower_type: "marigold",
    price_per_kg: "48.00",
    max_capacity_kg: "30.000",
    remaining_capacity_kg: "30.000",
    deadline_at: FUTURE_ISO(),
    expires_at: FUTURE_ISO(),
    is_active: true,
    version: 2,
  };
  const buyerExpired = { ...buyer30, id: "b-expired", name: "Expired Hub", expires_at: PAST_ISO() };
  const buyerExhausted = { ...buyer30, id: "b-exhausted", name: "Exhausted Hub", remaining_capacity_kg: "0.000" };
  const buyerDeadlinePast = { ...buyer30, id: "b-dl-past", name: "Late Hub", deadline_at: PAST_ISO() };

  // Unit check on eligibility helper
  assert.equal(isBuyerEligibleForLot(buyerExpired, lot1), false);
  assert.equal(isBuyerEligibleForLot(buyerExhausted, lot1), false);
  assert.equal(isBuyerEligibleForLot(buyerDeadlinePast, lot1), false);
  assert.equal(isBuyerEligibleForLot(buyer10, lot1), true);

  let orderPosts = 0;

  const env = await bootBuyerApp({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "buyer", mode: "demo" });
      if (url === "/api/harvests") return jsonResponse([lot1]);
      if (url === "/api/buyers") return jsonResponse([buyer10, buyer30, buyerExpired, buyerExhausted, buyerDeadlinePast]);
      if (url === "/api/orders" && method === "GET") return jsonResponse([]);
      if (url === "/api/orders" && method === "POST") {
        orderPosts += 1;
        return jsonResponse({ id: "ord-unexpected" }, 201);
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  // 1. Default quantity for 10 kg buyer on 100 kg lot MUST be 10 (never 40)
  const formHtml = env.getOrderForms()[0]._inner;
  assert.ok(formHtml.includes('max="10" required value="10"'), "Default qty must be min(40, 10) = 10");
  assert.ok(!formHtml.includes("Expired Hub"), "Expired buyer excluded from order form");
  assert.ok(!formHtml.includes("Exhausted Hub"), "Exhausted buyer excluded from order form");
  assert.ok(!formHtml.includes("Late Hub"), "Deadline-passed buyer excluded from order form");

  // 2. Switch to 30 kg buyer, enter 25 kg, then switch back to 10 kg buyer
  env.getOrderForms()[0].setField("buyer_id", "b-30kg", { optAttrs: { "data-buyer-version": "2" } });
  env.getOrderForms()[0].setField("quantity_kg", "25");
  env.getOrderForms()[0].setField("buyer_id", "b-10kg", { optAttrs: { "data-buyer-version": "1" } });
  await flush(8);

  // Quantity 25 MUST be preserved (never silently mutated), allowed max 10 shown, submit disabled!
  assert.ok(env.appEl.innerHTML.includes('value="25"'), "Entered 25 kg preserved across buyer change");
  assert.ok(env.appEl.innerHTML.includes("Allowed max: 10 kg"), "Allowed max 10 kg displayed");
  assert.ok(env.appEl.innerHTML.includes("Quantity exceeds the allowed maximum of 10 kg"), "Localized error displayed");
  assert.ok(/<button type="submit" disabled/.test(env.appEl.innerHTML), "Submit button disabled for invalid qty");

  // Programmatic submit attempt sends 0 POSTs
  env.getOrderForms()[0].submit();
  await flush(8);
  assert.equal(orderPosts, 0, "Invalid quantity must send 0 order POSTs");
});

test("P3-06: Structured 409 conflicts produce distinct actionable messages, preserve unsent input, and never auto-retry", async () => {
  const dEn = getDict("en");
  const dBn = getDict("bn");

  const capMsg = formatStructuredOrderConflict(
    { detail: { message: "Insufficient remaining capacity", reasons: ["insufficient_buyer_capacity"] } },
    dEn
  );
  const verMsg = formatStructuredOrderConflict(
    { detail: { message: "Harvest lot version mismatch", reasons: ["lot_version_mismatch"] } },
    dEn
  );
  const expMsg = formatStructuredOrderConflict(
    { detail: { message: "Buyer standing demand has expired", reasons: ["buyer_demand_expired"] } },
    dEn
  );
  const commMsg = formatStructuredOrderConflict(
    { detail: { message: "Below floor", reasons: ["below_min_acceptable_price"] } },
    dEn
  );
  const bnVerMsg = formatStructuredOrderConflict(
    { detail: { message: "Harvest lot version mismatch", reasons: ["lot_version_mismatch"] } },
    dBn
  );

  assert.notEqual(capMsg, verMsg);
  assert.notEqual(verMsg, expMsg);
  assert.notEqual(expMsg, commMsg);
  assert.ok(capMsg.includes("remaining capacity"));
  assert.ok(verMsg.includes("Harvest lot changed"));
  assert.ok(expMsg.includes("expired"));
  assert.ok(commMsg.includes("commercial terms") && !commMsg.includes("₹"), "Must preserve private farmer pricing");
  assert.ok(bnVerMsg.includes("ফসলের তথ্য বদলে গেছে"));

  // Handler-level 409 check: refreshes authoritative data, preserves unsent input, sends ZERO auto-retries
  const wsId = "ws-p306-409";
  let lotVersion = 1;
  let orderPosts = 0;
  let harvestsGets = 0;

  const env = await bootBuyerApp({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "buyer", mode: "demo" });
      if (url === "/api/harvests") {
        harvestsGets += 1;
        return jsonResponse([
          {
            id: "lot-conflict-1",
            workspace_id: wsId,
            flower_type: "marigold",
            total_kg: "100.000",
            available_kg: "100.000",
            district: "Panskura",
            version: lotVersion,
          },
        ]);
      }
      if (url === "/api/buyers") {
        return jsonResponse([
          {
            id: "b-1",
            name: "Hub A",
            buyer_type: "standing_platform",
            flower_type: "marigold",
            price_per_kg: "50.00",
            max_capacity_kg: "50.000",
            remaining_capacity_kg: "50.000",
            deadline_at: FUTURE_ISO(),
            expires_at: FUTURE_ISO(),
            is_active: true,
            version: 1,
          },
        ]);
      }
      if (url === "/api/orders" && method === "GET") return jsonResponse([]);
      if (url === "/api/orders" && method === "POST") {
        orderPosts += 1;
        lotVersion = 2; // Server version moved on
        return jsonResponse(
          { detail: { message: "Harvest lot version mismatch", reasons: ["lot_version_mismatch"] } },
          409
        );
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  env.getOrderForms()[0].setField("quantity_kg", "18");
  env.getOrderForms()[0].submit();
  await flush(16);

  assert.equal(orderPosts, 1, "409 conflict must NEVER auto-retry order POST");
  assert.ok(harvestsGets >= 2, "Authoritative workspace data must be refreshed after 409");
  assert.ok(env.appEl.innerHTML.includes("Harvest lot changed on the server"), "Actionable 409 message displayed");
  assert.ok(env.appEl.innerHTML.includes('value="18"'), "User's unsent 18 kg input preserved after 409 refresh");
});

test("P3-10: Two identical 40 kg orders for different harvests are distinguishable and cancellation affects only the chosen order", async () => {
  const wsId = "ws-p310-cancel";
  const lotAlpha = {
    id: "aaaa1111-0000-0000-0000-000000000001",
    workspace_id: wsId,
    flower_type: "marigold",
    total_kg: "100.000",
    available_kg: "60.000",
    district: "Panskura",
    version: 1,
  };
  const lotBeta = {
    id: "bbbb2222-0000-0000-0000-000000000002",
    workspace_id: wsId,
    flower_type: "rose",
    total_kg: "100.000",
    available_kg: "60.000",
    district: "Jalpaiguri",
    version: 1,
  };
  const buyer = {
    id: "buyer-shared",
    name: "Shared Wholesale Hub",
    buyer_type: "standing_platform",
    flower_type: "marigold",
    price_per_kg: "50.00",
    max_capacity_kg: "100.000",
    remaining_capacity_kg: "20.000",
    deadline_at: FUTURE_ISO(),
    expires_at: FUTURE_ISO(),
    is_active: true,
    version: 1,
  };
  const orders = [
    {
      id: "ord-alpha",
      harvest_lot_id: lotAlpha.id,
      buyer_id: buyer.id,
      quantity_kg: "40.000",
      unit_price: "50.00",
      expected_net_inr: "1800.00",
      status: "platform_verified_confirmed",
      created_at: "2026-12-24T10:00:00Z",
    },
    {
      id: "ord-beta",
      harvest_lot_id: lotBeta.id,
      buyer_id: buyer.id,
      quantity_kg: "40.000",
      unit_price: "50.00",
      expected_net_inr: "1800.00",
      status: "platform_verified_confirmed",
      created_at: "2026-12-24T10:00:00Z",
    },
  ];
  const cancelledIds = [];

  const env = await bootBuyerApp({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "buyer", mode: "demo" });
      if (url === "/api/harvests") return jsonResponse([lotAlpha, lotBeta]);
      if (url === "/api/buyers") return jsonResponse([buyer]);
      if (url === "/api/orders" && method === "GET") return jsonResponse(orders);
      if (url.startsWith("/api/orders/") && url.endsWith("/cancel") && method === "POST") {
        const oid = url.split("/")[3];
        cancelledIds.push(oid);
        const ord = orders.find((o) => o.id === oid);
        if (ord) ord.status = "cancelled";
        return jsonResponse({ order: ord, harvest_lot: oid === "ord-beta" ? lotBeta : lotAlpha, recovery_proposal: null });
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  // 1. Both 40 kg orders are visually distinguishable by flower, district, and short lot reference
  assert.ok(env.appEl.innerHTML.includes("Marigold • Panskura • Lot #aaaa1111"), "Order Alpha shows harvest identity");
  assert.ok(env.appEl.innerHTML.includes("Rose • Jalpaiguri • Lot #bbbb2222"), "Order Beta shows harvest identity");

  // 2. Prompt cancel on ord-beta -> confirmation repeats exact harvest identity & quantity
  env.appEl.dispatchClick("cancel-order-prompt", { "data-order-id": "ord-beta" });
  await flush(8);
  assert.ok(
    env.appEl.innerHTML.includes("Cancel order: 40 kg — Rose (Jalpaiguri, Lot #bbbb2222)"),
    "Confirmation repeats exact harvest identity and quantity"
  );
  assert.ok(
    !env.appEl.innerHTML.includes("Cancel order: 40 kg — Marigold"),
    "Confirmation must not appear on ord-alpha"
  );

  // 3. Confirm cancellation -> cancels ONLY ord-beta; ord-alpha remains confirmed
  env.appEl.dispatchClick("cancel-order", { "data-order-id": "ord-beta" });
  await flush(16);
  assert.deepEqual(cancelledIds, ["ord-beta"], "Cancellation must target ONLY ord-beta");
  assert.equal(orders.find((o) => o.id === "ord-alpha").status, "platform_verified_confirmed");
  assert.equal(orders.find((o) => o.id === "ord-beta").status, "cancelled");
});

test("P3-06 (Phase A): Select B, enter 9.221 kg, 409 + B capacity drops to 0 -> no auto-select of A; only explicit A permits POST", async () => {
  const wsId = "ws-p306-explicit";
  const lot1 = {
    id: "lot-exp-1",
    workspace_id: wsId,
    flower_type: "marigold",
    total_kg: "100.000",
    available_kg: "100.000",
    district: "Panskura",
    version: 1,
  };
  let bCap = "20.000";
  let bVer = 1;
  const posted = [];

  const env = await bootBuyerApp({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "buyer", mode: "demo" });
      if (url === "/api/harvests") return jsonResponse([lot1]);
      if (url === "/api/buyers") {
        return jsonResponse([
          {
            id: "buyer-A",
            name: "Hub A",
            buyer_type: "standing_platform",
            flower_type: "marigold",
            price_per_kg: "48.00",
            max_capacity_kg: "50.000",
            remaining_capacity_kg: "50.000",
            deadline_at: FUTURE_ISO(),
            expires_at: FUTURE_ISO(),
            is_active: true,
            version: 4,
          },
          {
            id: "buyer-B",
            name: "Hub B",
            buyer_type: "standing_platform",
            flower_type: "marigold",
            price_per_kg: "52.00",
            max_capacity_kg: "20.000",
            remaining_capacity_kg: bCap,
            deadline_at: FUTURE_ISO(),
            expires_at: FUTURE_ISO(),
            is_active: true,
            version: bVer,
          },
        ]);
      }
      if (url === "/api/orders" && method === "GET") return jsonResponse([]);
      if (url === "/api/orders" && method === "POST") {
        const body = JSON.parse(opts.body);
        posted.push(body);
        if (posted.length === 1) {
          // Server rejects B with 409 and B's capacity is now exhausted!
          bCap = "0.000";
          bVer = 2;
          return jsonResponse(
            { detail: { message: "Insufficient buyer capacity", reasons: ["insufficient_buyer_capacity"] } },
            409
          );
        }
        return jsonResponse({ id: "ord-a-ok", ...body }, 201);
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  // 1. Explicitly select B and enter 9.221 kg, then submit -> 409 + B capacity drops to 0
  env.getOrderForms()[0].setField("buyer_id", "buyer-B", { optAttrs: { "data-buyer-version": "1" } });
  env.getOrderForms()[0].setField("quantity_kg", "9.221");
  env.getOrderForms()[0].submit();
  await flush(16);

  assert.equal(posted.length, 1);
  assert.equal(posted[0].buyer_id, "buyer-B");
  assert.equal(posted[0].quantity_kg, "9.221");

  // 2. After refresh with B at 0 capacity: A MUST NOT be auto-selected; placeholder shown; 9.221 preserved; submit disabled!
  const formHtml = env.getOrderForms()[0]._inner;
  assert.ok(formHtml.includes('<option value="" selected disabled>'), "Unavailable placeholder must be selected");
  assert.ok(!formHtml.includes('value="buyer-A" data-buyer-version="4" selected'), "Must NOT auto-select buyer-A");
  assert.ok(formHtml.includes('value="9.221"'), "Entered 9.221 kg must be preserved");
  assert.ok(/<button type="submit" disabled/.test(formHtml), "Submit button must be disabled until explicit selection");

  // Submitting while placeholder is active must send 0 additional POSTs
  env.getOrderForms()[0].submit();
  await flush(10);
  assert.equal(posted.length, 1, "No POST permitted while selected buyer is unavailable");

  // 3. Explicitly select buyer-A -> now POST succeeds with buyer-A and preserved 9.221 kg!
  env.getOrderForms()[0].setField("buyer_id", "buyer-A", { optAttrs: { "data-buyer-version": "4" } });
  await flush(8);
  env.getOrderForms()[0].submit();
  await flush(16);
  assert.equal(posted.length, 2);
  assert.equal(posted[1].buyer_id, "buyer-A");
  assert.equal(posted[1].quantity_kg, "9.221");
  assert.equal(posted[1].expected_buyer_version, 4);
});

test("P3-10 (Phase A): Shared 8-char lot UUID prefix and duplicate orders on same lot have unique full-ID confirmations", async () => {
  const wsId = "ws-p310-fullid";
  const lot1 = {
    id: "deadbeef-0000-0000-0000-000000000001",
    workspace_id: wsId,
    flower_type: "marigold",
    total_kg: "100.000",
    available_kg: "20.000",
    district: "Panskura",
    version: 1,
  };
  const lot2 = {
    id: "deadbeef-0000-0000-0000-000000000002",
    workspace_id: wsId,
    flower_type: "marigold",
    total_kg: "100.000",
    available_kg: "60.000",
    district: "Panskura",
    version: 1,
  };
  const buyer = {
    id: "b-shared",
    name: "Wholesale Hub",
    buyer_type: "standing_platform",
    flower_type: "marigold",
    price_per_kg: "50.00",
    max_capacity_kg: "200.000",
    remaining_capacity_kg: "80.000",
    deadline_at: FUTURE_ISO(),
    expires_at: FUTURE_ISO(),
    is_active: true,
    version: 1,
  };
  const orders = [
    {
      id: "ord-full-0000-0000-000000000001",
      harvest_lot_id: lot1.id,
      buyer_id: buyer.id,
      quantity_kg: "40.000",
      unit_price: "50.00",
      expected_net_inr: "1800.00",
      status: "platform_verified_confirmed",
      created_at: "2026-12-24T10:00:00Z",
    },
    {
      id: "ord-full-0000-0000-000000000002",
      harvest_lot_id: lot1.id,
      buyer_id: buyer.id,
      quantity_kg: "40.000",
      unit_price: "50.00",
      expected_net_inr: "1800.00",
      status: "platform_verified_confirmed",
      created_at: "2026-12-24T10:01:00Z",
    },
    {
      id: "ord-full-0000-0000-000000000003",
      harvest_lot_id: lot2.id,
      buyer_id: buyer.id,
      quantity_kg: "40.000",
      unit_price: "50.00",
      expected_net_inr: "1800.00",
      status: "platform_verified_confirmed",
      created_at: "2026-12-24T10:02:00Z",
    },
  ];
  const cancelledIds = [];

  const env = await bootBuyerApp({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (url === "/api/sessions/me") return jsonResponse({ workspace_id: wsId, role: "buyer", mode: "demo" });
      if (url === "/api/harvests") return jsonResponse([lot1, lot2]);
      if (url === "/api/buyers") return jsonResponse([buyer]);
      if (url === "/api/orders" && method === "GET") return jsonResponse(orders);
      if (url.startsWith("/api/orders/") && url.endsWith("/cancel") && method === "POST") {
        const oid = url.split("/")[3];
        cancelledIds.push(oid);
        const o = orders.find((x) => x.id === oid);
        if (o) o.status = "cancelled";
        return jsonResponse({ order: o, harvest_lot: lot1, recovery_proposal: null });
      }
      throw new Error(`Unexpected fetch: ${method} ${url}`);
    },
  });

  // 1. Expandable details expose full lot IDs and full order IDs
  assert.ok(env.appEl.innerHTML.includes(lot1.id));
  assert.ok(env.appEl.innerHTML.includes(lot2.id));
  assert.ok(env.appEl.innerHTML.includes("ord-full-0000-0000-000000000001"));
  assert.ok(env.appEl.innerHTML.includes("ord-full-0000-0000-000000000002"));
  assert.ok(env.appEl.innerHTML.includes("ord-full-0000-0000-000000000003"));

  // 2. Prompt cancel on ord-2 (same lot1 as ord-1) -> confirmation includes full lot1 ID and full ord-2 ID
  env.appEl.dispatchClick("cancel-order-prompt", { "data-order-id": "ord-full-0000-0000-000000000002" });
  await flush(8);
  const confirmBox = env.appEl.innerHTML.match(/<div class="rounded-lg bg-surface border border-risk-high[\s\S]*?<\/div>\s*<\/div>/)?.[0] || "";
  assert.ok(confirmBox.includes(lot1.id), "Confirmation dialog must include full lot ID");
  assert.ok(confirmBox.includes("ord-full-0000-0000-000000000002"), "Confirmation dialog must include full order ID");
  assert.ok(!confirmBox.includes("ord-full-0000-0000-000000000001"), "Confirmation must not show other order ID");

  // 3. Confirm cancel -> only ord-2 receives cancellation POST
  env.appEl.dispatchClick("cancel-order", { "data-order-id": "ord-full-0000-0000-000000000002" });
  await flush(14);
  assert.deepEqual(cancelledIds, ["ord-full-0000-0000-000000000002"]);
});
