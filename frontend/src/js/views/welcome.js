/**
 * 01 Welcome View — Language selection + real server-issued demo session creation.
 */
import { esc } from "../format.js";
import { getDict } from "../i18n.js";
import { icons, logoSvg } from "../icons.js";

export function renderWelcome(state, ctx) {
  const d = getDict(state.lang);
  const langBtn = (code, title, sub, fontCls = "font-headline") => {
    const active = state.lang === code;
    return `<button type="button" data-action="set-lang" data-lang="${code}" aria-checked="${active}"
      class="min-h-[56px] px-3.5 py-2.5 rounded-lg text-left flex items-center justify-between transition-colors ${
        active
          ? "bg-primary border-2 border-primary text-on-primary"
          : "bg-surface-container border border-outline/30 text-on-surface hover:opacity-90"
      }">
      <span>
        <span class="${fontCls} text-title-md block leading-tight">${title}</span>
        <span class="font-label text-label-sm ${active ? "text-on-primary/90" : "text-on-surface"}">${esc(sub)}</span>
      </span>
      ${active ? icons.check("w-5 h-5 shrink-0") : ""}
    </button>`;
  };

  return `<div class="min-h-screen w-full max-w-md md:max-w-4xl lg:max-w-[1440px] mx-auto px-5 md:px-8 lg:px-12 py-6 md:py-10 flex flex-col justify-between gap-6">
    <header class="flex flex-wrap items-center justify-between gap-2 border-b border-outline/20 pb-4">
      <div class="flex items-center gap-2.5">
        ${logoSvg("w-9 h-9 text-primary shrink-0", "fill-surface")}
        <div>
          <span class="font-display text-title-lg text-primary block leading-none">${esc(d.brand)}</span>
          <span class="font-label text-label-sm text-on-surface-variant">${esc(d.tagline)}</span>
        </div>
      </div>
      <div class="flex items-center gap-2">
        <span class="px-2.5 py-1 rounded-full bg-surface-container text-on-surface font-label text-label-sm font-medium">${esc(d.demoBadge)}</span>
        <button type="button" data-action="toggle-lang" class="min-h-[48px] px-3 rounded-lg bg-surface-container border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center">${esc(d.switchLangLabel)}</button>
      </div>
    </header>

    <main id="main-content" class="grid grid-cols-1 lg:grid-cols-12 gap-8 items-center my-auto">
      <section class="lg:col-span-6 flex flex-col gap-4">
        <p class="font-label text-label-sm text-on-surface-variant uppercase tracking-wide">${esc(d.welcomeEyebrow)}</p>
        <h1 class="${state.lang === "en" ? "font-display" : state.lang === "sat" ? "font-santali" : "font-headline"} text-display-lg-mobile md:text-display-lg text-primary leading-snug">
          ${esc(d.welcomeTitle)}
        </h1>
        <p class="font-body text-body-lg text-on-surface-variant leading-relaxed">
          ${esc(d.welcomeBody)}
        </p>
      </section>

      <section class="lg:col-span-6 flex flex-col gap-4">
        <p class="font-label text-label-md text-on-surface font-medium">${esc(d.chooseLang)}</p>
        <div class="grid grid-cols-2 gap-2.5" role="radiogroup" aria-label="${esc(d.chooseLang)}">
          ${langBtn("bn", "বাংলা", d.langBnSub, "font-headline")}
          ${langBtn("en", "English", d.langEnSub, "font-label font-semibold")}
          ${langBtn("hi", "हिन्दी", d.langHiSub, "font-headline")}
          ${langBtn("sat", "ᱥᱟᱱᱛᱟᱲᱤ (Preview)", d.langSatSub, "font-santali font-semibold")}
        </div>

        ${
          state.lang === "sat"
            ? `<div role="status" class="rounded-lg bg-risk-uncertain-container text-on-risk-uncertain-container border border-risk-uncertain p-3 font-label text-label-sm">${esc(d.santaliNotice)}</div>`
            : ""
        }

        <div class="rounded-xl bg-surface-container p-4 flex flex-col gap-3">
          <div class="flex items-center justify-between gap-2">
            <span class="font-label text-label-sm text-on-surface font-semibold">${esc(d.sessionPanelTitle)}</span>
            <span class="font-label text-label-sm text-on-surface">${esc(d.noSignup)}</span>
          </div>

          ${
            state.session
              ? `<p class="font-label text-label-sm text-on-surface">${esc(d.returningHint)}</p>
                 <button type="button" data-action="nav" data-route="home" class="min-h-[56px] w-full px-6 py-3 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center justify-center gap-2 hover:opacity-95">
                   <span>${esc(d.openHome)}</span>${icons.arrowRight()}
                 </button>
                 <button type="button" data-action="start-demo-session" ${state.busy.session ? "disabled" : ""} class="min-h-[48px] w-full px-4 rounded-md bg-surface border border-outline/30 text-on-surface font-label text-label-md inline-flex items-center justify-center gap-2">
                   <span>${esc(d.newDemoSession)}</span>
                 </button>`
              : `<button type="button" data-action="start-demo-session" ${state.busy.session ? "disabled" : ""} class="min-h-[56px] w-full px-6 py-3 rounded-md bg-primary text-on-primary font-label text-label-lg inline-flex items-center justify-center gap-2 hover:opacity-95 disabled:opacity-60">
                   ${state.busy.session ? icons.spinner() : ""}
                   <span>${esc(state.busy.session ? d.creatingSession : d.getStarted)}</span>
                   ${state.busy.session ? "" : icons.arrowRight()}
                 </button>`
          }

          ${
            state.errors.session
              ? `<div role="alert" class="rounded-lg bg-risk-high-container text-on-risk-high-container border border-risk-high p-3 flex items-center justify-between gap-2">
                   <span class="font-label text-label-sm">${esc(d.sessionErrPrefix)} ${esc(state.errors.session)}</span>
                   <button type="button" data-action="start-demo-session" class="min-h-[48px] px-3 rounded-md bg-primary text-on-primary font-label text-label-sm shrink-0">${esc(d.retry)}</button>
                 </div>`
              : ""
          }
        </div>
      </section>
    </main>

    <footer class="border-t border-outline/20 pt-4 flex flex-col gap-3 text-on-surface-variant font-label text-label-sm">
      <nav aria-label="${esc(d.helpAndPoliciesTitle)}" class="flex flex-wrap items-center gap-x-4 gap-y-2">
        <button type="button" data-action="nav" data-route="how-it-works" class="min-h-[48px] px-2 text-primary underline underline-offset-4 font-medium">${esc(d.infoHowItWorks.shortLabel)}</button>
        <button type="button" data-action="nav" data-route="how-to-use" class="min-h-[48px] px-2 text-primary underline underline-offset-4 font-medium">${esc(d.infoHowToUse.shortLabel)}</button>
        <button type="button" data-action="nav" data-route="privacy" class="min-h-[48px] px-2 text-primary underline underline-offset-4 font-medium">${esc(d.infoPrivacy.shortLabel)}</button>
        <button type="button" data-action="nav" data-route="terms" class="min-h-[48px] px-2 text-primary underline underline-offset-4 font-medium">${esc(d.infoTerms.shortLabel)}</button>
        <button type="button" data-action="nav" data-route="cancellation-policy" class="min-h-[48px] px-2 text-primary underline underline-offset-4 font-medium">${esc(d.infoCancellation.shortLabel)}</button>
      </nav>
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span>${esc(d.brand)} • ${esc(d.tagline)}</span>
        <span>${ctx.isOnline() ? esc(d.online) : esc(d.offline)}</span>
      </div>
    </footer>
  </div>`;
}
