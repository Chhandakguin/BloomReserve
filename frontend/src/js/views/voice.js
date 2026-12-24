/**
 * 04 Voice & Review View (BR01 draft-only intake -> explicit POST /api/harvests).
 * Supports real MediaRecorder capture, audio file upload, offline IndexedDB drafts, and manual entry.
 */
import { esc, fmtInr, fmtKg } from "../format.js";
import { getDict, tAmbiguityFlag, tFieldName, tFlower, tStorage } from "../i18n.js";
import { icons } from "../icons.js";
import { canRecordAudio } from "../media.js";

export function renderVoice(state) {
  const d = getDict(state.lang);
  if (!state.session || state.session.role !== "farmer") {
    return `<section class="rounded-xl bg-surface-container p-6 font-body text-body-md text-on-surface">${esc(d.sessionExpiredBanner)}</section>`;
  }
  const ambiguous = state.pendingHarvestSubmission;
  const f = ambiguous?.submitted_payload ?? state.harvestForm;
  const vr = state.voiceResult;
  const recActive = state.voiceRecording;
  const hasMic = canRecordAudio();
  const lockAttr = ambiguous ? "disabled" : "";

  return `<div class="flex flex-col gap-6">
    <header class="flex flex-wrap items-center justify-between gap-2 border-b border-outline/20 pb-3">
      <div class="flex items-center gap-2.5">
        <button type="button" data-action="nav" data-route="home" aria-label="${esc(d.back)}"
          class="min-h-[48px] min-w-[48px] rounded-lg bg-surface-container border border-outline/30 flex items-center justify-center text-on-surface">
          ${icons.back()}
        </button>
        <div>
          <h1 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-primary">${esc(d.voiceTitle)}</h1>
          <span class="font-label text-label-sm text-on-surface-variant">${esc(d.voiceSub)}</span>
        </div>
      </div>
    </header>

    <section class="rounded-xl bg-surface-container p-5 flex flex-col gap-4">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <h2 class="font-headline text-title-md text-on-surface">${esc(d.speakHarvest)}</h2>
        <label class="flex items-center gap-2 font-label text-label-sm text-on-surface">
          <span>${esc(d.speechLangLabel)}</span>
          <select id="voice-lang-hint" data-action="set-speech-lang" class="min-h-[48px] min-w-[120px]">
            <option value="bn" ${state.speechLang === "bn" ? "selected" : ""}>বাংলা (bn)</option>
            <option value="hi" ${state.speechLang === "hi" ? "selected" : ""}>हिन्दी (hi)</option>
            <option value="en" ${state.speechLang === "en" ? "selected" : ""}>English (en)</option>
            <option value="mixed" ${state.speechLang === "mixed" ? "selected" : ""}>${esc(d.speechMixed)}</option>
            <option value="auto" ${state.speechLang === "auto" ? "selected" : ""}>${esc(d.speechAuto)}</option>
          </select>
        </label>
      </div>

      <div class="rounded-lg bg-surface p-4 flex flex-col items-center text-center gap-3">
        ${
          recActive
            ? `<span class="px-3 py-1 rounded-full bg-risk-high-container text-on-risk-high-container border border-risk-high font-label text-label-sm tabular-nums">
                 ${esc(d.recording)} ${esc(state.voiceSeconds.toFixed(1))}s
               </span>
               <button type="button" data-action="voice-stop"
                 class="min-h-[56px] w-full max-w-xs px-5 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center justify-center gap-2">
                 ${icons.stop("w-5 h-5")}<span>${esc(d.stopExtract)}</span>
               </button>`
            : state.busy.voice
              ? `<div class="flex items-center gap-2.5 font-label text-label-md text-on-surface">
                   ${icons.spinner("w-5 h-5 animate-spin text-primary")}
                   <span>${esc(d.extracting)}</span>
                 </div>`
              : `<p class="font-body text-body-md text-on-surface">${esc(hasMic ? d.micReady : d.micDenied)}</p>
                 <button type="button" data-action="voice-start" ${hasMic ? "" : "disabled"}
                   class="min-h-[56px] w-full max-w-xs px-5 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center justify-center gap-2 disabled:opacity-50">
                   ${icons.mic("w-5 h-5")}<span>${esc(d.tapRecord)}</span>
                 </button>
                 <label class="min-h-[48px] px-4 py-2 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-sm inline-flex items-center justify-center cursor-pointer">
                   <span>${esc(d.uploadAudioAlt)}</span>
                   <input type="file" id="voice-file-input" accept="audio/wav,audio/mpeg,audio/ogg,audio/mp4,audio/webm,.wav,.mp3,.ogg,.m4a,.webm" class="sr-only">
                 </label>`
        }
      </div>

      ${
        state.errors.voice
          ? `<div role="alert" class="rounded-lg bg-risk-high-container text-on-risk-high-container border border-risk-high p-3 font-label text-label-sm">${esc(state.errors.voice)}</div>`
          : ""
      }

      ${
        vr
          ? `<div class="rounded-lg bg-risk-low-container text-on-risk-low-container border border-risk-low p-4 flex flex-col gap-2">
               <div class="flex flex-wrap items-center justify-between gap-2">
                 <span class="font-label text-label-md font-semibold">${esc(d.transcriptLabel)}</span>
                 ${
                   vr.confirmation_audio
                     ? `<button type="button" data-action="play-voice-confirm" class="min-h-[48px] px-3 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-sm inline-flex items-center gap-1.5">
                          ${icons.speaker("w-4 h-4")}<span>${esc(d.listenBn)}</span>
                        </button>`
                     : ""
                 }
               </div>
               <p class="font-body text-body-md text-on-surface">${esc(vr.transcript)}</p>
               ${(() => {
                 const needsClarification =
                   (vr.missing_required_fields?.length ?? 0) > 0 ||
                   (vr.ambiguity_flags?.length ?? 0) > 0;
                 const mappedMissing = Array.from(
                   new Set((vr.missing_required_fields || []).map((k) => tFieldName(state.lang, k)))
                 );
                 const mappedAmbiguities = Array.from(
                   new Set((vr.ambiguity_flags || []).map((k) => tAmbiguityFlag(state.lang, k)))
                 );

                 const buildStructuredSummary = (targetLang) => {
                   const td = getDict(targetLang);
                   const draft = vr.draft || {};
                   const parts = [];
                   if (draft.flower_type) parts.push(`${td.flowerType}: ${tFlower(targetLang, draft.flower_type)}`);
                   if (draft.total_kg !== null && draft.total_kg !== undefined && String(draft.total_kg).trim() !== "") {
                     parts.push(`${td.qtyKg}: ${fmtKg(draft.total_kg)}`);
                   }
                   if (draft.storage_condition) {
                     parts.push(`${td.storageCond} ${tStorage(targetLang, draft.storage_condition)}`);
                   }
                   if (draft.district) parts.push(`${td.district}: ${draft.district}`);
                   if (
                     draft.min_acceptable_price_per_kg !== null &&
                     draft.min_acceptable_price_per_kg !== undefined &&
                     String(draft.min_acceptable_price_per_kg).trim() !== ""
                   ) {
                     parts.push(`${td.minSellingPriceLabel}: ${fmtInr(draft.min_acceptable_price_per_kg)}/kg`);
                   }
                   return parts.length > 0
                     ? `<p class="font-label text-label-sm text-on-surface">${esc(parts.join(" • "))}</p>`
                     : "";
                 };

                 // Incomplete or ambiguous draft: NEVER render raw backend confirmation text or disclosures in ANY language.
                 if (needsClarification) {
                   const missingHtml =
                     mappedMissing.length > 0
                       ? `<p class="font-label text-label-sm text-risk-uncertain font-semibold">${esc(d.provideMissingInfoPrompt(mappedMissing.join(", ")))}</p>`
                       : "";
                   const ambiguityHtml =
                     mappedAmbiguities.length > 0
                       ? `<p class="font-label text-label-sm text-risk-high font-semibold">${esc(d.ambiguityLabel)}: ${esc(mappedAmbiguities.join(" "))}</p>`
                       : "";
                   const hiSummary = state.lang === "hi" ? buildStructuredSummary("hi") : "";
                   return `${missingHtml}${ambiguityHtml}<p class="font-label text-label-sm text-on-surface">${esc(d.voiceReviewPrompt)}</p>${hiSummary}`;
                 }

                 // Complete draft: preserve accepted language-specific confirmation behavior.
                 if (state.lang === "en") {
                   const text = vr.confirmation_text_en || d.voiceReviewPrompt;
                   return `<p class="font-label text-label-sm text-on-surface">${esc(text)}</p>`;
                 }
                 if (state.lang === "hi") {
                   const structuredSummary = buildStructuredSummary("hi");
                   const origEn = vr.confirmation_text_en
                     ? `<details class="rounded-md bg-surface px-3 py-2 mt-1">
                          <summary class="font-label text-label-sm font-medium text-on-surface cursor-pointer">${esc(d.originalConfirmEnTitle)}</summary>
                          <p class="mt-1 font-label text-label-sm text-on-surface-variant" lang="en">${esc(vr.confirmation_text_en)}</p>
                        </details>`
                     : "";
                   return `<p class="font-label text-label-sm text-on-surface">${esc(d.voiceReviewPrompt)}</p>${structuredSummary}${origEn}`;
                 }
                 // Bengali (and Santali preview fallback)
                 if (vr.confirmation_text_bn) {
                   return `<p class="font-label text-label-sm text-on-surface">${esc(vr.confirmation_text_bn)}</p>`;
                 }
                 const origEnFallback = vr.confirmation_text_en
                   ? `<details class="rounded-md bg-surface px-3 py-2 mt-1">
                        <summary class="font-label text-label-sm font-medium text-on-surface cursor-pointer">${esc(d.originalConfirmEnTitle)}</summary>
                        <p class="mt-1 font-label text-label-sm text-on-surface-variant" lang="en">${esc(vr.confirmation_text_en)}</p>
                      </details>`
                   : "";
                 return `<p class="font-label text-label-sm text-on-surface">${esc(d.voiceReviewPrompt)}</p>${origEnFallback}`;
               })()}
             </div>`
          : ""
      }
    </section>

    <section id="review-form" class="border-t border-outline/20 pt-5 flex flex-col gap-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="${state.lang === "en" ? "font-display" : "font-headline"} text-headline-md text-primary">${esc(d.reviewTitle)}</h2>
        <button type="button" data-action="new-harvest-form"
          class="min-h-[48px] px-3.5 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-sm">
          ${esc(d.newHarvestBtn)}
        </button>
      </div>

      ${
        ambiguous
          ? `<div role="status" class="rounded-lg bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-3 font-label text-label-sm">
               ${esc(d.ambiguousDraftNotice)}
             </div>`
          : ""
      }

      <form id="harvest-form" data-request-id="${esc(f.client_request_id || "")}" class="grid grid-cols-1 sm:grid-cols-2 gap-4" novalidate>
        <label class="flex flex-col gap-1">
          <span class="font-label text-label-sm text-on-surface font-medium">${esc(d.flowerType)} *</span>
          <select name="flower_type" required ${lockAttr} class="w-full">
            ${["marigold", "rose", "tuberose", "jasmine", "other"]
              .map(
                (ft) =>
                  `<option value="${ft}" ${f.flower_type === ft ? "selected" : ""}>${esc(tFlower(state.lang, ft))}</option>`
              )
              .join("")}
          </select>
        </label>

        <label class="flex flex-col gap-1">
          <span class="font-label text-label-sm text-on-surface font-medium">${esc(d.qtyKg)} *</span>
          <input name="total_kg" type="number" step="0.001" min="0.001" required ${lockAttr} value="${esc(f.total_kg)}" placeholder="100" class="w-full tabular-nums">
        </label>

        <label class="flex flex-col gap-1">
          <span class="font-label text-label-sm text-on-surface font-medium">${esc(d.storageCond)} *</span>
          <select name="storage_condition" required ${lockAttr} class="w-full">
            ${["shaded", "ambient", "refrigerated"]
              .map(
                (sc) =>
                  `<option value="${sc}" ${f.storage_condition === sc ? "selected" : ""}>${esc(tStorage(state.lang, sc))}</option>`
              )
              .join("")}
          </select>
        </label>

        <label class="flex flex-col gap-1">
          <span class="font-label text-label-sm text-on-surface font-medium">${esc(d.district)} *</span>
          <input name="district" type="text" required ${lockAttr} list="known-districts" value="${esc(f.district)}" placeholder="Panskura / Jalpaiguri" class="w-full">
          <datalist id="known-districts">
            <option value="Panskura"></option>
            <option value="Kolaghat"></option>
            <option value="Purba Medinipur"></option>
            <option value="Paschim Medinipur"></option>
            <option value="Jalpaiguri"></option>
            <option value="Kalimpong"></option>
            <option value="Howrah"></option>
            <option value="Nadia"></option>
            <option value="Ranaghat"></option>
            <option value="Kolkata"></option>
            <option value="Siliguri"></option>
            <option value="Malda"></option>
            <option value="Murshidabad"></option>
          </datalist>
          <span class="font-label text-label-sm text-on-surface-variant">${esc(d.districtWeatherHint)}</span>
        </label>

        <label class="flex flex-col gap-1">
          <span class="font-label text-label-sm text-on-surface font-medium">${esc(d.minPrice)} *</span>
          <input name="min_acceptable_price_per_kg" type="number" step="0.01" min="0" required ${lockAttr} value="${esc(f.min_acceptable_price_per_kg)}" placeholder="40.00" class="w-full tabular-nums">
        </label>

        <label class="flex flex-col gap-1">
          <span class="font-label text-label-sm text-on-surface font-medium">${esc(d.fallbackPerKg)}</span>
          <input name="fallback_net_per_kg" type="number" step="0.01" min="0" ${lockAttr} value="${esc(f.fallback_net_per_kg)}" placeholder="15.00" class="w-full tabular-nums">
        </label>

        ${
          state.errors.harvestForm
            ? `<div role="alert" class="sm:col-span-2 rounded-lg bg-risk-high-container text-on-risk-high-container border border-risk-high p-3 font-label text-label-sm">${esc(state.errors.harvestForm)}</div>`
            : ""
        }

        ${
          state.notices.harvestForm
            ? `<div role="status" class="sm:col-span-2 rounded-lg bg-risk-low-container text-on-risk-low-container border border-risk-low p-4 flex flex-wrap items-center justify-between gap-3">
                 <span class="font-label text-label-md font-semibold">${esc(state.notices.harvestForm)}</span>
                 ${
                   state.lastCreatedLotId
                     ? `<button type="button" data-action="open-inspect" data-lot-id="${esc(state.lastCreatedLotId)}"
                          class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-md inline-flex items-center gap-1.5">
                          <span>${esc(d.goInspect)}</span>${icons.arrowRight("w-4 h-4")}
                        </button>`
                     : ""
                 }
               </div>`
            : ""
        }

        ${
          state.notices.localCleanup
            ? `<div role="status" class="sm:col-span-2 rounded-lg bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-3 font-label text-label-sm">${esc(state.notices.localCleanup)}</div>`
            : ""
        }

        <div class="sm:col-span-2 flex flex-wrap gap-3 pt-2">
          <button type="submit" ${state.busy.harvestSave ? "disabled" : ""}
            class="min-h-[52px] flex-1 px-6 py-3 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center justify-center gap-2 disabled:opacity-60">
            ${state.busy.harvestSave ? icons.spinner() : ""}
            <span>${esc(state.busy.harvestSave ? d.savingHarvest : ambiguous ? d.retryExactSubmit : d.saveHarvest)}</span>
          </button>
          ${
            ambiguous
              ? ""
              : `<button type="button" data-action="save-draft-offline"
                   class="min-h-[52px] px-5 py-3 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-md">
                   ${esc(d.saveDraftOffline)}
                 </button>`
          }
        </div>
      </form>
    </section>
  </div>`;
}
