/**
 * 02 Guided 3-step Onboarding View (Predict / Protect / Recover).
 */
import { esc } from "../format.js";
import { getDict } from "../i18n.js";
import { icons } from "../icons.js";

export function renderOnboarding(state) {
  const d = getDict(state.lang);
  const idx = Math.max(0, Math.min(2, state.onboardingStep || 0));
  const current = d.obSteps[idx];

  return `<div class="min-h-screen w-full max-w-md md:max-w-4xl lg:max-w-[1440px] mx-auto px-5 md:px-8 lg:px-12 py-6 md:py-10 flex flex-col justify-between gap-6">
    <header class="flex items-center justify-between gap-2 pb-4 border-b border-outline/20">
      <div class="flex items-center gap-2">
        <button type="button" data-action="nav" data-route="welcome" aria-label="${esc(d.back)}" class="min-h-[48px] min-w-[48px] rounded-lg bg-surface-container border border-outline/30 flex items-center justify-center text-on-surface">
          ${icons.back()}
        </button>
        <span class="font-display text-title-md text-primary">${esc(d.brand)}</span>
      </div>
      <div class="flex items-center gap-2">
        <button type="button" data-action="toggle-lang" class="min-h-[48px] px-3 rounded-lg bg-surface-container border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center">${esc(d.switchLangLabel)}</button>
        <button type="button" data-action="complete-onboarding" class="min-h-[48px] px-4 rounded-lg bg-surface-container text-on-surface font-label text-label-md inline-flex items-center font-medium">${esc(d.skip)}</button>
      </div>
    </header>

    <main id="main-content" class="flex flex-col gap-6 my-auto">
      <div class="flex items-center justify-between gap-2">
        <span class="font-label text-label-sm text-on-surface-variant uppercase tracking-wide">${esc(current.counter)}</span>
        <div class="flex gap-1.5" aria-hidden="true">
          ${[0, 1, 2]
            .map(
              (i) =>
                `<span class="${i === idx ? "w-6 bg-primary" : "w-2 bg-surface-container"} h-2 rounded-full"></span>`
            )
            .join("")}
        </div>
      </div>

      <h1 class="${state.lang === "en" ? "font-display" : "font-headline"} text-headline-lg text-primary leading-snug">${esc(current.title)}</h1>
      <p class="font-body text-body-lg text-on-surface-variant leading-relaxed">${esc(current.desc)}</p>

      <div class="grid grid-cols-1 md:grid-cols-3 gap-4 border-t border-outline/20 pt-5">
        ${d.obSteps
          .map(
            (step, i) => `<button type="button" data-action="ob-step" data-step="${i}"
              class="min-h-[72px] text-left p-4 rounded-xl flex flex-col gap-1 ${
                i === idx
                  ? "bg-surface-container border-2 border-primary"
                  : "bg-surface-container/60 border border-outline/20"
              }">
              <span class="font-display text-title-md text-on-surface">${esc(step.label)}</span>
              <span class="font-label text-label-sm ${i === idx ? "text-on-surface" : "text-on-surface-variant"}">${esc(step.sub)}</span>
            </button>`
          )
          .join("")}
      </div>
    </main>

    <footer class="rounded-xl bg-surface-container p-4 flex items-center justify-between gap-3">
      <button type="button" data-action="ob-step" data-step="${idx - 1}" ${idx === 0 ? "disabled" : ""}
        class="min-h-[48px] px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md disabled:opacity-40">
        ${esc(d.back)}
      </button>
      ${
        idx < 2
          ? `<button type="button" data-action="ob-step" data-step="${idx + 1}"
               class="min-h-[48px] px-6 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center gap-2">
               <span>${esc(d.next)}</span>${icons.arrowRight("w-4 h-4")}
             </button>`
          : `<button type="button" data-action="complete-onboarding"
               class="min-h-[48px] px-6 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center gap-2">
               <span>${esc(d.obStart)}</span>${icons.arrowRight("w-4 h-4")}
             </button>`
      }
    </footer>
  </div>`;
}
