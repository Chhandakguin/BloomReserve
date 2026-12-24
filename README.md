# BloomReserve

*Every flower deserves a buyer. Every farmer deserves a chance to earn.*

> **Problem Statement:** Small-scale flower farmers in India struggle with sudden buyer cancellations, language barriers, and perishable stock with no clear fallback plan, which costs them income when flowers lose value before reaching another buyer.

[Live Application](https://bloomreserve.onrender.com/) | [Demo Video](#demo-video) | [How It Works](#how-it-works) | [Local Installation](#local-installation)

![BloomReserve Welcome Page showing English language view, headline Every Flower Deserves a Buyer, and Start Free Demo button](docs/assets/hero_welcome.png)

*Live production release (`df025ba`) running on Render with Supabase PostgreSQL. No signup or OTP is required to explore an isolated demo workspace.*

---

## One Harvest, One Cancellation, One Clear Decision

*Note: Parvati, the buyer names, orders, and earnings below are illustrative synthetic demonstration records executed live against `https://bloomreserve.onrender.com/`. Confirmed platform orders reserve stock; payment happens outside the app upon delivery.*

### 1. The Harvest
Meet Parvati, a fictional marigold farmer in Jalpaiguri, West Bengal. After months of field work, she harvests **100 kg of marigold** at dawn and places the blooms in shaded baskets. She does not want a complicated English spreadsheet. She speaks Bengali and simply wants to record her stock, check whether the flowers are holding up, and protect her lowest acceptable price of **₹40/kg**.

### 2. The Crisis
In our synthetic demonstration workspace, two local standing buyers are active: **Ranaghat Flower Hub** (`45 kg` capacity) and **Howrah Morning Mart** (`60 kg` capacity). Ranaghat Flower Hub confirms a **45 kg order** (`₹48/kg`, reserving stock for `₹2,010.00` expected net). Then the buyer cancels. Suddenly all **100 kg** sit unallocated in shaded baskets while time works against the harvest.

### 3. The Intervention
Parvati already logged her harvest by speaking a real Bengali voice note (`farmer.wav`, 18.8 seconds). BloomReserve transcribed it via Gnani `prisma-v3.0`, extracted the flower, weight, storage condition, district, and minimum price into an editable draft, and waited for her confirmation before saving. Next, she uploaded a marigold photo (`01_healthy_marigold.jpg`). Groq Vision (`qwen/qwen3.8-27b`) confirmed a clear flower image showing visibly fresh blooms. Because live outdoor weather was unavailable at capture time, BloomReserve marked spoilage risk **Uncertain** instead of inventing temperatures or remaining shelf-life hours.

### 4. The Decision
The moment Ranaghat cancelled, BloomReserve recalculated backup options with exact `Decimal` arithmetic. It excluded the cancelling buyer, checked price floors, capacities, transport costs, and Parvati's **₹20/kg** backup price (**₹2,000.00** fallback baseline), and returned one profitable plan: sell **60 kg** to **Howrah Morning Mart** at **₹50/kg**. After **₹120.00** variable handling cost and **₹90.00** fixed trip cost, that offer projects **₹2,790.00 net** (an average of `₹46.50/kg`, clearing her `₹40/kg` floor). The remaining **40 kg** stays valued at the `₹20/kg` backup rate (**₹800.00**). Nothing moves until Parvati reviews the plain-language breakdown and taps **Approve Plan**.

### 5. The Outcome
Approval runs inside one database transaction. BloomReserve reserves **60 kg** for Howrah Morning Mart without double booking and updates Parvati's dashboard with exact, unpaid order totals and a spoken Bengali summary.

---

## Verified Before and After Comparison

Every number below comes directly from the live production API trace captured on `https://bloomreserve.onrender.com/` (synthetic demo workspace, frozen backend `b235ade`, frontend `df025ba`).

| Metric | Right After Cancellation | After Farmer Approves Plan |
| :--- | ---: | ---: |
| **Total harvest** | 100 kg | 100 kg |
| **Cancelled order quantity** | 45 kg (Ranaghat Flower Hub) | 45 kg (cancelled history preserved) |
| **Alternative reserved quantity** | 0 kg | **60 kg** (Howrah Morning Mart) |
| **Remaining unsold quantity** | 100 kg | **40 kg** |
| **Potential gross order value (unpaid)** | ₹0.00 | **₹3,000.00** (60 kg at ₹50.00/kg) |
| **Variable + fixed recovery costs** | ₹0.00 | ₹120.00 + ₹90.00 = **₹210.00** |
| **Confirmed platform net** | ₹0.00 | **₹2,790.00** |
| **Remaining stock at ₹20/kg backup** | ₹2,000.00 (100 kg) | **₹800.00** (40 kg) |
| **Total plan net** | ₹2,000.00 | **₹3,590.00** (+₹1,590.00 over backup baseline) |

*Confirmed orders reserve stock. They are not completed payments, and these illustrative figures do not represent audited real-world farm income studies.*

---

## Why BloomReserve Is Different

Most agriculture apps stop at listing crops or embedding a general chat window. BloomReserve combines Indian-language AI intake with strict financial and transactional engineering:

- **Multilingual voice-first intake:** Bengali, Hindi, English, and mixed-speech recordings become editable harvest drafts. Missing fields stay blank for confirmation instead of being guessed.
- **Two-gate flower inspection with honest uncertainty:** Rejects unrelated photos and blurry images before rating visible condition. Never invents freshness percentages or remaining shelf-life hours.
- **Weather-aware qualitative risk:** Pairs visual condition and reported storage with Open-Meteo outdoor district weather where available, degrading safely to `Uncertain` whenever weather cannot be confirmed.
- **Exact buyer-cancellation recovery:** Runs a `Decimal` subset optimizer with fixed trip costs, variable costs, buyer capacities, expiry windows, farmer price floors, and backup rates.
- **Farmer-controlled approval:** Recovery proposals remain unapproved (`₹0.00` confirmed) until the farmer explicitly clicks **Approve Plan**.
- **Transaction-safe stock reservation:** Uses `SELECT ... FOR UPDATE` on PostgreSQL and `BEGIN IMMEDIATE` on SQLite with optimistic versions, idempotent request UUIDs, and workspace-scoped foreign keys.
- **Plain-language explanations and spoken summaries:** Converts exact optimizer output into English, Bengali, and Hindi summaries, plus optional Bengali TTS audio and browser-native spoken dashboard summaries.
- **Offline draft support:** Saves unsent harvest drafts in IndexedDB and reconciles confirmed submissions cleanly on reconnect.

---

## Product Screenshots

Every image below is an unedited live screenshot captured at 1920x1080 from `https://bloomreserve.onrender.com/`.

| Voice-First Registration (Bengali) | Flower Inspection & Honest Risk |
| :---: | :---: |
| ![Bengali voice extraction showing transcript and filled marigold form](docs/assets/voice_registration_bn.png) | ![Flower inspection showing visibly fresh marigold and uncertain spoilage risk when weather is unavailable](docs/assets/flower_inspection_bn.png) |
| *Real Bengali recording (`farmer.wav`) transcribed live into an editable draft with 100 kg marigold, shaded storage, Jalpaiguri, and ₹40/kg minimum price.* | *Real marigold photo assessed as visibly fresh. When outdoor weather cannot be verified, spoilage risk honestly shows Uncertain.* |

| Buyer Portal (Two Standing Demands) | Auto-Hydrated Recovery Proposal |
| :---: | :---: |
| ![Buyer portal with Ranaghat Flower Hub and Howrah Morning Mart demands](docs/assets/buyer_portal_bn.png) | ![Auto-hydrated recovery plan proposing 60 kg to Howrah Morning Mart for ₹2,790 net](docs/assets/recovery_proposal_bn.png) |
| *Buyers stay isolated from private farmer reserve prices, backup prices, local contacts, and inspection thumbnails.* | *After cancellation, the backup plan loads automatically with projected net, backup value, and explicit farmer approval buttons.* |

| Approved Outcome (Bengali Summary) | Farmer Dashboard (English) |
| :---: | :---: |
| ![Approved dashboard in Bengali showing 60 kg reserved, 40 kg unsold, ₹3,000 gross order value, and Bengali summary](docs/assets/final_summary_bn.png) | ![Approved dashboard in English showing 60 kg reserved, 40 kg unsold, ₹3,000 gross order value, and unpaid notice](docs/assets/farmer_dashboard_en.png) |
| *Final Bengali dashboard with natural-language summary, speaker button, real lot thumbnail, and unpaid stock-reservation note.* | *Full English parity with identical exact numbers, single recovery action, and zero payment exaggeration.* |

---

## Demo Video

A narrated **under-2-minute** demonstration (`BloomReserve_Final_Demo.mp4`, 1920x1080 H.264, 30 FPS, synchronized English subtitles, Sarvam AI female Indian English narration, real Bengali voice clip, and Bengali selling summary playback) is exported locally in the gitignored `submission_artifacts/` folder alongside `BloomReserve_Subtitles.srt`, `BloomReserve_Narration.md`, and `DEMO_VERIFICATION.md`.

*(Public video link: upload `submission_artifacts/BloomReserve_Final_Demo.mp4` to YouTube or Google Drive and add the URL here before final portal submission.)*

---

## How It Works

```mermaid
flowchart LR
    U["Farmer / Buyer Phone<br/>(HTML5, Tailwind, Vanilla JS ES Modules)"]
    SW["IndexedDB Offline Drafts<br/>& Session Thumbnails (<=64 KB)"]
    API["FastAPI Single-Origin Server<br/>(HMAC-SHA256 Demo Sessions)"]
    VAI["Voice Intake<br/>Gnani Prisma v3.0<br/>Sarvam saaras:v4 fallback<br/>Groq gpt-oss-20b extraction"]
    IMG["Photo & Risk Guard<br/>Groq qwen3.8-27b<br/>Open-Meteo weather<br/>Deterministic risk rules"]
    OPT["Exact Recovery Optimizer<br/>Pure Python Decimal solver<br/>(no LLM math)"]
    TX["Atomic Transactions<br/>SELECT FOR UPDATE / BEGIN IMMEDIATE<br/>Optimistic versions + idempotency"]
    DB[("Supabase PostgreSQL 17.12<br/>(or local SQLite)")]
    TTS["Spoken Explanations<br/>Gnani Timbre v3.0 (BN)<br/>Browser SpeechSynthesis fallback"]

    U --> SW
    U <-->|HTTPS JSON / Multipart| API
    API --> VAI
    API --> IMG
    API --> OPT
    API --> TX
    TX <--> DB
    API --> TTS
```

### Where AI Is Essential vs Where Engineering Stays Deterministic
- **AI handles messy real-world input:** transcribing Bengali/Hindi/English farmer speech (Gnani primary, Sarvam fallback), extracting structured draft fields (Groq `openai/gpt-oss-20b`), and inspecting flower photos (Groq `qwen/qwen3.8-27b`).
- **Deterministic code handles money, risk, and safety:** every Rupee total, transport deduction, floor check, subset search, stock conservation check, row lock, and authorization guard runs in tested Python and PostgreSQL. If an external AI or weather provider fails, returns malformed data, or hits a rate limit, transactions still work safely and the UI reports uncertainty honestly.

---

## Verified Engineering Evidence

Numbers below come directly from recorded validation runs in this project (automated tests, live integration checks, and synthetic benchmarks are labeled distinctly).

| Area | Verification Type | Recorded Result |
| :--- | :--- | :--- |
| **Backend unit & regression suite** | Automated (local SQLite, commit `8f9b424`, Python 3.14.3) | `281 passed, 0 failed` in `30.64s` (includes `1,200+` Hypothesis weather-parser property cases) |
| **Database concurrency & RLS suite** | Live Supabase PostgreSQL 17.12 (`ap-southeast-2`, isolated schema, cleaned up) | `7 passed, 0 failed` in `199.32s` (locks, stale proposals, rollbacks, idempotency) |
| **Frontend regression suite** | Automated (`node --test ./tests/*.test.mjs`, commit `df025ba`) | `80 passed, 0 failed` in `1.91s` (recovery FSM, privacy, forms, EN/BN/HI localization, selling summary) |
| **Exact optimizer benchmarks** | Synthetic local benchmark (Python `Decimal`, exact global optimality vs brute-force oracle) | Median `0.350 ms` (`n=5`), `1.838 ms` (`n=10`), `1.668 ms` (`n=15`); worst-case adversarial `Adv6` `20.806 ms` median (`25.262 ms` max) |
| **Vision 2-gate benchmark** | Live Groq `qwen/qwen3.8-27b` on 20 unseen images | `0` unrelated accepted (`4/4` rejected), `100%` Gate 2 clarity (`16/16`), `70%` Gate 1 (`14/20`), `60%` exact / `65%` acceptable condition, median `989.02 ms` |
| **Voice intake evaluation** | Live Gnani `prisma-v3.0`, Sarvam `saaras:v4`, Groq `openai/gpt-oss-20b` | `100%` critical-field accuracy across tested clean, noisy (8 dB), Hindi, English, mixed, and fallback clips; `2/2` ambiguity traps abstained |
| **Frontend bundle size** | Local production build (`frontend/dist/`) | `563.1 KB` raw / **`158.6 KB` gzip** (budget: `300 KB`) |
| **Live production deployment** | Public HTTPS (`https://bloomreserve.onrender.com/`) | `/health` returns `200` (`dialect: postgresql`); end-to-end voice, photo, demand, order, cancel, recovery, and approval verified live |

*Software tests and synthetic demos verify code behavior under tested conditions. They do not establish real-world farm adoption or guaranteed financial outcomes.*

---

## Hackathon Requirement Coverage

Mapped directly against the official Code Clash 2026 Round 2 problem statement (`AI for Bharat`):

| Requirement | BloomReserve Implementation |
| :--- | :--- |
| **Clear user and problem at top of README** | One-sentence farmer problem statement placed directly below the title and tagline. |
| **Working live demo link** | Deployed at `https://bloomreserve.onrender.com/` with instant isolated demo workspaces (no OTP/Aadhaar/bank details). |
| **AI at the core** | Live Bengali/Hindi/English speech-to-draft extraction, two-gate flower vision inspection, and Bengali spoken explanations. |
| **Built for Bharat** | Full English, Bengali, and Hindi UI (plus experimental Santali heading preview), voice input/output, `158.6 KB` gzip bundle, IndexedDB offline drafts, and WhatsApp offer links. |
| **Honest AI** | Abstains cleanly on blurry/unrelated images and unavailable weather; distinguishes confirmed stock reservations, projected plans, and unconfirmed external offers. |
| **Synthetic data disclosure** | Every demo persona, buyer demand, order, and financial figure is clearly labelled illustrative/synthetic. |

---

## Technical Documentation

### Tech Stack & Prerequisites
- **Backend:** Python `3.12+` (tested on `3.14.3`), FastAPI, SQLAlchemy 2.0, Pydantic v2, psycopg 3, `httpx`, `groq`, `sarvamai`, Pillow, uvicorn.
- **Frontend:** HTML5, Tailwind CSS (compiled locally), modular Vanilla JavaScript (ES modules), IndexedDB, MediaRecorder, Canvas compression, `window.speechSynthesis`. No React/Vue/Next.js runtime overhead.
- **Database:** Supabase PostgreSQL 17.12 in production; SQLite (WAL for concurrent tests, `QueuePool` for sequential tests) locally.
- **External APIs:** Groq (`qwen/qwen3.8-27b`, `openai/gpt-oss-20b`), Gnani (`prisma-v3.0`, `timbre-v3.0`), Sarvam AI (`saaras:v4`), Open-Meteo (free outdoor weather).
- **Runtime prerequisites:** Python `3.12+` and Node.js `20+`.

### Local Installation

```bash
git clone https://github.com/Chhandakguin/BloomReserve.git
cd BloomReserve

# 1. Python environment
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt

# 2. Environment configuration
cp .env.example .env
# Edit .env locally with your own keys (never commit .env)

# 3. Frontend dependencies and build
cd frontend
npm ci
npm run build
cd ..
```

### Environment Variables

All variable names match `.env.example`:

| Variable | Purpose | Required For |
| :--- | :--- | :--- |
| `APP_NAME`, `APP_VERSION`, `APP_ENV`, `DEBUG` | Runtime metadata (`production` enforces strict secret & `Secure` cookie checks) | All environments |
| `DATABASE_URL` | `sqlite:///./bloomreserve.db` locally or `postgresql+psycopg://...` in production | Database |
| `DB_ECHO` | SQLAlchemy query logging (`false` by default) | Debugging |
| `SESSION_SECRET_KEY` | HMAC-SHA256 signing key (must be >= 32 random chars in production) | Auth sessions |
| `SESSION_TTL_SECONDS`, `SESSION_COOKIE_NAME` | Session duration and cookie name | Auth sessions |
| `RECOVERY_PROPOSAL_TTL_SECONDS` | Expiration window for generated recovery proposals | Optimizer |
| `GROQ_API_KEY` | Vision inspection (`qwen/qwen3.8-27b`) and draft extraction (`openai/gpt-oss-20b`) | AI intake & inspection |
| `SARVAM_API_KEY` | Optional STT fallback (`saaras:v4`) | Voice fallback |
| `GNANI_API_KEY`, `GNANI_API_URL` | Primary STT (`prisma-v3.0`) and Bengali TTS (`timbre-v3.0`) | Voice & TTS |
| `OPEN_METEO_BASE_URL` | Outdoor district macro-weather (`https://api.open-meteo.com/v1/forecast`) | Freshness risk |

### Database Initialization & Local Development

Tables initialize automatically on FastAPI startup (`init_db()`). For local development with the single-origin server (frontend + API):

```bash
# Option A: Production-equivalent single-origin server (serves frontend/dist/ + /api)
python -m uvicorn scripts.serve_production:app --host 127.0.0.1 --port 8000

# Option B: Local helper script
python scripts/serve_local.py
```

Open `http://127.0.0.1:8000`. Interactive OpenAPI docs are available locally at `http://127.0.0.1:8000/docs` (and `https://bloomreserve.onrender.com/docs` when enabled).

### Build & Test Commands

```bash
# Backend regression suite (SQLite)
pytest -q --ignore=tests/test_postgres_integration.py

# Frontend regression suite (80 tests)
npm --prefix frontend test

# Frontend production build + gzip transfer-size check (< 300 KB budget)
npm --prefix frontend run build
npm --prefix frontend run check:size
```

### Usage Example: Demo Workspace Session

```bash
# 1. Check health
curl https://bloomreserve.onrender.com/health

# 2. Mint an isolated demo farmer session (saves HttpOnly cookie)
curl -c cookies.txt -X POST https://bloomreserve.onrender.com/api/sessions/demo \
  -H "Content-Type: application/json" \
  -d '{"role":"farmer"}'

# 3. Inspect current authenticated session
curl -b cookies.txt https://bloomreserve.onrender.com/api/sessions/me
```

### Directory Structure

```text
BloomReserve/
├── app/
│   ├── api/            # FastAPI routers (sessions, voice, harvests, buyers, orders, recovery, upload_guard)
│   ├── auth/           # HMAC-SHA256 signed expiring cookies & dependencies
│   ├── db/             # SQLAlchemy models, strict URL validation, dialect locks, RLS
│   ├── optimizer/      # Exact Decimal split-lot solver & deterministic explanations
│   ├── risk/           # Open-Meteo validation & qualitative ICAR-grounded risk rules
│   ├── services/       # Atomic order, cancel, proposal, and approval transactions
│   ├── vision/         # Image checks, two-gate Groq guard, Bengali labels, rate limits
│   └── voice/          # Audio validation, Gnani/Sarvam STT, Groq structured extraction
├── frontend/
│   ├── src/js/         # Modular vanilla ES modules (api, app, format, i18n, media, recovery FSM, store)
│   ├── src/js/views/   # Welcome, Onboarding, Home, Voice, Inspection, Harvests, Buyer, Explainability, Settings
│   ├── scripts/        # Local Tailwind build & gzip transfer-size check
│   └── tests/          # 80 Node.js regression tests
├── docs/assets/        # Live 1920x1080 production screenshots for README
├── scripts/            # Local/production ASGI wrappers & vision benchmark runner
├── tests/              # Pytest backend, optimizer, concurrency, weather property, and PostgreSQL tests
├── Dockerfile          # Multi-stage Node 20 + Python 3.12 non-root image
├── render.yaml         # Render Blueprint configuration
├── requirements.txt
└── .env.example
```

---

## Security & Privacy Considerations

- **No personal identity collection:** Demo workspaces collect no Aadhaar numbers, bank accounts, passwords, or OTPs.
- **Role & workspace isolation:** HMAC-SHA256 signed `HttpOnly` cookies (`Secure; SameSite=Lax` in production) scope every query to one workspace. Composite foreign keys block cross-workspace links. Buyer views never receive farmer minimum prices, backup prices, local contacts, or inspection thumbnails.
- **Bounded uploads before parsing:** Custom ASGI middleware authenticates requests and enforces cumulative byte limits before multipart parsing.
- **Image retention:** Inspection photos are processed in memory and not stored on the backend. Optional farmer thumbnails stay inside `sessionStorage` (`<= 64 KB` JPEG, max 20 per workspace) and clear on role/workspace changes.
- **Secrets protection:** `.env` files, private docs, and raw recordings are gitignored. Never commit credentials.

## Known Limitations

- **Open-Meteo HTTP 429 on Render:** Render's shared Singapore egress IP currently receives `HTTP 429` rate limits from Open-Meteo. BloomReserve handles this honestly by showing `Uncertain` spoilage risk and hiding raw HTTP errors inside expandable technical details (server-side caching or a keyed weather provider is a planned post-freeze improvement).
- **No persistent server image storage:** Farmer lot thumbnails are kept only in the current browser session.
- **Spoken selling summary voices:** Dashboard summaries use client-side `window.speechSynthesis`, so available voices depend on the visitor's OS/browser. When unavailable, a localized text notice appears.
- **Backend explanation text:** Detailed raw backend recovery explanations (`explanation_en` / `explanation_bn` / `explanation_hi`) come from the frozen `b235ade` backend and retain minor legacy phrasing (`Rs` / `fallback baseline`) inside detailed proposal cards and `View Details & Math`.
- **Santali preview:** Ol Chiki support is limited to verified headings (text preview only, no Santali speech input).
- **Single-worker rate limiting:** Shared provider rate limiters live in process memory (`single-worker` deployment).

## Future Roadmap

- Short-TTL coordinate weather caching with backoff or a keyed weather provider.
- Object storage for encrypted, farmer-owned lot thumbnails across devices.
- Expanded Indian language speech support beyond Bengali, Hindi, and English.
- Real cooperative onboarding and payment status tracking once pilots begin.

## License

No open-source license has been selected yet. All rights remain reserved until the repository owner explicitly adds a license file.

## Credits & Acknowledgements

- Built for **Code Clash 2026, Round 2 (AI for Bharat)** hosted by Hack4Hack.
- Speech, vision, and weather infrastructure: **Gnani.ai** (`prisma-v3.0`, `timbre-v3.0`), **Sarvam AI** (`saaras:v4`, `bulbul:v3` for demo video narration), **Groq** (`qwen/qwen3.8-27b`, `openai/gpt-oss-20b`), **Open-Meteo**, and **Supabase PostgreSQL**.
- Qualitative marigold post-harvest storage context informed by published Indian agricultural research (*Indian Journal of Agricultural Sciences*, `doi:10.56093/ijas.v94i2.142634`), without extrapolating controlled lab temperatures into universal spoilage thresholds.

---

A cancelled order should not decide the fate of an entire harvest.

BloomReserve gives farmers another chance to sell, another option to earn, and the information to make their own decisions.
