/**
 * 03 Empty Farmer Home & 06 Active Farmer Home — strictly driven by real backend state.
 * UX-04: Farmer-only session thumbnail (when inspected & valid flower) or localized placeholder.
 * UX-06: 6 clear farmer metrics (Total, Buyer-reserved, Unsold, Confirmed order value gross/unpaid,
 *        Projected backup earnings, Pending external offers).
 * UX-08: Single consolidated recovery action button (zero duplicate buttons).
 */
import {
  computeGrossOrderValueInr,
  decimalToScaledBigInt,
  esc,
  fmtInr,
  fmtKg,
  proposalBadgeClass,
  riskBadgeClass,
  sumKgDecimals,
} from "../format.js";
import { getDict, tFlower, tProposalStatus, tRisk } from "../i18n.js";
import { icons } from "../icons.js";
import {
  buildSimpleInfeasibleSummary,
  deriveRecoveryUiPolicy,
  selectAuthoritativeExplanation,
} from "../recovery.js";

function renderLotThumb(thumbUrl, d) {
  if (typeof thumbUrl === "string" && thumbUrl.startsWith("data:image/jpeg;base64,")) {
    return `<div class="relative shrink-0">
      <img src="${esc(thumbUrl)}" alt="${esc(d.photoPreviewAlt)}" width="64" height="64" title="${esc(d.localThumbLabel)}"
        class="w-16 h-16 rounded-lg object-cover border border-outline/25">
    </div>`;
  }
  return `<div class="w-16 h-16 rounded-lg bg-surface-container border border-outline/25 flex flex-col items-center justify-center text-center px-1 text-on-surface-variant shrink-0" role="img" aria-label="${esc(d.noPhotoPreview)}">
    ${icons.camera("w-5 h-5 opacity-70")}
    <span class="font-label text-[10px] leading-tight mt-0.5">${esc(d.noPhotoPreview)}</span>
  </div>`;
}

function renderRecoveryPanel(state, lot, d, policy) {
  const prop = policy.proposal;
  const busyRec = Boolean(state.busy.recovery);
  const busyRefresh = Boolean(state.busy.proposalRefresh);
  const errRec = state.errors.recovery;

  return `<section class="lg:col-span-7 rounded-xl bg-surface-container border-l-4 border-primary p-5 flex flex-col gap-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-on-surface">${esc(d.recoveryTitle)}</h2>
      ${
        prop
          ? `<span class="px-3 py-1 rounded-full font-label text-label-sm font-semibold ${proposalBadgeClass(policy.displayStatus)}">
               ${esc(tProposalStatus(state.lang, policy.displayStatus))}
             </span>`
          : ""
      }
    </div>

    ${
      errRec
        ? `<div role="alert" class="rounded-lg bg-risk-high-container text-on-risk-high-container border border-risk-high p-3 font-label text-label-sm">${esc(errRec)}</div>`
        : ""
    }

    ${
      busyRec
        ? `<div class="rounded-lg bg-surface p-4 flex items-center gap-3 font-label text-label-md text-on-surface">
             ${icons.spinner("w-5 h-5 animate-spin text-primary")}
             <span>${esc(d.calculatingRecovery)}</span>
           </div>`
        : ""
    }

    ${
      !prop
        ? `<div class="rounded-lg bg-surface p-4 flex flex-col gap-3">
             <p class="font-body text-body-md text-on-surface">${esc(d.noProposalYet)}</p>
             <button type="button" data-action="propose-recovery" data-lot-id="${esc(lot.id)}" ${policy.canRecompute ? "" : "disabled"}
               class="min-h-[48px] px-5 rounded-md bg-primary text-on-primary font-label text-label-md inline-flex items-center justify-center gap-2 self-start disabled:opacity-60">
               <span>${esc(d.runRecovery)}</span>
             </button>
           </div>`
        : `${renderProposalBody(state, prop, lot, d, policy)}
           <div class="flex flex-wrap gap-2">
             <button type="button" data-action="open-audit" data-proposal-id="${esc(prop.id)}" ${busyRec ? "disabled" : ""}
               class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center gap-2">
               <span>${esc(d.viewAudit)}</span>${icons.arrowRight("w-4 h-4")}
             </button>
             ${
               policy.needsReconcile || policy.decisionUnresolved || busyRefresh
                 ? `<button type="button" data-action="refresh-proposal" data-proposal-id="${esc(prop.id)}" ${policy.canCheckStatus ? "" : "disabled"}
                      class="min-h-[48px] px-4 rounded-md bg-surface border border-risk-uncertain text-on-surface font-label text-label-md inline-flex items-center gap-2 disabled:opacity-60">
                      ${busyRefresh ? icons.spinner("w-4 h-4 animate-spin") : ""}
                      <span>${esc(d.refreshStatus)}</span>
                    </button>`
                 : ""
             }
             <button type="button" data-action="propose-recovery" data-lot-id="${esc(lot.id)}" ${policy.canRecompute ? "" : "disabled"}
               class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center justify-center disabled:opacity-60">
               ${esc(d.recomputePlan)}
             </button>
           </div>`
    }
  </section>`;
}

