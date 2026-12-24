/**
 * Persistent Multilingual Help & Policy Information Pages (Phases A & F).
 * Accessible from Welcome and Settings without requiring authentication.
 * All copy comes strictly from the shared deterministic i18n dictionary (EN, BN, HI; SAT preview-only).
 */
import { esc } from "../format.js";
import { getDict } from "../i18n.js";
import { icons, logoSvg } from "../icons.js";

const INFO_ROUTE_KEYS = {
  "how-it-works": "infoHowItWorks",
  "how-to-use": "infoHowToUse",
  privacy: "infoPrivacy",
  terms: "infoTerms",
  "cancellation-policy": "infoCancellation",
};

export function renderInfoPage(state, route) {
  const d = getDict(state.lang);
  const pageKey = INFO_ROUTE_KEYS[route] || "infoHowItWorks";
  const page = d[pageKey] || d.infoHowItWorks;
  const backRoute = state.session ? (state.session.role === "buyer" ? "buyer" : "home") : "welcome";

  const content = `<div class="flex flex-col gap-6">
    <header class="flex flex-wrap items-center justify-between gap-3 border-b border-outline/20 pb-3">
      <div class="flex items-center gap-2.5">
        <button type="button" data-action="nav" data-route="${esc(backRoute)}" aria-label="${esc(d.back)}"
          class="min-h-[48px] min-w-[48px] rounded-lg bg-surface-container border border-outline/30 flex items-center justify-center text-on-surface">
          ${icons.back()}
        </button>
        <div>
          <h1 class="${state.lang === "en" ? "font-display" : "font-headline"} text-headline-md text-primary">${esc(page.title)}</h1>
          <span class="font-label text-label-sm text-on-surface-variant">${esc(page.subtitle)}</span>
        </div>
      </div>
      ${
        !state.session
          ? `<div class="flex items-center gap-2">
               <button type="button" data-action="toggle-lang" class="min-h-[48px] px-3 rounded-lg bg-surface-container border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center">${esc(d.switchLangLabel)}</button>
             </div>`
          : ""
      }
    </header>

    ${
      state.lang === "sat"
        ? `<div role="status" class="rounded-lg bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-3 font-label text-label-sm">${esc(d.santaliNotice)}</div>`
        : ""
    }

    <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
      ${(page.sections || [])
        .map(
          (sec) => `<section class="rounded-xl bg-surface-container p-5 flex flex-col gap-2">
            <h2 class="font-headline text-title-md text-primary">${esc(sec.heading)}</h2>
            <p class="font-body text-body-md text-on-surface leading-relaxed">${esc(sec.body)}</p>
          </section>`
        )
        .join("")}
    </div>

    <nav aria-label="${esc(d.helpAndPoliciesTitle)}" class="border-t border-outline/20 pt-4 flex flex-wrap gap-2">
      ${Object.entries(INFO_ROUTE_KEYS)
        .filter(([, k]) => Boolean(d[k]))
        .map(
          ([r, k]) => `<button type="button" data-action="nav" data-route="${esc(r)}" ${r === route ? 'aria-current="page"' : ""}
            class="min-h-[48px] px-3.5 rounded-md font-label text-label-sm ${
              r === route
                ? "bg-primary text-on-primary"
                : "bg-surface-container border border-outline/30 text-on-surface"
            }">${esc(d[k].shortLabel)}</button>`
        )
        .join("")}
    </nav>
  </div>`;

  // When unauthenticated (outside the authenticated shell), wrap cleanly with brand header.
  if (!state.session) {
    return `<div class="min-h-screen max-w-md md:max-w-4xl lg:max-w-[1440px] mx-auto px-5 md:px-8 py-6 md:py-8 flex flex-col gap-6">
      <div class="flex items-center justify-between gap-2">
        <button type="button" data-action="nav" data-route="welcome" class="flex items-center gap-2.5 text-left min-h-[48px]">
          ${logoSvg("w-8 h-8 text-primary shrink-0", "fill-surface")}
          <span class="font-display text-title-md text-primary">${esc(d.brand)}</span>
        </button>
        <button type="button" data-action="nav" data-route="welcome" class="min-h-[48px] px-4 rounded-md bg-primary text-on-primary font-label text-label-sm">${esc(d.back)}</button>
      </div>
      <main id="main-content">${content}</main>
    </div>`;
  }

  return content;
}
