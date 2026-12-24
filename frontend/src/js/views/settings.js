/**
 * 10 Settings, Language, Offline Drafts & Real Server Session View.
 * Zero fake session expiry or fake recovery simulators.
 */
import { esc, fmtKg, fmtTime } from "../format.js";
import { getDict, tFlower } from "../i18n.js";
import { icons } from "../icons.js";

export function renderSettings(state, ctx) {
  const d = getDict(state.lang);
  const isFarmer = Boolean(state.session && state.session.role === "farmer");
  const wsId = state.session && state.session.workspace_id;
  const drafts = isFarmer
    ? (state.offlineDrafts || []).filter((dr) => dr && String(dr.workspace_id) === String(wsId))
    : [];
  const online = ctx.isOnline();

  return `<div class="flex flex-col gap-6">
    <header class="flex items-center gap-2.5 border-b border-outline/20 pb-3">
      <button type="button" data-action="nav" data-route="home" aria-label="${esc(d.back)}"
        class="min-h-[48px] min-w-[48px] rounded-lg bg-surface-container border border-outline/30 flex items-center justify-center text-on-surface">
        ${icons.back()}
      </button>
      <div>
        <h1 class="${state.lang === "en" ? "font-display" : "font-headline"} text-title-lg text-primary">${esc(d.settingsTitle)}</h1>
        <span class="font-label text-label-sm text-on-surface-variant">${esc(d.settingsSub)}</span>
      </div>
    </header>

    <section class="rounded-xl bg-surface-container p-5 flex flex-col gap-4">
      <h2 class="font-headline text-title-md text-on-surface">${esc(d.interfaceLang)}</h2>
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-2">
        ${[
          ["bn", "বাংলা", "font-headline"],
          ["hi", "हिन्दी", "font-headline"],
          ["en", "English", "font-label"],
          ["sat", "ᱥᱟᱱᱛᱟᱲᱤ", "font-santali"],
        ]
          .map(
            ([code, label, font]) => `<button type="button" data-action="set-lang" data-lang="${code}"
              class="min-h-[48px] px-3 rounded-md ${font} text-label-md ${
                state.lang === code
                  ? "bg-primary text-on-primary"
                  : "bg-surface border border-outline/30 text-on-surface"
              }">${label}</button>`
          )
          .join("")}
      </div>
      ${
        state.lang === "sat"
          ? `<div role="status" class="rounded-lg bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-3 font-label text-label-sm">${esc(d.santaliNotice)}</div>`
          : ""
      }
      <label class="flex flex-col gap-1">
        <span class="font-label text-label-sm font-semibold text-on-surface">${esc(d.speechDefault)}</span>
        <select id="settings-speech-lang" name="speech_lang" data-action="set-speech-lang" class="w-full">
          <option value="bn" ${state.speechLang === "bn" ? "selected" : ""}>বাংলা (Bengali)</option>
          <option value="hi" ${state.speechLang === "hi" ? "selected" : ""}>हिन्दी (Hindi)</option>
          <option value="en" ${state.speechLang === "en" ? "selected" : ""}>English</option>
          <option value="mixed" ${state.speechLang === "mixed" ? "selected" : ""}>${esc(d.speechMixed)}</option>
          <option value="auto" ${state.speechLang === "auto" ? "selected" : ""}>${esc(d.speechAuto)}</option>
        </select>
      </label>
      <label class="flex items-center justify-between min-h-[48px] rounded-lg bg-surface px-3 cursor-pointer">
        <span class="font-label text-label-sm text-on-surface">${esc(d.audioToggle)}</span>
        <input id="settings-audio-pref" name="audio_enabled" type="checkbox" data-action="toggle-audio-pref" ${state.audioEnabled ? "checked" : ""}>
      </label>
    </section>

    <section class="rounded-xl bg-surface-container p-5 flex flex-col gap-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="font-headline text-title-md text-on-surface">${esc(d.networkStatusTitle)}</h2>
        ${
          !online
            ? `<span role="status" class="px-2.5 py-0.5 rounded-full font-label text-label-sm bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain">${esc(d.offline)}</span>`
            : ""
        }
      </div>

      ${
        !isFarmer
          ? ""
          : drafts.length === 0
            ? `<p class="font-label text-label-sm text-on-surface">${esc(d.noDrafts)}</p>`
            : drafts
                .map((draft) => {
                  const isReconcileLocked = draft.sync_status === "reconciliation_required";
                  const isAmbiguous =
                    !isReconcileLocked && draft.sync_status === "ambiguous_unconfirmed" && draft.submitted_payload;
                  const display =
                    (isReconcileLocked || isAmbiguous) && draft.submitted_payload ? draft.submitted_payload : draft;
                  const badgeText = isReconcileLocked
                    ? d.draftReconcileRequired
                    : isAmbiguous
                      ? d.draftAmbiguous
                      : d.draftUnconfirmed;
                  return `<div class="rounded-lg bg-surface p-3 flex flex-col gap-2">
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <span class="font-label text-label-md font-semibold text-on-surface">${esc(tFlower(state.lang, display.flower_type))} — ${esc(fmtKg(display.total_kg))}</span>
                    <span class="px-2 py-0.5 rounded-full bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain font-label text-label-sm">${esc(badgeText)}</span>
                  </div>
                  <span class="font-label text-label-sm text-on-surface-variant">${esc(display.district || "—")} • ${esc(fmtTime(draft.saved_at))}</span>
                  <div class="flex flex-wrap gap-2">
                    ${
                      isReconcileLocked
                        ? `<button type="button" data-action="check-draft-status" data-draft-id="${esc(draft.client_request_id)}" class="min-h-[48px] px-3.5 rounded-md bg-primary text-on-primary font-label text-label-sm">${esc(d.checkDraftStatus)}</button>`
                        : isAmbiguous
                          ? `<button type="button" data-action="retry-ambiguous-draft" data-draft-id="${esc(draft.client_request_id)}" class="min-h-[48px] px-3.5 rounded-md bg-primary text-on-primary font-label text-label-sm">${esc(d.retryExactSubmit)}</button>`
                          : `<button type="button" data-action="submit-draft" data-draft-id="${esc(draft.client_request_id)}" class="min-h-[48px] px-3.5 rounded-md bg-primary text-on-primary font-label text-label-sm">${esc(d.submitDraft)}</button>`
                    }
                    ${
                      isReconcileLocked
                        ? ""
                        : `<button type="button" data-action="delete-draft" data-draft-id="${esc(draft.client_request_id)}" class="min-h-[48px] px-3.5 rounded-md bg-surface-container border border-outline/30 text-on-surface font-label text-label-sm">${esc(d.deleteDraft)}</button>`
                    }
                  </div>
                </div>`;
                })
                .join("")
      }
    </section>

    <section class="rounded-xl bg-surface-container p-5 flex flex-col gap-3">
      <h2 class="font-headline text-title-md text-on-surface">${esc(d.helpAndPoliciesTitle)}</h2>
      <div class="flex flex-wrap gap-2">
        <button type="button" data-action="nav" data-route="how-it-works" class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-sm">${esc(d.infoHowItWorks.shortLabel)}</button>
        <button type="button" data-action="nav" data-route="how-to-use" class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-sm">${esc(d.infoHowToUse.shortLabel)}</button>
        <button type="button" data-action="nav" data-route="privacy" class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-sm">${esc(d.infoPrivacy.shortLabel)}</button>
        <button type="button" data-action="nav" data-route="terms" class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-sm">${esc(d.infoTerms.shortLabel)}</button>
        <button type="button" data-action="nav" data-route="cancellation-policy" class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-sm">${esc(d.infoCancellation.shortLabel)}</button>
      </div>
    </section>

    <section class="rounded-xl bg-surface-container p-5 flex flex-col gap-3">
      <h2 class="font-headline text-title-md text-on-surface">${esc(d.sessionTitle)}</h2>
      ${
        state.session
          ? `<div class="rounded-lg bg-surface p-3 flex flex-col gap-1 font-label text-label-sm text-on-surface">
               <span><strong>${esc(d.workspaceIdLabel)}:</strong> <code class="break-all">${esc(state.session.workspace_id)}</code></span>
               <span><strong>${esc(d.roleLabel)}:</strong> ${esc(state.session.role === "buyer" ? d.buyerDemo : d.farmerView)} (${esc(state.session.mode === "demo" || state.session.mode === "demo_isolated" ? d.demoWorkspaceLabel : state.session.mode)})</span>
               <span><strong>${esc(d.expiresLabel)}:</strong> ${esc(fmtTime(state.session.expires_at))}</span>
             </div>`
          : `<div role="alert" class="rounded-lg bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-3 font-label text-label-sm">${esc(d.sessionExpiredBanner)}</div>`
      }
      <div class="flex flex-wrap gap-2.5">
        <button type="button" data-action="verify-session" class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-sm">${esc(d.checkSession)}</button>
        <button type="button" data-action="start-demo-session" class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-sm">${esc(d.newDemoSession)}</button>
      </div>
      ${
        state.notices.settings
          ? `<div role="status" class="rounded-lg bg-surface p-3 font-label text-label-sm text-on-surface">${esc(state.notices.settings)}</div>`
          : ""
      }
    </section>
  </div>`;
}
