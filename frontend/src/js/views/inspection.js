/**
 * 05 Inspection & Risk View (BR02 2-Gate Vision Guard + BR03 Open-Meteo & ICAR Qualitative Risk).
 * Uses real Canvas JPEG compression and live backend `/api/harvests/{id}/inspect`.
 */
import { esc, fmtKg, riskBadgeClass } from "../format.js";
import { getDict, tCondition, tFlower, tRisk, tWeatherStatus } from "../i18n.js";
import { icons } from "../icons.js";

export function renderInspection(state) {
  const d = getDict(state.lang);
  if (!state.session || state.session.role !== "farmer") {
    return `<section class="rounded-xl bg-surface-container p-6 font-body text-body-md text-on-surface">${esc(d.sessionExpiredBanner)}</section>`;
  }
  const lots = state.harvests || [];
  const selectedLot = lots.find((l) => l.id === state.inspectLotId) || lots[0] || null;
  const imgState = state.inspectImage;
  const res = state.inspectResult;

  return `<div class="flex flex-col gap-6">
    <header class="flex items-center justify-between gap-2 border-b border-outline/20 pb-3">
      <div class="flex items-center gap-2.5">
        <button type="button" data-action="nav" data-route="home" aria-label="${esc(d.back)}"
          class="min-h-[48px] min-w-[48px] rounded-lg bg-surface-container border border-outline/30 flex items-center justify-center text-on-surface">
          ${icons.back()}
        </button>
        <div>
          <h1 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-primary">${esc(d.inspectTitle)}</h1>
          <span class="font-label text-label-sm text-on-surface-variant">${esc(d.inspectSub)}</span>
        </div>
      </div>
    </header>

    ${
      lots.length === 0
        ? `<div class="rounded-xl bg-surface-container p-6 text-center flex flex-col items-center gap-3">
             <p class="font-body text-body-md text-on-surface">${esc(d.emptyHeading)}</p>
             <button type="button" data-action="open-voice" data-mode="voice" class="min-h-[48px] px-5 rounded-md bg-primary text-on-primary font-label text-label-md">${esc(d.speakHarvest)}</button>
           </div>`
        : `<section class="rounded-xl bg-surface-container p-5 flex flex-col gap-4">
             <label class="flex flex-col gap-1">
               <span class="font-label text-label-sm font-semibold text-on-surface">${esc(d.selectLot)}</span>
               <select id="inspect-lot-select" data-action="set-inspect-lot" class="w-full">
                 ${lots
                   .map(
                     (lot) =>
                       `<option value="${esc(lot.id)}" ${selectedLot && lot.id === selectedLot.id ? "selected" : ""}>${esc(tFlower(state.lang, lot.flower_type))} — ${esc(fmtKg(lot.total_kg))}${lot.district ? ` (${esc(lot.district)})` : ""}</option>`
                   )
                   .join("")}
               </select>
             </label>

             <div class="grid grid-cols-2 gap-2.5">
               <label class="min-h-[48px] px-3 rounded-md bg-primary text-on-primary font-label text-label-md inline-flex items-center justify-center gap-1.5 cursor-pointer">
                 ${icons.camera("w-4 h-4")}<span>${esc(d.cameraBtn)}</span>
                 <input type="file" id="inspect-camera-input" accept="image/*" capture="environment" class="sr-only">
               </label>
               <label class="min-h-[48px] px-3 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center justify-center gap-1.5 cursor-pointer">
                 <span>${esc(d.galleryBtn)}</span>
                 <input type="file" id="inspect-gallery-input" accept="image/jpeg,image/png,image/webp" class="sr-only">
               </label>
             </div>

             ${
               state.busy.compress
                 ? `<div class="rounded-lg bg-surface p-3 flex items-center gap-2.5 font-label text-label-sm text-on-surface">
                      ${icons.spinner("w-4 h-4 animate-spin text-primary")}<span>${esc(d.compressing)}</span>
                    </div>`
                 : ""
             }

             ${
               imgState
                 ? `<div class="rounded-lg bg-surface p-3 flex items-center gap-3">
                      <img src="${esc(imgState.previewUrl)}" alt="Harvest photo preview" class="w-20 h-20 rounded-lg object-cover border border-outline/20 shrink-0">
                      <div class="min-w-0 flex-1">
                        <span class="font-label text-label-md font-semibold text-on-surface block truncate">${esc(imgState.filename)}</span>
                        <span class="font-label text-label-sm text-on-surface-variant block tabular-nums">${esc(imgState.width)}×${esc(imgState.height)} px • ${(imgState.compressedBytes / 1024).toFixed(1)} KB (was ${(imgState.originalBytes / 1024).toFixed(1)} KB)</span>
                      </div>
                    </div>
                    <button type="button" data-action="run-inspection" ${state.busy.inspect || state.busy.compress ? "disabled" : ""}
                      class="min-h-[52px] w-full px-5 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center justify-center gap-2 disabled:opacity-60">
                      ${state.busy.inspect ? icons.spinner() : ""}
                      <span>${esc(state.busy.inspect ? d.inspecting : d.inspectNow)}</span>
                    </button>`
                 : ""
             }

             ${
               state.errors.inspect
                 ? `<div role="alert" class="rounded-lg bg-risk-high-container text-on-risk-high-container border border-risk-high p-3 font-label text-label-sm">${esc(state.errors.inspect)}</div>`
                 : ""
             }
           </section>

           ${res ? renderInspectionResult(state, res, d) : ""}`
    }
  </div>`;
}