function renderProposalBody(state, prop, lot, d, policy) {
  const trace = state.activeProposalTrace || prop.trace || null;
  const explanationText = policy.suppressDetails
    ? null
    : prop.status === "no_feasible_recovery"
      ? buildSimpleInfeasibleSummary(prop, trace, d) || d.infeasibleGenericSummary
      : selectAuthoritativeExplanation(
          prop,
          state.lang,
          state.authoritativeTts,
          { allowStatusOverride: policy.needsReconcile }
        );
  const showDecisionControls = prop.status === "awaiting_farmer_approval";
  const isPlaying = state.audioPlayingId === prop.id;
  const reconcileBannerText = policy.decisionUnresolved
    ? d.decisionUncertainGuidance
    : policy.clientExpired
      ? d.proposalExpiredNotice
      : state.busy.proposalRefresh
        ? d.reconcilingStatus
        : d.reconcileFailed;

  return `<div class="rounded-lg bg-surface p-4 flex flex-col gap-3">
    ${
      policy.needsReconcile
        ? `<div role="status" class="rounded-md bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-2.5 font-label text-label-sm">
             ${esc(reconcileBannerText)}
           </div>`
        : ""
    }

    ${
      policy.isHistorical
        ? `<div role="status" class="rounded-md bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-3 font-label text-label-sm">
             ${esc(d.historicalNotice)}
           </div>`
        : `<div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-on-surface">
             <div class="flex justify-between sm:block font-label text-label-sm">
               <span class="text-on-surface-variant block">${esc(d.confirmedPlatform)}</span>
               <span class="font-display text-title-md text-risk-low tabular-nums">${esc(fmtInr(prop.confirmed_revenue_inr))}</span>
             </div>
             <div class="flex justify-between sm:block font-label text-label-sm">
               <span class="text-on-surface-variant block">${esc(d.projectedStanding)}</span>
               <span class="font-display text-title-md text-primary tabular-nums">${esc(fmtInr(prop.projected_standing_net_inr))}</span>
             </div>
             <div class="flex justify-between sm:block font-label text-label-sm">
               <span class="text-on-surface-variant block">${esc(d.unconfirmedExternal)}</span>
               <span class="font-label text-title-md font-semibold text-on-surface tabular-nums">${esc(fmtInr(prop.unconfirmed_external_offer_net_inr))}</span>
             </div>
             <div class="flex justify-between sm:block font-label text-label-sm">
               <span class="text-on-surface-variant block">${esc(d.fallbackNet)} (${esc(fmtKg(prop.fallback_remaining_kg))})</span>
               <span class="font-label text-title-md font-semibold text-on-surface tabular-nums">${esc(fmtInr(prop.fallback_net_inr))}</span>
             </div>
           </div>

           <div class="border-t border-outline/20 pt-2 flex justify-between items-baseline">
             <span class="font-label text-label-md font-semibold text-on-surface">${esc(d.totalNet)}</span>
             <span class="font-display text-headline-md text-primary tabular-nums">${esc(fmtInr(prop.total_net_inr))}</span>
           </div>`
    }

    ${explanationText ? `<p class="font-body text-body-md text-on-surface leading-relaxed">${esc(explanationText)}</p>` : ""}

    ${policy.isHistorical ? "" : `<span class="font-label text-label-sm text-on-surface-variant">${esc(d.notPrepaid)}</span>`}

    <div class="flex flex-wrap gap-2 pt-1">
      <button type="button" data-action="play-tts" data-proposal-id="${esc(prop.id)}" data-tts-lang="${state.lang === "hi" ? "hi-IN" : "bn-IN"}" ${policy.canPlayAudio ? "" : "disabled"}
        class="min-h-[48px] px-3.5 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-sm inline-flex items-center gap-1.5">
        ${state.busy.tts ? icons.spinner("w-4 h-4 animate-spin") : isPlaying ? icons.stop("w-4 h-4") : icons.speaker("w-4 h-4")}
        <span>${esc(isPlaying ? d.stopAudio : state.lang === "hi" ? d.listenHi : d.listenBn)}</span>
      </button>
    </div>

    ${
      state.ttsNotice
        ? `<div role="status" class="rounded-md bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-2.5 font-label text-label-sm">${esc(state.ttsNotice)}</div>`
        : ""
    }

    ${
      showDecisionControls
        ? `<div class="grid grid-cols-2 gap-2.5 pt-2">
             <button type="button" data-action="approve-recovery" data-proposal-id="${esc(prop.id)}" ${policy.canDecide ? "" : "disabled"}
               class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-md inline-flex items-center justify-center gap-1.5 disabled:opacity-60">
               ${state.busy.decision ? icons.spinner("w-4 h-4 animate-spin") : ""}
               <span>${esc(state.busy.decision ? d.approving : d.approvePlan)}</span>
             </button>
             <button type="button" data-action="reject-recovery" data-proposal-id="${esc(prop.id)}" ${policy.canDecide ? "" : "disabled"}
               class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/40 text-on-surface font-label text-label-md inline-flex items-center justify-center disabled:opacity-60">
               ${esc(d.rejectPlan)}
             </button>
           </div>`
        : ""
    }
  </div>`;
}

