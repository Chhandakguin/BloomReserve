/**
 * Phase C — Targeted Regression Tests for External Local Contacts (BR04) & WhatsApp Sharing (BR08 / P3-15).
 */

import assert from "node:assert/strict";
import test from "node:test";

import { toLocalDatetimeInputValue } from "../src/js/format.js";
import {
  buildExternalContactPayload,
  buildWhatsAppOfferLink,
  normalizeWhatsAppPhone,
} from "../src/js/external_contacts.js";
import { renderExplainability } from "../src/js/views/explainability.js";
import { renderHarvestsOrders } from "../src/js/views/harvests.js";

test("P3-15: External contact builder enforces external_farmer_contact, auto_match_authorized=false, and phone validation", () => {
  assert.deepEqual(normalizeWhatsAppPhone("98765-43210"), {
    valid: true,
    digits: "919876543210",
    display: "+91 9876543210",
  });
  assert.equal(normalizeWhatsAppPhone("12345").valid, false);

  const futureLocal = toLocalDatetimeInputValue(new Date(Date.now() + 4 * 3600 * 1000));
  const built = buildExternalContactPayload({
    name: "Contai Local Trader",
    phone: "98765 43210",
    flower_type: "marigold",
    max_capacity_kg: "30",
    price_per_kg: "42.00",
    variable_cost_per_kg: "1.50",
    fixed_trip_cost: "50.00",
    deadline_at: futureLocal,
    expires_at: futureLocal,
  });

  assert.equal(built.ok, true);
  assert.equal(built.payload.buyer_type, "external_farmer_contact");
  assert.equal(built.payload.auto_match_authorized, false);
  assert.equal(built.payload.phone, "+919876543210");
  assert.equal(built.payload.max_capacity_kg, "30");
  assert.equal(built.payload.price_per_kg, "42.00");
});

test("P3-15: Buyer role isolation hides private external contacts and contact form", () => {
  const extContact = {
    id: "ext-1",
    name: "PRIVATE_LOCAL_TRADER",
    buyer_type: "external_farmer_contact",
    phone: "+919876543210",
    flower_type: "marigold",
    price_per_kg: "42.00",
    remaining_capacity_kg: "30.000",
  };

  const farmerHtml = renderHarvestsOrders({
    lang: "en",
    hoTab: "harvests",
    session: { workspace_id: "ws-ext", role: "farmer" },
    harvests: [],
    buyers: [extContact],
    orders: [],
    busy: {},
    errors: {},
    notices: {},
  });
  assert.ok(farmerHtml.includes("PRIVATE_LOCAL_TRADER"), "Farmer sees private external contacts");
  assert.ok(farmerHtml.includes('id="external-contact-form"'), "Farmer can register external contacts");

  const buyerHtml = renderHarvestsOrders({
    lang: "en",
    hoTab: "harvests",
    session: { workspace_id: "ws-ext", role: "buyer" },
    harvests: [],
    buyers: [extContact],
    orders: [],
    busy: {},
    errors: {},
    notices: {},
  });
  assert.ok(!buyerHtml.includes("PRIVATE_LOCAL_TRADER"), "Buyer must NEVER see farmer external contacts");
  assert.ok(!buyerHtml.includes('id="external-contact-form"'), "Buyer must NEVER see external contact form");
});

test("P3-15: Bengali WhatsApp link uses authoritative external allocation, encodes cleanly, and adds ₹0.00 confirmed revenue", () => {
  const lot = { id: "lot-w1", flower_type: "marigold", district: "Panskura" };
  const buyer = {
    id: "ext-b1",
    name: "কন্টাই ফুল ব্যবসায়ী",
    buyer_type: "external_farmer_contact",
    phone: "9876543210",
    flower_type: "marigold",
  };
  const alloc = {
    buyer_id: "ext-b1",
    buyer_name: "কন্টাই ফুল ব্যবসায়ী",
    buyer_type: "external_farmer_contact",
    revenue_classification: "unconfirmed_external_offer",
    q_i: "15.000",
    p_i: "42.00",
    net_inr: "580.00",
  };

  const share = buildWhatsAppOfferLink({ buyer, allocation: alloc, lot, lang: "bn" });
  assert.ok(share, "WhatsApp share payload constructed");
  assert.equal(share.phone, "919876543210");
  assert.ok(share.url.startsWith("https://wa.me/919876543210?text="));
  const decoded = decodeURIComponent(share.url.split("?text=")[1]);
  assert.ok(decoded.includes("গাঁদা"), "Bengali flower name included");
  assert.ok(decoded.includes("15 kg"), "Authoritative allocation quantity included");
  assert.ok(decoded.includes("₹42.00"), "Authoritative allocation price included");
  assert.ok(decoded.includes("Panskura"), "District included");
  assert.ok(decoded.includes("ক্রেতার সম্মতির অপেক্ষায়"), "Explicitly states awaiting buyer confirmation");

  // Explainability view renders explicit share button with ₹0.00 confirmed revenue
  const auditHtml = renderExplainability({
    lang: "bn",
    session: { workspace_id: "ws-w1", role: "farmer" },
    selectedLotId: "lot-w1",
    activeProposal: {
      id: "prop-w1",
      workspace_id: "ws-w1",
      harvest_lot_id: "lot-w1",
      status: "approved_executed",
      allocations_json: [alloc],
      confirmed_revenue_inr: "0.00",
      projected_standing_net_inr: "0.00",
      unconfirmed_external_offer_net_inr: "580.00",
      fallback_remaining_kg: "0.000",
      fallback_net_inr: "0.00",
      total_net_inr: "580.00",
      expires_at: new Date(Date.now() + 600_000).toISOString(),
    },
    busy: {},
    errors: {},
    notices: {},
  });

  assert.ok(auditHtml.includes('data-action="share-whatsapp"'), "Explicit WhatsApp share button rendered");
  assert.ok(auditHtml.includes("ক্রেতার সম্মতির অপেক্ষায়"), "Offer labelled awaiting buyer confirmation");
  assert.match(auditHtml, /নিশ্চিত অর্ডার<\/span><span[^>]*>₹0\.00<\/span>/, "Confirmed revenue remains ₹0.00");
});
