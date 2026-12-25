# BloomReserve

*Every flower deserves a buyer. Every farmer deserves a chance to earn.*

> **Problem Statement:** Small-scale flower farmers in India struggle with sudden buyer cancellations, language barriers, and perishable stock with no clear fallback plan, which costs them income when flowers lose value before reaching another buyer.

[Live Application](https://bloomreserve.onrender.com/) | [Demo Video](https://drive.google.com/file/d/1ztaWx5CVzztfvqRKZqwfTovsvE-8iui3/view?usp=sharing) | [Technical Docs](docs/TECHNICAL.md)

![BloomReserve Welcome Page showing English language view, headline Every Flower Deserves a Buyer, and Start Free Demo button](docs/assets/hero_welcome.png)

## Months to Grow. Seconds to Cancel.

Parvati is a fictional marigold farmer in Jalpaiguri, West Bengal. After months of field work, she harvests 100 kg of marigold at dawn, puts the blooms in shaded baskets, and records her lowest acceptable price of ₹40/kg in Bengali.

Then a buyer cancels. In our synthetic demo workspace, Ranaghat Flower Hub confirms a 45 kg order and suddenly backs out, leaving the entire 100 kg harvest exposed while freshness fades.

BloomReserve turns that crisis into a clear choice. It checks eligible backup buyers with exact Decimal math, accounts for transport costs and Parvati's ₹20/kg backup rate, and lets her approve or reject the best alternative before any stock is reserved.

## The Difference BloomReserve Makes

| Metric | Result |
|---|---:|
| Fallback value | ₹2,000 |
| Projected total net value | ₹3,590 |
| Additional projected value | ₹1,590 |
| Projected improvement | 79.5% |
| Stock reserved | 60 kg |
| Remaining unsold | 40 kg |

*Synthetic demonstration figures from a live run against `https://bloomreserve.onrender.com/`. They include ₹800 of assumed backup value for the remaining 40 kg and ₹210 of transport costs on the 60 kg Howrah Morning Mart order (₹3,000 gross, ₹2,790 net). Confirmed orders reserve stock; they do not represent received payments or audited real-world farm outcomes.*

## How It Works

1. **Speak in your own language.** Record or upload Bengali, Hindi, or English speech to create an editable draft without filling complex forms.
2. **Inspect flower condition.** Upload a photo for two-gate visual screening and qualitative spoilage risk that marks uncertainty honestly when weather is unavailable.
3. **Find alternative buyers after cancellation.** Exclude the cancelling buyer and evaluate remaining standing demands under exact capacities, deadlines, and price floors.
4. **Understand the financial recovery plan.** Read plain-language EN, BN, or HI explanations with confirmed, projected, and backup values separated clearly.
5. **Approve and reserve stock.** Nothing executes silently. One atomic transaction reserves stock only after the farmer taps Approve Plan.

## See BloomReserve in Action

| Bengali Voice Intake | Flower Inspection & Honest Risk |
| :---: | :---: |
| ![Bengali voice recording transcribed into a 100 kg marigold draft](docs/assets/voice_registration_bn.png) | ![Marigold photo showing visibly fresh condition and uncertain spoilage risk](docs/assets/flower_inspection_bn.png) |
| *Real Bengali recording extracted into an editable draft.* | *Visibly fresh blooms; spoilage risk marked Uncertain without live weather.* |

| Auto-Hydrated Recovery Proposal | Final Approved Dashboard |
| :---: | :---: |
| ![Recovery proposal offering 60 kg to Howrah Morning Mart for ₹2,790 net](docs/assets/recovery_proposal_bn.png) | ![Final Bengali dashboard showing 60 kg reserved, 40 kg unsold, and ₹3,000 gross unpaid](docs/assets/final_summary_bn.png) |
| *60 kg @ ₹50/kg, ₹2,790 net after costs, waiting for approval.* | *60 kg reserved, 40 kg unsold, ₹3,000 gross (unpaid), Bengali summary.* |

### Demo Video

Watch the narrated under-2-minute demonstration (`119s`, 1080p, synchronized English subtitles, Indian English narration, real Bengali voice clip, and Bengali summary audio): **[Watch BloomReserve Demo Video](https://drive.google.com/file/d/1ztaWx5CVzztfvqRKZqwfTovsvE-8iui3/view?usp=sharing)**.

## Built for Bharat

- **Three full languages:** Bengali, Hindi, and English across UI, explanations, and spoken summaries, plus an experimental Santali Ol Chiki heading preview.
- **Voice-first and offline-friendly:** Speech input for harvest drafts, spoken dashboard summaries, and IndexedDB offline drafts for patchy connections.
- **Lightweight frontend:** Vanilla ES modules and local Tailwind CSS build to **158.6 KB gzip** (under the 300 KB budget) with no heavy SPA runtime.
- **Honest uncertainty:** Rejects unrelated or blurry photos and never invents temperatures, shelf-life hours, or confirmed revenue.

## Engineering That Earns Trust

AI interprets messy speech and flower photos. Deterministic Python and PostgreSQL handle every Rupee calculation, optimization step, authorization guard, and stock reservation lock.

```mermaid
flowchart LR
    U["Farmer / Buyer Phone<br/>(HTML5, Tailwind, Vanilla JS)"] <-->|HTTPS| API["FastAPI Single-Origin Server"]
    API --> AI["Speech & Vision AI<br/>(Gnani, Sarvam, Groq)"]
    API --> OPT["Exact Decimal Optimizer<br/>(No LLM Math)"]
    OPT --> DB[("Supabase PostgreSQL 17.12<br/>Atomic Locks & RLS")]
```

| Verification Check | Result |
| :--- | :--- |
| Backend SQLite regression suite | `281 passed, 0 failed` (`1,200+` Hypothesis weather cases) |
| Live Supabase PostgreSQL 17.12 suite | `7 passed, 0 failed` (locks, rollbacks, idempotency) |
| Frontend test suite | `80 passed, 0 failed` (`node --test`) |
| Exact optimizer latency (`n = 5 / 10 / 15`) | `0.35 / 1.84 / 1.67 ms` median (`20.81 ms` worst-case) |
| Production bundle size | `158.6 KB` gzip (`563.1 KB` raw) |

## Quick Start

Requires Python 3.12+ and Node.js 20+.

```bash
git clone https://github.com/Chhandakguin/BloomReserve.git
cd BloomReserve
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env           # Add your local keys; never commit .env
npm --prefix frontend ci && npm --prefix frontend run build
python -m uvicorn scripts.serve_production:app --host 127.0.0.1 --port 8000
```

Run tests:

```bash
pytest -q --ignore=tests/test_postgres_integration.py
npm --prefix frontend test
npm --prefix frontend run check:size
```

For full architecture, API examples, environment variable details, benchmarks, security notes, directory structure, and hackathon requirement coverage, see [docs/TECHNICAL.md](docs/TECHNICAL.md).

## Known Limitations

- **Live weather rate limits:** Open-Meteo currently returns `HTTP 429` to Render's shared egress IP; BloomReserve safely shows `Uncertain` spoilage risk rather than fabricating weather.
- **Synthetic demo data:** All sample farmers, buyers, orders, and monetary figures are illustrative demonstration records.
- **Browser-dependent spoken summaries:** Dashboard summary playback uses client-side `window.speechSynthesis`, which depends on device voices; a localized fallback notice appears if unavailable.

## License and Credits

No open-source license has been selected yet; all rights remain reserved until the repository owner adds a license file.

Built for **Code Clash 2026, Round 2 (AI for Bharat)** hosted by Hack4Hack. Uses Gnani.ai, Sarvam AI, Groq, Open-Meteo, and Supabase PostgreSQL. Qualitative marigold storage context is informed by the *Indian Journal of Agricultural Sciences* (`doi:10.56093/ijas.v94i2.142634`).

## Closing

A cancelled order should not decide the fate of an entire harvest.

BloomReserve gives farmers another chance to sell.