/**
 * Build a localized natural-language selling summary from actual lot and order data.
 * Handles zero, partial, and fully reserved harvests dynamically using exact BigInt units.
 * Never hardcodes values and explicitly distinguishes reserved stock from received payments.
 */
export function buildNaturalSellingSummary(lot, orders, dict) {
  if (!lot || !dict) return null;
  const buyerReservedRaw = sumKgDecimals(lot.confirmed_sold_kg || "0", lot.reserved_kg || "0") || "0.000";
  const unsoldRaw = lot.available_kg ?? "0.000";
  const reservedMilli = decimalToScaledBigInt(buyerReservedRaw, 3) ?? 0n;
  const unsoldMilli = decimalToScaledBigInt(unsoldRaw, 3) ?? 0n;
  const grossRaw = computeGrossOrderValueInr(orders || [], lot.id);

  const values = {
    totalKg: fmtKg(lot.total_kg),
    reservedKg: fmtKg(buyerReservedRaw),
    unsoldKg: fmtKg(unsoldRaw),
    grossValue: fmtInr(grossRaw),
  };

  if (reservedMilli <= 0n) {
    return { kind: "zero", text: dict.sellingSummaryZero(values) };
  }
  if (unsoldMilli <= 0n) {
    return { kind: "full", text: dict.sellingSummaryFull(values) };
  }
  return { kind: "partial", text: dict.sellingSummaryPartial(values) };
}

