/**
 * 07 Harvests & Orders View — authoritative lists from /api/harvests and /api/orders.
 */
import {
  esc,
  fmtInr,
  fmtKg,
  fmtTime,
  orderBadgeClass,
  riskBadgeClass,
  toLocalDatetimeInputValue,
} from "../format.js";
import { getDict, tErrorKey, tFlower, tOrderStatus, tRisk, tStorage } from "../i18n.js";
import { icons } from "../icons.js";
import { formatOrderHarvestIdentity } from "../orders.js";

export function renderHarvestsOrders(state) {
  const d = getDict(state.lang);
  const tab = state.hoTab === "orders" ? "orders" : "harvests";
  const lots = state.harvests || [];
  const orders = state.orders || [];
  const buyersById = Object.fromEntries((state.buyers || []).map((b) => [b.id, b]));
  const lotsById = Object.fromEntries(lots.map((l) => [l.id, l]));
  const isFarmer = Boolean(state.session && state.session.role === "farmer");
  const isBuyer = Boolean(state.session && state.session.role === "buyer");
  const externalContacts = isFarmer
    ? (state.buyers || []).filter((b) => b.buyer_type === "external_farmer_contact")
    : [];
  const defaultDeadline = toLocalDatetimeInputValue(new Date(Date.now() + 6 * 3600 * 1000));
  const defaultExpiry = toLocalDatetimeInputValue(new Date(Date.now() + 4 * 3600 * 1000));
  const cd = state.contactFormDraft || { open: false, values: {}, errors: {}, summaryErrorKey: null };
  const cdVals = cd.values || {};
  const cdErrs = cd.errors || {};
  const cdVal = (key, fallback) =>
    cdVals[key] !== undefined && cdVals[key] !== null ? String(cdVals[key]) : fallback;
  const cdErrAttrs = (key) =>
    cdErrs[key] ? `aria-invalid="true" aria-describedby="ext-err-${key}"` : "";
  const cdErrHtml = (key) =>
    cdErrs[key]
      ? `<span id="ext-err-${key}" role="alert" class="font-label text-label-sm text-risk-high">${esc(tErrorKey(state.lang, cdErrs[key]))}</span>`
      : "";
  const extSummaryError = cd.summaryErrorKey
    ? tErrorKey(state.lang, cd.summaryErrorKey)
    : state.errors && state.errors.externalContact;

  return `<div class="flex flex-col gap-5">
    <div class="flex flex-wrap items-center justify-between gap-3 border-b border-outline/20 pb-3">
      <h1 class="${state.lang === "en" ? "font-display" : "font-headline"} text-headline-md text-primary">${esc(tab === "orders" ? d.hoOrders : d.hoHarvests)}</h1>
      <div role="tablist" class="inline-flex rounded-lg bg-surface-container p-1 border border-outline/30">
        <button type="button" role="tab" aria-selected="${tab === "harvests"}" data-action="ho-tab" data-tab="harvests"
          class="min-h-[48px] px-4 rounded-md font-label text-label-md ${tab === "harvests" ? "bg-primary text-on-primary" : "text-on-surface"}">
          ${esc(d.hoHarvests)} (${lots.length})
        </button>
        <button type="button" role="tab" aria-selected="${tab === "orders"}" data-action="ho-tab" data-tab="orders"
          class="min-h-[48px] px-4 rounded-md font-label text-label-md ${tab === "orders" ? "bg-primary text-on-primary" : "text-on-surface"}">
          ${esc(d.hoOrders)} (${orders.length})
        </button>
      </div>
    </div>

    ${
      tab === "harvests"
        ? `<section class="flex flex-col gap-4">
             ${
               lots.length === 0
                 ? `<div class="rounded-xl bg-surface-container p-6 text-center flex flex-col items-center gap-3">
                      <p class="font-body text-body-md text-on-surface">${esc(d.emptyHeading)}</p>
                      ${
                        isFarmer
                          ? `<button type="button" data-action="open-voice" data-mode="voice" class="min-h-[48px] px-5 rounded-md bg-primary text-on-primary font-label text-label-md">${esc(d.speakHarvest)}</button>`
                          : `<button type="button" data-action="farmer-only-prompt" class="min-h-[48px] px-5 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md">${esc(d.roleSwitchConfirmBtn)}</button>`
                      }
                    </div>`
                 : `<div class="grid grid-cols-1 md:grid-cols-2 gap-4">
                      ${lots
                        .map((lot) => {
                          const risk = lot.freshness_risk || "uncertain";
                          const thumbUrl = isFarmer && state.lotThumbnails ? state.lotThumbnails[lot.id] : null;
                          const thumbHtml =
                            typeof thumbUrl === "string" && thumbUrl.startsWith("data:image/jpeg;base64,")
                              ? `<img src="${esc(thumbUrl)}" alt="${esc(d.photoPreviewAlt)}" width="80" height="80" title="${esc(d.localThumbLabel)}" class="w-20 h-20 rounded-lg object-cover border border-outline/25 shrink-0">`
                              : `<div class="w-20 h-20 rounded-lg bg-surface border border-outline/25 flex flex-col items-center justify-center text-center px-1.5 text-on-surface-variant shrink-0" role="img" aria-label="${esc(d.noPhotoPreview)}">
                                   ${icons.camera("w-5 h-5 opacity-70")}
                                   <span class="font-label text-[11px] leading-tight mt-1">${esc(d.noPhotoPreview)}</span>
                                 </div>`;
                          return `<article class="rounded-xl bg-surface-container p-4 flex flex-col gap-3">
                            <div class="flex items-start gap-3">
                              ${thumbHtml}
                              <div class="min-w-0 flex-1">
                                <div class="flex flex-wrap items-center justify-between gap-2">
                                  <h2 class="font-headline text-title-lg text-on-surface">${esc(tFlower(state.lang, lot.flower_type))} — ${esc(fmtKg(lot.total_kg))}</h2>
                                  <span class="px-2.5 py-0.5 rounded-full font-label text-label-sm ${riskBadgeClass(risk)}">${esc(tRisk(state.lang, risk))}</span>
                                </div>
                                <span class="font-label text-label-sm text-on-surface block mt-0.5">${esc(lot.district || "—")} • ${esc(tStorage(state.lang, lot.storage_condition))}</span>
                                ${
                                  lot.min_acceptable_price_per_kg !== undefined
                                    ? `<span class="font-label text-label-sm text-on-surface-variant block tabular-nums">${esc(d.minSellingPriceLabel)}: ${esc(fmtInr(lot.min_acceptable_price_per_kg))}/kg • ${esc(d.fallbackNetPriceLabel)}: ${esc(fmtInr(lot.fallback_net_per_kg))}/kg</span>`
                                    : `<span class="font-label text-[11px] text-on-surface-variant block">${esc(d.buyerNoPhotoNote)}</span>`
                                }
                              </div>
                            </div>
                            <div class="grid grid-cols-3 gap-2 rounded-lg bg-surface p-3 text-center">
                              <div><span class="font-label text-label-sm text-on-surface-variant block">${esc(d.confirmed)}</span><span class="font-label text-label-md font-semibold text-risk-low tabular-nums">${esc(fmtKg(lot.confirmed_sold_kg))}</span></div>
                              <div><span class="font-label text-label-sm text-on-surface-variant block">${esc(d.available)}</span><span class="font-label text-label-md font-semibold text-primary tabular-nums">${esc(fmtKg(lot.available_kg))}</span></div>
                              <div><span class="font-label text-label-sm text-on-surface-variant block">${esc(d.externalPending)}</span><span class="font-label text-label-md font-semibold text-on-surface tabular-nums">${esc(fmtKg(lot.pending_external_offer_kg))}</span></div>
                            </div>
                            ${
                              isFarmer
                                ? `<div class="flex flex-wrap gap-2">
                                     <button type="button" data-action="open-inspect" data-lot-id="${esc(lot.id)}" class="min-h-[48px] flex-1 px-4 rounded-md bg-primary text-on-primary font-label text-label-md">${esc(d.inspectPhoto)}</button>
                                     <button type="button" data-action="propose-recovery-nav" data-lot-id="${esc(lot.id)}" class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md">${esc(d.runRecovery)}</button>
                                   </div>`
                                : `<div class="flex flex-wrap gap-2">
                                     <button type="button" data-action="nav" data-route="buyer" class="min-h-[48px] flex-1 px-4 rounded-md bg-primary text-on-primary font-label text-label-md">${esc(d.openBuyerPortal)}</button>
                                     <button type="button" data-action="farmer-only-prompt" class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md">${esc(d.farmerOnlyActionLabel)}</button>
                                   </div>`
                            }
                          </article>`;
                        })
                        .join("")}
                    </div>
                    ${
                      isFarmer
                        ? `<button type="button" data-action="open-voice" data-mode="voice" class="min-h-[48px] px-4 rounded-md border border-outline/30 bg-surface-container text-on-surface font-label text-label-md self-start inline-flex items-center gap-1.5">
                             ${icons.mic("w-4 h-4")}<span>${esc(d.addHarvest)}</span>
                           </button>`
                        : ""
                    }`
             }
             ${
               isFarmer
                 ? `<section class="border-t border-outline/20 pt-5 flex flex-col gap-4">
                      <div>
                        <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-primary">${esc(d.externalContactsTitle)} (${externalContacts.length})</h2>
                        <p class="font-label text-label-sm text-on-surface-variant">${esc(d.externalContactsSub)}</p>
                      </div>
                      ${
                        state.notices.externalContact
                          ? `<div role="status" class="rounded-lg bg-risk-low-container text-on-risk-low-container border border-risk-low p-3 font-label text-label-sm">${esc(state.notices.externalContact)}</div>`
                          : ""
                      }
                      ${
                        extSummaryError
                          ? `<div role="alert" class="rounded-lg bg-risk-high-container text-on-risk-high-container border border-risk-high p-3 font-label text-label-sm">${esc(extSummaryError)}</div>`
                          : ""
                      }
                      ${
                        externalContacts.length === 0
                          ? `<p class="font-label text-label-sm text-on-surface-variant">${esc(d.noExternalContacts)}</p>`
                          : `<div class="grid grid-cols-1 md:grid-cols-2 gap-3">
                               ${externalContacts
                                 .map(
                                   (c) => `<div class="rounded-xl bg-surface-container p-3.5 flex flex-col gap-1 font-label text-label-sm">
                                     <div class="flex items-center justify-between gap-2">
                                       <span class="font-semibold text-on-surface">${esc(c.name)}</span>
                                       <span class="text-on-surface-variant">${esc(tFlower(state.lang, c.flower_type))}</span>
                                     </div>
                                     <span class="text-on-surface-variant tabular-nums">${esc(c.phone || "—")} • ${esc(fmtInr(c.price_per_kg))}/kg • ${esc(fmtKg(c.remaining_capacity_kg))}</span>
                                   </div>`
                                 )
                                 .join("")}
                             </div>`
                      }
                      <details id="external-contact-details" ${cd.open ? "open" : ""} class="rounded-xl bg-surface-container p-4">
                        <summary class="font-label text-label-md font-semibold text-primary cursor-pointer min-h-[48px] flex items-center">${esc(d.addExternalContact)}</summary>
                        <form id="external-contact-form" class="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-3" novalidate>
                          <label class="flex flex-col gap-1">
                            <span class="font-label text-label-sm text-on-surface">${esc(d.buyerName)} *</span>
                            <input name="name" type="text" required placeholder="Contai Local Trader" value="${esc(cdVal("name", ""))}" ${cdErrAttrs("name")} class="w-full">
                            ${cdErrHtml("name")}
                          </label>
                          <label class="flex flex-col gap-1">
                            <span class="font-label text-label-sm text-on-surface">${esc(d.contactPhone)} *</span>
                            <input name="phone" type="tel" required placeholder="9876543210" value="${esc(cdVal("phone", ""))}" ${cdErrAttrs("phone")} class="w-full tabular-nums">
                            ${cdErrHtml("phone")}
                          </label>
                          <label class="flex flex-col gap-1">
                            <span class="font-label text-label-sm text-on-surface">${esc(d.flowerType)}</span>
                            <select name="flower_type" ${cdErrAttrs("flower_type")} class="w-full">
                              ${["marigold", "rose", "tuberose", "jasmine", "other"]
                                .map((ft) => `<option value="${ft}" ${cdVal("flower_type", "marigold") === ft ? "selected" : ""}>${esc(tFlower(state.lang, ft))}</option>`)
                                .join("")}
                            </select>
                            ${cdErrHtml("flower_type")}
                          </label>
                          <label class="flex flex-col gap-1">
                            <span class="font-label text-label-sm text-on-surface">${esc(d.maxCap)} *</span>
                            <input name="max_capacity_kg" type="number" step="0.001" min="0.001" required value="${esc(cdVal("max_capacity_kg", "30"))}" ${cdErrAttrs("max_capacity_kg")} class="w-full tabular-nums">
                            ${cdErrHtml("max_capacity_kg")}
                          </label>
                          <label class="flex flex-col gap-1">
                            <span class="font-label text-label-sm text-on-surface">${esc(d.offerPrice)} *</span>
                            <input name="price_per_kg" type="number" step="0.01" min="0" required value="${esc(cdVal("price_per_kg", "42.00"))}" ${cdErrAttrs("price_per_kg")} class="w-full tabular-nums">
                            ${cdErrHtml("price_per_kg")}
                          </label>
                          <label class="flex flex-col gap-1">
                            <span class="font-label text-label-sm text-on-surface">${esc(d.fixedTrip)}</span>
                            <input name="fixed_trip_cost" type="number" step="0.01" min="0" value="${esc(cdVal("fixed_trip_cost", "50.00"))}" ${cdErrAttrs("fixed_trip_cost")} class="w-full tabular-nums">
                            ${cdErrHtml("fixed_trip_cost")}
                          </label>
                          <label class="flex flex-col gap-1">
                            <span class="font-label text-label-sm text-on-surface">${esc(d.deadlineAt)}</span>
                            <input name="deadline_at" type="datetime-local" required value="${esc(cdVal("deadline_at", defaultDeadline))}" ${cdErrAttrs("deadline_at")} class="w-full">
                            ${cdErrHtml("deadline_at")}
                          </label>
                          <label class="flex flex-col gap-1">
                            <span class="font-label text-label-sm text-on-surface">${esc(d.expiresAt)}</span>
                            <input name="expires_at" type="datetime-local" required value="${esc(cdVal("expires_at", defaultExpiry))}" ${cdErrAttrs("expires_at")} class="w-full">
                            ${cdErrHtml("expires_at")}
                          </label>
                          <div class="sm:col-span-2">
                            <button type="submit" ${state.busy.externalContact ? "disabled" : ""}
                              class="min-h-[48px] px-5 rounded-md bg-primary text-on-primary font-label text-label-md disabled:opacity-60">
                              ${esc(d.addExternalContact)}
                            </button>
                          </div>
                        </form>
                      </details>
                    </section>`
                 : ""
             }
           </section>`
        : `<section class="flex flex-col gap-4">
             <div class="rounded-lg bg-surface-container border border-outline/25 p-3.5 font-label text-label-sm text-on-surface">
               ${esc(d.orderWorkflowGuide)}
             </div>
             ${
               state.errors.orders
                 ? `<div role="alert" class="rounded-lg bg-risk-high-container text-on-risk-high-container border border-risk-high p-3 font-label text-label-sm">${esc(state.errors.orders)}</div>`
                 : ""
             }
             ${
               orders.length === 0
                 ? `<div class="rounded-xl bg-surface-container p-6 text-center flex flex-col items-center gap-3">
                      <p class="font-body text-body-md text-on-surface">${esc(d.noOrdersYet)}</p>
                      <button type="button" data-action="nav" data-route="buyer" class="min-h-[48px] px-5 rounded-md bg-primary text-on-primary font-label text-label-md">${esc(d.openBuyerPortal)}</button>
                    </div>`
                 : orders
                     .map((order) => {
                       const buyer = buyersById[order.buyer_id];
                       const harvestId = formatOrderHarvestIdentity(order, lotsById, state.lang);
                       const isConfirmed = order.status === "platform_verified_confirmed";
                       const confirming = state.confirmCancelOrderId === order.id;
                       return `<article class="rounded-xl ${order.status === "cancelled" ? "bg-surface-container border-l-4 border-primary" : "bg-surface-container"} p-4 flex flex-col gap-2.5" data-order-id="${esc(order.id)}" data-harvest-lot-id="${esc(order.harvest_lot_id)}">
                         <div class="flex flex-wrap items-center justify-between gap-2">
                           <span class="font-label text-label-md font-semibold text-on-surface tabular-nums">${esc(fmtKg(order.quantity_kg))} • ${esc(buyer ? buyer.name : order.buyer_id.slice(0, 8))}</span>
                           <span class="px-2.5 py-0.5 rounded-full font-label text-label-sm ${orderBadgeClass(order.status)}">${esc(tOrderStatus(state.lang, order.status))}</span>
                         </div>
                         <span class="font-label text-label-sm text-on-surface block">${esc(harvestId.summary)}</span>
                         <p class="font-label text-label-sm text-on-surface-variant tabular-nums">
                           ${esc(fmtInr(order.unit_price))}/kg • ${esc(d.netLabel)} ${esc(fmtInr(order.expected_net_inr))} • ${esc(fmtTime(order.created_at))}
                         </p>
                         <details class="rounded-md bg-surface px-2.5 py-1.5 font-label text-label-sm text-on-surface-variant">
                           <summary class="cursor-pointer font-medium text-on-surface">${esc(d.viewDetails)}</summary>
                           <div class="mt-1.5 flex flex-col gap-0.5 break-all tabular-nums">
                             <span><strong>${esc(d.lotIdLabel)}:</strong> <code>${esc(harvestId.fullLotId)}</code></span>
                             <span><strong>${esc(d.orderIdLabel)}:</strong> <code>${esc(harvestId.fullOrderId)}</code></span>
                           </div>
                         </details>
                         ${
                           isConfirmed
                             ? isBuyer
                               ? confirming
                                 ? `<div class="rounded-lg bg-surface border border-risk-high p-3 flex flex-col gap-2">
                                      <span class="font-label text-label-sm font-semibold text-on-surface">${esc(d.cancelConfirmTitle(harvestId.confirmTarget))}</span>
                                      <div class="font-label text-label-sm text-on-surface-variant break-all tabular-nums flex flex-col gap-0.5">
                                        <span><strong>${esc(d.lotIdLabel)}:</strong> <code>${esc(harvestId.fullLotId)}</code></span>
                                        <span><strong>${esc(d.orderIdLabel)}:</strong> <code>${esc(harvestId.fullOrderId)}</code></span>
                                      </div>
                                      <span class="font-label text-label-sm text-on-surface">${esc(d.cancelNote)}</span>
                                      <div class="flex flex-wrap gap-2">
                                        <button type="button" data-action="cancel-order" data-order-id="${esc(order.id)}" ${state.busy.order ? "disabled" : ""}
                                          class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-sm disabled:opacity-60">${esc(d.confirmCancel)}</button>
                                        <button type="button" data-action="cancel-order-abort" ${state.busy.order ? "disabled" : ""} class="min-h-[48px] px-4 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-sm disabled:opacity-60">${esc(d.keepOrder)}</button>
                                      </div>
                                    </div>`
                                 : `<button type="button" data-action="cancel-order-prompt" data-order-id="${esc(order.id)}" ${state.busy.order ? "disabled" : ""}
                                      class="min-h-[48px] px-4 rounded-md bg-risk-high-container text-on-risk-high-container border border-risk-high font-label text-label-sm self-start disabled:opacity-60">${esc(d.cancelOrder)}</button>`
                               : `<button type="button" data-action="switch-to-buyer-orders" data-order-id="${esc(order.id)}" ${state.busy.role ? "disabled" : ""}
                                    class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/40 text-on-surface font-label text-label-sm self-start disabled:opacity-60">${esc(state.busy.role ? d.roleSwitching : d.switchToBuyerToCancel)}</button>`
                             : ""
                         }
                       </article>`;
                     })
                     .join("")
             }
           </section>`
    }
  </div>`;
}
