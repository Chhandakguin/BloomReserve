/**
 * 09 Explainability & Audit View (BR12) — exact backend Decimal values, allocations,
 * optimizer trace, status-aware trilingual text, and Gnani Bengali/Hindi audio with text fallback.
 */
import { esc, fmtInr, fmtKg, fmtTime, proposalBadgeClass } from "../format.js";
import { getDict, tProposalStatus } from "../i18n.js";
import { icons } from "../icons.js";

export function renderExplainability(state) {
  const d = getDict(state.lang);
  const prop = state.activeProposal;
  const trace = state.activeProposalTrace || (prop && prop.trace) || null;

  return `<div class="flex flex-col gap-6">
    <header class="flex items-center justify-between gap-2 border-b border-outline/20 pb-3">
      <div class="flex items-center gap-2.5">
        <button type="button" data-action="nav" data-route="home" aria-label="${esc(d.back)}"
          class="min-h-[48px] min-w-[48px] rounded-lg bg-surface-container border border-outline/30 flex items-center justify-center text-on-surface">
          ${icons.back()}
        </button>
        <div>
          <h1 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-primary">${esc(d.auditTitle)}</h1>
          <span class="font-label text-label-sm text-on-surface-variant">${esc(d.auditSub)}</span>
        </div>
      </div>
    </header>

    ${
      !prop
        ? `<section class="rounded-xl bg-surface-container p-6 flex flex-col items-start gap-3">
             <p class="font-body text-body-md text-on-surface">${esc(d.noProposalYet)}</p>
             <button type="button" data-action="nav" data-route="home" class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-md">${esc(d.openHome)}</button>
           </section>`
        : renderAuditBody(state, prop, trace, d)
    }
  </div>`;
}

function renderAuditBody(state, prop, trace, d) {
  const isPlaying = state.audioPlayingId === prop.id;
  const allocs = Array.isArray(prop.allocations_json) ? prop.allocations_json : [];
  const explanation =
    state.lang === "hi"
      ? prop.explanation_hi || prop.explanation_en
      : state.lang === "en"
        ? prop.explanation_en
        : prop.explanation_bn || prop.explanation_en;

  return `<section class="rounded-xl bg-surface-container p-5 flex flex-col gap-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <span class="font-label text-label-md font-semibold text-on-surface">${esc(d.statusLabel)}</span>
      <span class="px-3 py-1 rounded-full font-label text-label-sm font-semibold ${proposalBadgeClass(prop.status)}">
        ${esc(tProposalStatus(state.lang, prop.status))}
      </span>
    </div>

    <div class="rounded-lg bg-surface p-4 flex flex-col gap-2">
      <h2 class="font-headline text-title-md text-primary">${esc(d.spokenTextTitle)}</h2>
      <p class="font-body text-body-md text-on-surface leading-relaxed">${esc(explanation || "—")}</p>
      <div class="flex flex-wrap gap-2 pt-2">
        <button type="button" data-action="play-tts" data-proposal-id="${esc(prop.id)}" data-tts-lang="bn-IN" ${state.busy.tts ? "disabled" : ""}
          class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-sm inline-flex items-center gap-1.5">
          ${state.busy.tts ? icons.spinner("w-4 h-4 animate-spin") : isPlaying ? icons.stop("w-4 h-4") : icons.speaker("w-4 h-4")}
          <span>${esc(isPlaying ? d.stopAudio : d.listenBn)}</span>
        </button>
        <button type="button" data-action="play-tts" data-proposal-id="${esc(prop.id)}" data-tts-lang="hi-IN" ${state.busy.tts ? "disabled" : ""}
          class="min-h-[48px] px-4 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-sm inline-flex items-center gap-1.5">
          ${icons.speaker("w-4 h-4")}<span>${esc(d.listenHi)}</span>
        </button>
      </div>
      ${
        state.ttsNotice
          ? `<div role="status" class="rounded-md bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-2.5 font-label text-label-sm">${esc(state.ttsNotice)}</div>`
          : ""
      }
    </div>
  </section>

  <section class="rounded-xl bg-surface-container p-5 flex flex-col gap-3">
    <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-on-surface">${esc(d.mathTitle)}</h2>
    <div class="rounded-lg bg-surface p-4 flex flex-col gap-2 font-label text-label-sm text-on-surface">
      <div class="flex justify-between"><span>${esc(d.confirmedPlatform)}</span><span class="font-semibold text-risk-low tabular-nums">${esc(fmtInr(prop.confirmed_revenue_inr))}</span></div>
      <div class="flex justify-between"><span>${esc(d.projectedStanding)}</span><span class="font-semibold text-primary tabular-nums">${esc(fmtInr(prop.projected_standing_net_inr))}</span></div>
      <div class="flex justify-between"><span>${esc(d.unconfirmedExternal)}</span><span class="font-semibold tabular-nums">${esc(fmtInr(prop.unconfirmed_external_offer_net_inr))}</span></div>
      <div class="flex justify-between"><span>${esc(d.fallbackNet)} (${esc(fmtKg(prop.fallback_remaining_kg))})</span><span class="tabular-nums">${esc(fmtInr(prop.fallback_net_inr))}</span></div>
      <div class="border-t border-outline/20 pt-2 flex justify-between items-baseline">
        <span class="text-label-md font-semibold">${esc(d.totalNet)}</span>
        <span class="font-display text-headline-md text-primary tabular-nums">${esc(fmtInr(prop.total_net_inr))}</span>
      </div>
      <span class="text-on-surface-variant pt-1">${esc(d.expiresLabel)}: ${esc(fmtTime(prop.expires_at))}</span>
    </div>
  </section>

  <section class="rounded-xl bg-surface-container p-5 flex flex-col gap-3">
    <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-on-surface">${esc(d.allocationsTitle)} (${allocs.length})</h2>
    ${
      allocs.length === 0
        ? `<p class="font-label text-label-sm text-on-surface">${esc(tProposalStatus(state.lang, prop.status))}</p>`
        : `<div class="flex flex-col gap-2">
             ${allocs
               .map(
                 (a) => `<div class="rounded-lg bg-surface p-3 flex flex-wrap items-center justify-between gap-2 font-label text-label-sm">
                   <div>
                     <span class="font-semibold text-on-surface block">${esc(a.buyer_name || a.buyer_id || "Buyer")}</span>
                     <span class="text-on-surface-variant">${esc(a.buyer_type === "standing_platform" ? d.confirmedPlatform : d.unconfirmedExternal)}</span>
                   </div>
                   <div class="text-right tabular-nums">
                     <span class="font-semibold text-primary block">${esc(fmtKg(a.allocated_kg))} @ ${esc(fmtInr(a.price_per_kg))}/kg</span>
                     <span class="text-on-surface-variant">Net ${esc(fmtInr(a.net_inr))}</span>
                   </div>
                 </div>`
               )
               .join("")}
           </div>`
    }

    <details class="rounded-lg bg-surface p-3 mt-1">
      <summary class="font-label text-label-sm font-semibold text-on-surface cursor-pointer min-h-[48px] flex items-center">${esc(d.traceTitle)}</summary>
      <pre class="mt-2 text-xs overflow-x-auto text-on-surface-variant whitespace-pre-wrap break-words">${esc(
        JSON.stringify(trace || { proposal_id: prop.id, unallocated_kg: prop.unallocated_kg, allocations: allocs }, null, 2)
      )}</pre>
    </details>
  </section>`;
}
