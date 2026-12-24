/**
 * 08 Buyer Portal View — real demo role switch, standing demand CRUD, real order placement & cancellation.
 * Strictly honors backend role boundaries (buyer creates/edits `standing_platform`, never sees private reserve pricing).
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
import { getDict, tFlower, tOrderStatus, tRisk } from "../i18n.js";
import { icons } from "../icons.js";
import {
  computeOrderLimits,
  formatOrderHarvestIdentity,
  getEligibleBuyersForLot,
  validateOrderQuantity,
} from "../orders.js";

export function renderBuyer(state) {
  const d = getDict(state.lang);
  const isBuyer = state.session && state.session.role === "buyer";
  const lots = state.harvests || [];
  const buyers = (state.buyers || []).filter((b) => b.buyer_type === "standing_platform");
  const orders = state.orders || [];
  const defaultDeadline = toLocalDatetimeInputValue(new Date(Date.now() + 6 * 3600 * 1000));
  const defaultExpiry = toLocalDatetimeInputValue(new Date(Date.now() + 4 * 3600 * 1000));
  const buyersById = Object.fromEntries(buyers.map((b) => [b.id, b]));
  const lotsById = Object.fromEntries(lots.map((l) => [l.id, l]));
  const orderDrafts = state.orderFormDrafts || {};
  const createDraft = state.buyerCreateDraft || {};
  const editDrafts = state.buyerEditDrafts || {};

  return `<div class="flex flex-col gap-6">
    <header class="flex flex-wrap items-center justify-between gap-2 border-b border-outline/20 pb-3">
      <div>
        <h1 class="${state.lang === "en" ? "font-display" : "font-headline"} text-headline-md text-primary">${esc(d.buyerTitle)}</h1>
        <span class="font-label text-label-sm text-on-surface-variant">${esc(d.buyerSub)}</span>
      </div>
      <div class="flex flex-wrap gap-2">
        ${
          isBuyer
            ? `<button type="button" data-action="switch-role" data-role="farmer" ${state.busy.role ? "disabled" : ""}
                 class="min-h-[48px] px-3.5 rounded-lg bg-surface-container border border-outline/30 text-on-surface font-label text-label-sm">
                 ${esc(state.busy.role ? d.roleSwitching : d.switchToFarmerBtn)}
               </button>`
            : `<button type="button" data-action="switch-role" data-role="buyer" ${state.busy.role ? "disabled" : ""}
                 class="min-h-[48px] px-4 rounded-lg bg-primary text-on-primary font-label text-label-sm">
                 ${esc(state.busy.role ? d.roleSwitching : d.switchToBuyerBtn)}
               </button>`
        }
      </div>
    </header>

    ${
      state.notices.buyer
        ? `<div role="status" class="rounded-lg bg-risk-low-container text-on-risk-low-container border border-risk-low p-3 font-label text-label-sm flex flex-wrap items-center justify-between gap-2">
             <span>${esc(state.notices.buyer)}</span>
             ${
               state.lastCancelledByBuyer
                 ? `<button type="button" data-action="switch-role-home" class="min-h-[48px] px-3 rounded-md bg-primary text-on-primary font-label text-label-sm">${esc(d.switchToFarmerBtn)} →</button>`
                 : ""
             }
           </div>`
        : ""
    }

    ${
      state.errors.buyer
        ? `<div role="alert" class="rounded-lg bg-risk-high-container text-on-risk-high-container border border-risk-high p-3 font-label text-label-sm">${esc(state.errors.buyer)}</div>`
        : ""
    }

    ${
      !isBuyer
        ? `<section class="rounded-xl bg-surface-container p-6 flex flex-col items-start gap-4">
             <p class="font-body text-body-md text-on-surface">${esc(d.switchToBuyerPrompt)}</p>
             <button type="button" data-action="switch-role" data-role="buyer" ${state.busy.role ? "disabled" : ""}
               class="min-h-[52px] px-6 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center gap-2">
               ${state.busy.role ? icons.spinner() : icons.shield("w-5 h-5")}
               <span>${esc(state.busy.role ? d.roleSwitching : d.switchToBuyerBtn)}</span>
             </button>
           </section>`
        : `<div class="rounded-lg bg-surface-container border border-outline/25 p-3.5 flex flex-col gap-1 font-label text-label-sm text-on-surface-variant">
             <p class="text-on-surface">${esc(d.orderWorkflowGuide)}</p>
             <p>${esc(d.buyerNoPrivatePricing)}</p>
           </div>

           <div class="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
             <div class="lg:col-span-7 flex flex-col gap-6">
               <section class="flex flex-col gap-3">
                 <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-primary">${esc(d.availableLotsTitle)}</h2>
                 ${
                   lots.length === 0
                     ? `<div class="rounded-xl bg-surface-container p-4 font-body text-body-md text-on-surface">${esc(d.noLotsForBuyer)}</div>`
                     : lots
                         .map((lot) => {
                           const eligibleBuyers = getEligibleBuyersForLot(buyers, lot);
                           return `<article class="rounded-xl bg-surface-container p-4 flex flex-col gap-3">
                             <div class="flex items-center gap-3">
                               <div class="w-16 h-16 rounded-lg bg-surface border border-outline/25 flex flex-col items-center justify-center text-center px-1 text-on-surface-variant shrink-0" role="img" aria-label="${esc(d.noPhotoPreview)}">
                                 ${icons.camera("w-5 h-5 opacity-70")}
                                 <span class="font-label text-[10px] leading-tight mt-0.5">${esc(d.noPhotoPreview)}</span>
                               </div>
                               <div class="flex-1 min-w-0">
                                 <h3 class="font-headline text-title-md text-on-surface">${esc(tFlower(state.lang, lot.flower_type))} — ${esc(fmtKg(lot.available_kg))} ${esc(d.available)}</h3>
                                 <span class="font-label text-label-sm text-on-surface-variant block">${esc(lot.district || "—")} • ${esc(d.lotShortRef(String(lot.id || "").slice(0, 8)))}</span>
                                 <span class="font-label text-[11px] text-on-surface-variant block">${esc(d.buyerNoPhotoNote)}</span>
                               </div>
                             </div>
                             ${
                               eligibleBuyers.length === 0 && !(orderDrafts[lot.id] && orderDrafts[lot.id].buyer_id)
                                 ? `<span class="font-label text-label-sm text-on-surface-variant">${esc(d.noEligibleBuyers)}</span>`
                                 : (() => {
                                     const od = orderDrafts[lot.id] || {};
                                     const hasExplicitBuyer =
                                       typeof od.buyer_id === "string" && od.buyer_id.length > 0;
                                     const selectedBuyer = hasExplicitBuyer
                                       ? eligibleBuyers.find((b) => String(b.id) === String(od.buyer_id)) || null
                                       : eligibleBuyers[0] || null;
                                     const buyerUnavailable = hasExplicitBuyer && !selectedBuyer;
                                     const limits = selectedBuyer
                                       ? computeOrderLimits(lot, selectedBuyer)
                                       : { maxMilli: 0, maxStr: "0", defaultStr: "" };
                                     const qtyVal = od.quantity_kg !== undefined ? od.quantity_kg : limits.defaultStr;
                                     const validation = buyerUnavailable
                                       ? { valid: false, error: d.selectedBuyerUnavailableNotice }
                                       : validateOrderQuantity(qtyVal, limits.maxMilli, d);
                                     return `<form class="place-order-form flex flex-col gap-2" data-lot-id="${esc(lot.id)}" data-lot-version="${esc(lot.version)}" novalidate>
                                      <div class="grid grid-cols-1 sm:grid-cols-3 gap-2 items-end">
                                        <label class="flex flex-col gap-1">
                                          <span class="font-label text-label-sm text-on-surface">${esc(d.buyerLabel)}</span>
                                          <select name="buyer_id" required class="w-full">
                                            ${
                                              buyerUnavailable
                                                ? `<option value="" selected disabled>${esc(d.selectedBuyerUnavailable)}</option>`
                                                : ""
                                            }
                                            ${eligibleBuyers
                                              .map(
                                                (b) =>
                                                  `<option value="${esc(b.id)}" data-buyer-version="${esc(b.version)}" ${selectedBuyer && String(b.id) === String(selectedBuyer.id) ? "selected" : ""}>${esc(b.name)} (${esc(fmtInr(b.price_per_kg))}/kg, ${esc(fmtKg(b.remaining_capacity_kg))})</option>`
                                              )
                                              .join("")}
                                          </select>
                                        </label>
                                        <label class="flex flex-col gap-1">
                                          <span class="font-label text-label-sm text-on-surface">${esc(d.orderQty)}</span>
                                          <input name="quantity_kg" type="number" step="0.001" min="0.001" max="${esc(limits.maxStr)}" required value="${esc(qtyVal)}" class="w-full tabular-nums">
                                        </label>
                                        <button type="submit" ${state.busy.order || buyerUnavailable || !validation.valid ? "disabled" : ""}
                                          class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-md disabled:opacity-60">
                                          ${esc(d.placeOrder)}
                                        </button>
                                      </div>
                                      ${
                                        buyerUnavailable
                                          ? ""
                                          : `<span class="font-label text-label-sm text-on-surface-variant tabular-nums">${esc(d.orderAllowedMax(limits.maxStr))}</span>`
                                      }
                                      ${
                                        !validation.valid
                                          ? `<div role="alert" class="rounded-md bg-risk-high-container text-on-risk-high-container border border-risk-high p-2 font-label text-label-sm">${esc(validation.error)}</div>`
                                          : ""
                                      }
                                    </form>`;
                                   })()
                             }
                           </article>`;
                         })
                         .join("")
                 }
               </section>

               <section class="flex flex-col gap-3">
                 <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-primary">${esc(d.buyerOrdersTitle)}</h2>
                 ${
                   orders.length === 0
                     ? `<div class="rounded-xl bg-surface-container p-4 font-label text-label-sm text-on-surface">${esc(d.noOrdersYet)}</div>`
                     : orders
                         .map((order) => {
                           const buyer = buyersById[order.buyer_id];
                           const harvestId = formatOrderHarvestIdentity(order, lotsById, state.lang);
                           const confirming = state.confirmCancelOrderId === order.id;
                           return `<article class="rounded-xl bg-surface-container p-4 flex flex-col gap-2.5" data-order-id="${esc(order.id)}" data-harvest-lot-id="${esc(order.harvest_lot_id)}">
                             <div class="flex flex-wrap items-center justify-between gap-2">
                               <span class="font-label text-label-md font-semibold text-on-surface tabular-nums">${esc(fmtKg(order.quantity_kg))} • ${esc(buyer ? buyer.name : order.buyer_id.slice(0, 8))}</span>
                               <span class="px-2.5 py-0.5 rounded-full font-label text-label-sm ${orderBadgeClass(order.status)}">${esc(tOrderStatus(state.lang, order.status))}</span>
                             </div>
                             <span class="font-label text-label-sm text-on-surface block">${esc(harvestId.summary)}</span>
                             <span class="font-label text-label-sm text-on-surface-variant tabular-nums">${esc(fmtInr(order.unit_price))}/kg • ${esc(fmtTime(order.created_at))}</span>
                             <details class="rounded-md bg-surface px-2.5 py-1.5 font-label text-label-sm text-on-surface-variant">
                               <summary class="cursor-pointer font-medium text-on-surface">${esc(d.viewDetails)}</summary>
                               <div class="mt-1.5 flex flex-col gap-0.5 break-all tabular-nums">
                                 <span><strong>${esc(d.lotIdLabel)}:</strong> <code>${esc(harvestId.fullLotId)}</code></span>
                                 <span><strong>${esc(d.orderIdLabel)}:</strong> <code>${esc(harvestId.fullOrderId)}</code></span>
                               </div>
                             </details>
                             ${
                               order.status === "platform_verified_confirmed"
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
                                 : ""
                             }
                           </article>`;
                         })
                         .join("")
                 }
               </section>
             </div>

             <div class="lg:col-span-5 flex flex-col gap-5">
               <section class="rounded-xl bg-surface-container p-5 flex flex-col gap-3">
                 <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-on-surface">${esc(d.newDemandTitle)}</h2>
                 <form id="buyer-create-form" class="flex flex-col gap-3">
                   <label class="flex flex-col gap-1">
                     <span class="font-label text-label-sm text-on-surface">${esc(d.buyerName)} *</span>
                     <input name="name" type="text" required placeholder="Ranaghat Flower Hub" value="${esc(createDraft.name !== undefined ? createDraft.name : "")}" class="w-full">
                   </label>
                   <div class="grid grid-cols-2 gap-2.5">
                     <label class="flex flex-col gap-1">
                       <span class="font-label text-label-sm text-on-surface">${esc(d.flowerType)}</span>
                       <select name="flower_type" class="w-full">
                         ${["marigold", "rose", "tuberose", "jasmine", "other"]
                           .map((ft) => `<option value="${ft}" ${(createDraft.flower_type || "marigold") === ft ? "selected" : ""}>${esc(tFlower(state.lang, ft))}</option>`)
                           .join("")}
                       </select>
                     </label>
                     <label class="flex flex-col gap-1">
                       <span class="font-label text-label-sm text-on-surface">${esc(d.maxCap)} *</span>
                       <input name="max_capacity_kg" type="number" step="0.001" min="0.001" required value="${esc(createDraft.max_capacity_kg !== undefined ? createDraft.max_capacity_kg : "80")}" class="w-full tabular-nums">
                     </label>
                   </div>
                   <div class="grid grid-cols-3 gap-2">
                     <label class="flex flex-col gap-1">
                       <span class="font-label text-label-sm text-on-surface">${esc(d.offerPrice)}</span>
                       <input name="price_per_kg" type="number" step="0.01" min="0" required value="${esc(createDraft.price_per_kg !== undefined ? createDraft.price_per_kg : "47.50")}" class="w-full tabular-nums">
                     </label>
                     <label class="flex flex-col gap-1">
                       <span class="font-label text-label-sm text-on-surface">${esc(d.varCost)}</span>
                       <input name="variable_cost_per_kg" type="number" step="0.01" min="0" required value="${esc(createDraft.variable_cost_per_kg !== undefined ? createDraft.variable_cost_per_kg : "2.50")}" class="w-full tabular-nums">
                     </label>
                     <label class="flex flex-col gap-1">
                       <span class="font-label text-label-sm text-on-surface">${esc(d.fixedTrip)}</span>
                       <input name="fixed_trip_cost" type="number" step="0.01" min="0" required value="${esc(createDraft.fixed_trip_cost !== undefined ? createDraft.fixed_trip_cost : "120.00")}" class="w-full tabular-nums">
                     </label>
                   </div>
                   <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                     <label class="flex flex-col gap-1">
                       <span class="font-label text-label-sm text-on-surface">${esc(d.deadlineAt)}</span>
                       <input name="deadline_at" type="datetime-local" required value="${esc(createDraft.deadline_at !== undefined ? createDraft.deadline_at : defaultDeadline)}" class="w-full">
                     </label>
                     <label class="flex flex-col gap-1">
                       <span class="font-label text-label-sm text-on-surface">${esc(d.expiresAt)}</span>
                       <input name="expires_at" type="datetime-local" required value="${esc(createDraft.expires_at !== undefined ? createDraft.expires_at : defaultExpiry)}" class="w-full">
                     </label>
                   </div>
                   <label class="flex items-center gap-2.5 min-h-[48px] cursor-pointer">
                     <input name="auto_match_authorized" type="checkbox" ${createDraft.auto_match_authorized !== undefined ? (createDraft.auto_match_authorized ? "checked" : "") : "checked"}>
                     <span class="font-label text-label-sm text-on-surface">${esc(d.autoMatch)}</span>
                   </label>
                   <button type="submit" ${state.busy.buyer ? "disabled" : ""}
                     class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-md disabled:opacity-60">
                     ${esc(d.saveDemand)}
                   </button>
                 </form>
               </section>

               <section class="flex flex-col gap-3">
                 <h2 class="font-headline text-title-md text-on-surface">${esc(d.existingDemands)} (${buyers.length})</h2>
                 ${buyers
                   .map((b) => {
                     const ed = editDrafts[b.id] || {};
                     const priceVal = ed.price_per_kg !== undefined ? ed.price_per_kg : b.price_per_kg;
                     const remVal = ed.remaining_capacity_kg !== undefined ? ed.remaining_capacity_kg : b.remaining_capacity_kg;
                     const activeChecked = ed.is_active !== undefined ? Boolean(ed.is_active) : Boolean(b.is_active);
                     return `<form class="buyer-edit-form rounded-xl bg-surface-container p-4 flex flex-col gap-2.5" data-buyer-id="${esc(b.id)}">
                       <div class="flex flex-wrap items-center justify-between gap-2">
                         <span class="font-label text-label-md font-semibold text-on-surface">${esc(b.name)} • ${esc(tFlower(state.lang, b.flower_type))}</span>
                         <span class="font-label text-label-sm tabular-nums ${b.is_active ? "text-risk-low" : "text-risk-high"}">${esc(b.is_active ? d.activeStatus : d.inactiveStatus)}</span>
                       </div>
                       <div class="grid grid-cols-2 gap-2">
                         <label class="flex flex-col gap-0.5">
                           <span class="font-label text-label-sm text-on-surface-variant">${esc(d.offerPrice)}</span>
                           <input name="price_per_kg" type="number" step="0.01" min="0" value="${esc(priceVal)}" class="w-full tabular-nums">
                         </label>
                         <label class="flex flex-col gap-0.5">
                           <span class="font-label text-label-sm text-on-surface-variant">${esc(d.remCap)}</span>
                           <input name="remaining_capacity_kg" type="number" step="0.001" min="0" max="${esc(b.max_capacity_kg)}" value="${esc(remVal)}" class="w-full tabular-nums">
                         </label>
                       </div>
                       <label class="flex items-center justify-between min-h-[48px] cursor-pointer">
                         <span class="font-label text-label-sm text-on-surface">${esc(d.activeToggle)}</span>
                         <input name="is_active" type="checkbox" ${activeChecked ? "checked" : ""}>
                       </label>
                       <button type="submit" ${state.busy.buyer ? "disabled" : ""} class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-sm self-start">${esc(d.updateDemand)}</button>
                     </form>`;
                   })
                   .join("")}
               </section>
             </div>
           </div>`
    }
  </div>`;
}
