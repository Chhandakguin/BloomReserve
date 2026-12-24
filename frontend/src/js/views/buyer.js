/**
 * 08 Buyer Portal View — real demo role switch, standing demand CRUD, real order placement & cancellation.
 * Strictly honors backend role boundaries (buyer creates/edits `standing_platform`, never sees private reserve pricing).
 */
import {
  esc,
  flowerImage,
  fmtInr,
  fmtKg,
  fmtTime,
  orderBadgeClass,
  riskBadgeClass,
  toLocalDatetimeInputValue,
} from "../format.js";
import { getDict, tFlower, tOrderStatus, tRisk } from "../i18n.js";
import { icons } from "../icons.js";

export function renderBuyer(state) {
  const d = getDict(state.lang);
  const isBuyer = state.session && state.session.role === "buyer";
  const lots = state.harvests || [];
  const buyers = (state.buyers || []).filter((b) => b.buyer_type === "standing_platform");
  const orders = state.orders || [];
  const defaultDeadline = toLocalDatetimeInputValue(new Date(Date.now() + 6 * 3600 * 1000));
  const defaultExpiry = toLocalDatetimeInputValue(new Date(Date.now() + 4 * 3600 * 1000));
  const buyersById = Object.fromEntries(buyers.map((b) => [b.id, b]));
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
        : `<p class="font-label text-label-sm text-on-surface-variant">${esc(d.buyerNoPrivatePricing)}</p>

           <div class="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
             <div class="lg:col-span-7 flex flex-col gap-6">
               <section class="flex flex-col gap-3">
                 <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-primary">${esc(d.availableLotsTitle)}</h2>
                 ${
                   lots.length === 0
                     ? `<div class="rounded-xl bg-surface-container p-4 font-body text-body-md text-on-surface">${esc(d.noLotsForBuyer)}</div>`
                     : lots
                         .map((lot) => {
                           const eligibleBuyers = buyers.filter(
                             (b) => b.is_active && b.flower_type === lot.flower_type
                           );
                           return `<article class="rounded-xl bg-surface-container p-4 flex flex-col gap-3">
                             <div class="flex items-center gap-3">
                               <img src="${esc(flowerImage(lot.flower_type))}" alt="${esc(tFlower(state.lang, lot.flower_type))}" width="64" height="64" class="w-16 h-16 rounded-lg object-cover border border-outline/20 shrink-0">
                               <div class="flex-1 min-w-0">
                                 <h3 class="font-headline text-title-md text-on-surface">${esc(tFlower(state.lang, lot.flower_type))} — ${esc(fmtKg(lot.available_kg))} ${esc(d.available)}</h3>
                                 <span class="font-label text-label-sm text-on-surface-variant block">${esc(lot.district || "—")} • v${esc(lot.version)}</span>
                               </div>
                             </div>
                             ${
                               eligibleBuyers.length === 0
                                 ? `<span class="font-label text-label-sm text-on-surface-variant">${esc(d.newDemandTitle)} (${esc(tFlower(state.lang, lot.flower_type))})</span>`
                                 : (() => {
                                     const od = orderDrafts[lot.id] || {};
                                     const selectedBuyerId =
                                       od.buyer_id && eligibleBuyers.some((b) => String(b.id) === String(od.buyer_id))
                                         ? od.buyer_id
                                         : eligibleBuyers[0].id;
                                     const qtyVal =
                                       od.quantity_kg !== undefined
                                         ? od.quantity_kg
                                         : Math.min(40, Number(lot.available_kg) || 0);
                                     return `<form class="place-order-form grid grid-cols-1 sm:grid-cols-3 gap-2 items-end" data-lot-id="${esc(lot.id)}" data-lot-version="${esc(lot.version)}">
                                      <label class="flex flex-col gap-1">
                                        <span class="font-label text-label-sm text-on-surface">${esc(d.buyerLabel)}</span>
                                        <select name="buyer_id" required class="w-full">
                                          ${eligibleBuyers
                                            .map(
                                              (b) =>
                                                `<option value="${esc(b.id)}" data-buyer-version="${esc(b.version)}" ${String(b.id) === String(selectedBuyerId) ? "selected" : ""}>${esc(b.name)} (${esc(fmtInr(b.price_per_kg))}/kg, ${esc(fmtKg(b.remaining_capacity_kg))})</option>`
                                            )
                                            .join("")}
                                        </select>
                                      </label>
                                      <label class="flex flex-col gap-1">
                                        <span class="font-label text-label-sm text-on-surface">${esc(d.orderQty)}</span>
                                        <input name="quantity_kg" type="number" step="0.001" min="0.001" max="${esc(lot.available_kg)}" required value="${esc(qtyVal)}" class="w-full tabular-nums">
                                      </label>
                                      <button type="submit" ${state.busy.order ? "disabled" : ""}
                                        class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-md disabled:opacity-60">
                                        ${esc(d.placeOrder)}
                                      </button>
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
                           const confirming = state.confirmCancelOrderId === order.id;
                           return `<article class="rounded-xl bg-surface-container p-4 flex flex-col gap-2.5">
                             <div class="flex flex-wrap items-center justify-between gap-2">
                               <span class="font-label text-label-md font-semibold text-on-surface tabular-nums">${esc(fmtKg(order.quantity_kg))} • ${esc(buyer ? buyer.name : order.buyer_id.slice(0, 8))}</span>
                               <span class="px-2.5 py-0.5 rounded-full font-label text-label-sm ${orderBadgeClass(order.status)}">${esc(tOrderStatus(state.lang, order.status))}</span>
                             </div>
                             <span class="font-label text-label-sm text-on-surface tabular-nums">${esc(fmtInr(order.unit_price))}/kg • ${esc(fmtTime(order.created_at))}</span>
                             ${
                               order.status === "platform_verified_confirmed"
                                 ? confirming
                                   ? `<div class="rounded-lg bg-surface border border-risk-high p-3 flex flex-col gap-2">
                                        <span class="font-label text-label-sm text-on-surface">${esc(d.cancelNote)}</span>
                                        <div class="flex flex-wrap gap-2">
                                          <button type="button" data-action="cancel-order" data-order-id="${esc(order.id)}" ${state.busy.order ? "disabled" : ""}
                                            class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-sm">${esc(d.confirmCancel)}</button>
                                          <button type="button" data-action="cancel-order-abort" class="min-h-[48px] px-4 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-sm">${esc(d.keepOrder)}</button>
                                        </div>
                                      </div>`
                                   : `<button type="button" data-action="cancel-order-prompt" data-order-id="${esc(order.id)}"
                                        class="min-h-[48px] px-4 rounded-md bg-risk-high-container text-on-risk-high-container border border-risk-high font-label text-label-sm self-start">${esc(d.cancelOrder)}</button>`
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
                         <span class="font-label text-label-sm tabular-nums ${b.is_active ? "text-risk-low" : "text-risk-high"}">${b.is_active ? "Active" : "Inactive"}</span>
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