function renderInspectionResult(state, res, d) {
  const isRejected = res.observed_condition === "rejected" || res.vision_gate1_is_flower === false;
  const isUncertain = res.abstained || res.observed_condition === "uncertain" || res.freshness_risk === "uncertain";
  const boxCls = isRejected
    ? "bg-risk-high-container text-on-risk-high-container border-risk-high"
    : isUncertain
      ? "bg-risk-uncertain-container text-on-risk-uncertain-container border-risk-uncertain"
      : "bg-risk-low-container text-on-risk-low-container border-risk-low";

  // P3-14: Explicit language selection — NEVER show Bengali narratives as Hindi!
  const lang = state.lang;
  let flowerDisplay;
  let visualNotes;
  let riskSummary;
  let originalEnNotes = null;

  if (lang === "en") {
    flowerDisplay = tFlower("en", res.detected_flower_type);
    visualNotes = res.visual_notes_en || "";
    riskSummary = res.risk_summary_en || "";
  } else if (lang === "hi") {
    flowerDisplay = tFlower("hi", res.detected_flower_type);
    const condHi = tCondition("hi", res.observed_condition);
    const riskHi = tRisk("hi", res.freshness_risk);
    visualNotes = d.hiInspectObsSummary(flowerDisplay, condHi);
    riskSummary = d.hiInspectRiskSummary(riskHi);
    if (res.visual_notes_en || res.risk_summary_en) {
      originalEnNotes = [res.visual_notes_en, res.risk_summary_en].filter(Boolean).join(" — ");
    }
  } else {
    // Bengali (or Santali fallback to Bengali narrative)
    flowerDisplay = res.flower_name_bn || tFlower("bn", res.detected_flower_type);
    visualNotes = res.visual_notes_bn || "";
    riskSummary = res.risk_summary_bn || "";
    if (!visualNotes && res.visual_notes_en) {
      originalEnNotes = [res.visual_notes_en, res.risk_summary_en].filter(Boolean).join(" — ");
    }
  }

  const weatherSource = res.risk_assumptions && res.risk_assumptions.weather_source;
  const weatherStatusText = tWeatherStatus(lang, weatherSource && weatherSource.status);

  return `<section class="border-t border-outline/20 pt-5 flex flex-col gap-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-headline-md text-primary">${esc(d.riskResultTitle)}</h2>
      <span class="inline-flex items-center gap-1.5 px-3 py-1 rounded-full font-label text-label-md font-semibold ${riskBadgeClass(res.freshness_risk)}">
        ${esc(tRisk(state.lang, res.freshness_risk))}
      </span>
    </div>

    <div role="${isRejected ? "alert" : "status"}" class="rounded-lg border p-4 flex flex-col gap-1.5 ${boxCls}">
      <span class="font-label text-label-md font-semibold">${esc(d.visionResultTitle)}: ${esc(tCondition(state.lang, res.observed_condition))}</span>
      <span class="font-label text-label-sm">${esc(flowerDisplay)}</span>
      ${visualNotes ? `<p class="font-body text-body-md mt-1">${esc(visualNotes)}</p>` : ""}
    </div>

    <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
      <div class="border-l-2 border-primary pl-3">
        <span class="font-label text-label-sm text-on-surface-variant uppercase">${esc(d.riskResultTitle)}</span>
        ${riskSummary ? `<p class="font-body text-body-md text-on-surface mt-1">${esc(riskSummary)}</p>` : ""}
      </div>
      <div class="border-l-2 border-outline/30 pl-3 flex flex-col gap-1">
        <span class="font-label text-label-sm text-on-surface-variant uppercase">Open-Meteo</span>
        ${
          res.weather_temp_c !== null && res.weather_temp_c !== undefined
            ? `<span class="font-label text-body-md font-semibold tabular-nums">${esc(res.weather_temp_c)}°C • ${esc(res.weather_humidity_pct)}% RH • ${esc(res.weather_rain_mm)} mm</span>`
            : `<span class="font-label text-label-sm text-on-surface">${esc(weatherStatusText)}</span>`
        }
        <span class="font-label text-label-sm text-on-surface-variant">${esc(d.weatherNote)}</span>
      </div>
    </div>

    ${
      originalEnNotes
        ? `<details class="rounded-lg bg-surface-container p-3">
             <summary class="font-label text-label-sm font-semibold text-on-surface cursor-pointer min-h-[48px] flex items-center">${esc(d.originalNotesEnTitle)}</summary>
             <p class="mt-2 font-body text-body-sm text-on-surface-variant" lang="en">${esc(originalEnNotes)}</p>
           </details>`
        : ""
    }

    <p class="font-label text-label-sm text-on-surface-variant">${esc(d.noFakeHours)}</p>

    <div class="flex flex-wrap gap-3 pt-1">
      <button type="button" data-action="nav" data-route="home"
        class="min-h-[52px] flex-1 px-5 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center justify-center gap-2">
        <span>${esc(d.openHome)}</span>${icons.arrowRight("w-4 h-4")}
      </button>
    </div>
  </section>`;
}