export function renderHome(state) {
  const d = getDict(state.lang);
  if (!state.session || state.session.role !== "farmer") {
    return `<section class="rounded-xl bg-surface-container p-6 font-body text-body-md text-on-surface">${esc(d.buyerSub)}</section>`;
  }
  const lots = state.harvests || [];

  // 03 Empty Farmer Home
  if (lots.length === 0) {
    return `<div class="flex flex-col gap-7">
      <section class="flex flex-col gap-1">
        <h1 class="${state.lang === "en" ? "font-display" : state.lang === "sat" ? "font-santali" : "font-headline"} text-headline-lg text-primary">${esc(d.homeTitle)}</h1>
        <p class="font-body text-body-md text-on-surface-variant">${esc(d.homeSub)}</p>
      </section>

      <section class="rounded-xl bg-surface-container p-6 flex flex-col items-center text-center gap-4">
        <div class="w-14 h-14 rounded-full bg-surface flex items-center justify-center text-primary">
          ${icons.mic("w-7 h-7")}
        </div>
        <div class="flex flex-col gap-1">
          <h2 class="font-headline text-title-lg text-on-surface">${esc(d.emptyHeading)}</h2>
          <p class="font-body text-body-md text-on-surface">${esc(d.emptyBody)}</p>
        </div>
        <button type="button" data-action="open-voice" data-mode="voice"
          class="min-h-[56px] w-full max-w-sm px-6 py-3 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center justify-center gap-2 hover:opacity-95">
          ${icons.mic("w-5 h-5")}<span>${esc(d.speakHarvest)}</span>
        </button>
        <button type="button" data-action="open-voice" data-mode="manual"
          class="min-h-[48px] w-full max-w-sm px-5 py-2.5 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center justify-center">
          ${esc(d.enterManually)}
        </button>
      </section>

      <section class="border-t border-outline/20 pt-5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h3 class="font-label text-label-md text-on-surface font-semibold">${esc(d.switchToBuyerHint)}</h3>
          <p class="font-label text-label-sm text-on-surface-variant">${esc(d.buyerSub)}</p>
        </div>
        <button type="button" data-action="nav" data-route="buyer"
          class="min-h-[48px] px-4 py-2 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center justify-center shrink-0">
          ${esc(d.openBuyerPortal)}
        </button>
      </section>
    </div>`;
  }

  // 06 Active Farmer Home
  const lot = lots.find((l) => l.id === state.selectedLotId) || lots[0];
  const risk = lot.freshness_risk || "uncertain";
  const policy = deriveRecoveryUiPolicy(state, lot.id);
  const prop = policy.proposal;
  const thumbUrl = (state.lotThumbnails && state.lotThumbnails[lot.id]) || null;

  // UX-06: Exact Decimal-safe farmer dashboard metrics (never implying payment received)
  const buyerReservedKg = sumKgDecimals(lot.confirmed_sold_kg || "0", lot.reserved_kg || "0") || "0.000";
  const grossOrderValueInr = computeGrossOrderValueInr(state.orders || [], lot.id);
  const showActivePlanMetrics = Boolean(prop && !policy.isHistorical && !policy.suppressDetails);
  const projectedRecoveryText = showActivePlanMetrics ? fmtInr(prop.projected_standing_net_inr) : "—";
  const pendingExternalText = showActivePlanMetrics
    ? fmtInr(prop.unconfirmed_external_offer_net_inr)
    : fmtKg(lot.pending_external_offer_kg);

  return `<div class="flex flex-col gap-6">
    <section class="flex flex-wrap items-center justify-between gap-3 border-b border-outline/20 pb-4">
      <div>
        <h1 class="${state.lang === "en" ? "font-display" : "font-headline"} text-headline-md text-primary">${esc(d.activeHomeTitle)}</h1>
        <p class="font-label text-label-sm text-on-surface-variant">${esc(d.activeSubtitle)} • ${esc(d.lotsCount(lots.length))}</p>
      </div>
      ${
        lots.length > 1
          ? `<select data-action="select-lot" aria-label="${esc(d.selectLot)}" class="min-h-[48px] max-w-full">
               ${lots
                 .map(
                   (item) =>
                     `<option value="${esc(item.id)}" ${item.id === lot.id ? "selected" : ""}>${esc(tFlower(state.lang, item.flower_type))} — ${esc(fmtKg(item.total_kg))}</option>`
                 )
                 .join("")}
             </select>`
          : ""
      }
    </section>

    <section class="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3" aria-label="${esc(d.activeHomeTitle)}">
      <div class="rounded-xl bg-surface-container p-3.5 flex flex-col gap-1">
        <span class="font-label text-label-sm text-on-surface-variant min-h-[2.25rem]">${esc(d.metricTotalHarvest)}</span>
        <span class="font-display text-title-lg text-on-surface tabular-nums">${esc(fmtKg(lot.total_kg))}</span>
      </div>
      <div class="rounded-xl bg-surface-container p-3.5 flex flex-col gap-1">
        <span class="font-label text-label-sm text-on-surface-variant min-h-[2.25rem]">${esc(d.metricBuyerReserved)}</span>
        <span class="font-display text-title-lg text-risk-low tabular-nums">${esc(fmtKg(buyerReservedKg))}</span>
      </div>
      <div class="rounded-xl bg-surface-container p-3.5 flex flex-col gap-1">
        <span class="font-label text-label-sm text-on-surface-variant min-h-[2.25rem]">${esc(d.metricUnsold)}</span>
        <span class="font-display text-title-lg text-primary tabular-nums">${esc(fmtKg(lot.available_kg))}</span>
      </div>
      <div class="rounded-xl bg-surface-container p-3.5 flex flex-col gap-1">
        <span class="font-label text-label-sm text-on-surface-variant min-h-[2.25rem]">${esc(d.metricConfirmedOrderValue)}</span>
        <span class="font-display text-title-lg text-risk-low tabular-nums">${esc(fmtInr(grossOrderValueInr))}</span>
        <span class="font-label text-[11px] text-on-surface-variant leading-tight">${esc(d.metricConfirmedOrderNote)}</span>
      </div>
      <div class="rounded-xl bg-surface-container p-3.5 flex flex-col gap-1">
        <span class="font-label text-label-sm text-on-surface-variant min-h-[2.25rem]">${esc(d.metricProjectedRecovery)}</span>
        <span class="font-display text-title-lg text-primary tabular-nums">${esc(projectedRecoveryText)}</span>
        <span class="font-label text-[11px] text-on-surface-variant leading-tight">${esc(d.metricProjectedRecoveryNote)}</span>
      </div>
      <div class="rounded-xl bg-surface-container p-3.5 flex flex-col gap-1">
        <span class="font-label text-label-sm text-on-surface-variant min-h-[2.25rem]">${esc(d.metricPendingExternal)}</span>
        <span class="font-display text-title-lg text-on-surface tabular-nums">${esc(pendingExternalText)}</span>
        <span class="font-label text-[11px] text-on-surface-variant leading-tight">${esc(d.metricPendingExternalNote)}</span>
      </div>
    </section>

    ${(() => {
      const summary = buildNaturalSellingSummary(lot, state.orders || [], d);
      if (!summary) return "";
      const isSpeakingSummary = state.summaryAudioLotId === lot.id;
      return `<section class="rounded-xl bg-surface-container p-4 md:p-5 flex flex-col gap-3 border-l-4 ${
        summary.kind === "full"
          ? "border-risk-low"
          : summary.kind === "partial"
            ? "border-primary"
            : "border-outline/40"
      }" aria-label="${esc(d.sellingSummaryTitle)}">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-md text-primary">${esc(d.sellingSummaryTitle)}</h2>
          <button type="button" data-action="speak-selling-summary" data-lot-id="${esc(lot.id)}"
            class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-sm inline-flex items-center gap-1.5">
            ${isSpeakingSummary ? icons.stop("w-4 h-4") : icons.speaker("w-4 h-4")}
            <span>${esc(isSpeakingSummary ? d.sellingSummaryStop : d.sellingSummaryListen)}</span>
          </button>
        </div>
        <p class="font-body text-body-md text-on-surface leading-relaxed">${esc(summary.text)}</p>
        ${
          state.notices && state.notices.summaryAudio
            ? `<p role="status" class="font-label text-label-sm text-on-surface-variant">${esc(state.notices.summaryAudio)}</p>`
            : ""
        }
      </section>`;
    })()}

    <div class="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
      ${renderRecoveryPanel(state, lot, d, policy)}

      <section class="lg:col-span-5 rounded-xl bg-surface-container p-5 flex flex-col gap-4">
        <div class="flex items-center gap-3">
          ${renderLotThumb(thumbUrl, d)}
          <div class="min-w-0">
            <h2 class="font-headline text-title-lg text-primary truncate">${esc(tFlower(state.lang, lot.flower_type))} — ${esc(fmtKg(lot.total_kg))}</h2>
            <span class="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full font-label text-label-sm ${riskBadgeClass(risk)}">
              ${esc(tRisk(state.lang, risk))}
            </span>
            ${
              thumbUrl
                ? `<span class="block font-label text-[11px] text-on-surface-variant mt-1">${esc(d.localThumbLabel)}</span>`
                : ""
            }
          </div>
        </div>

        <div class="flex flex-col gap-2">
          <button type="button" data-action="open-inspect" data-lot-id="${esc(lot.id)}"
            class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center justify-center gap-2">
            ${icons.camera("w-4 h-4")}<span>${esc(d.inspectPhoto)}</span>
          </button>
          <button type="button" data-action="open-voice" data-mode="voice"
            class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center justify-center gap-2">
            ${icons.mic("w-4 h-4")}<span>${esc(d.addHarvest)}</span>
          </button>
        </div>
      </section>
    </div>
  </div>`;
}
