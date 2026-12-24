# BloomReserve Technical Documentation

This document holds detailed architecture, API, environment, benchmark, security, and competition requirement references moved out of the main [README.md](../README.md).

---

## 1. System Architecture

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

### AI vs Deterministic Engineering
- **AI handles messy input:** Bengali/Hindi/English speech transcription (Gnani primary, Sarvam fallback), structured harvest draft extraction (`openai/gpt-oss-20b`), and two-gate flower image screening (`qwen/qwen3.8-27b`).
- **Deterministic code handles money and safety:** Exact `Decimal` optimization, transport cost deductions, farmer price floor enforcement, stock conservation checks, row-level locking, authorization, and state reconciliation run in tested Python and PostgreSQL. Provider failures degrade safely without blocking core transactions.

---

## 2. Technology Stack & Prerequisites

- **Backend:** Python `3.12+` (tested on `3.14.3`), FastAPI, SQLAlchemy 2.0, Pydantic v2, psycopg 3, `httpx`, `groq`, `sarvamai`, Pillow, uvicorn.
- **Frontend:** HTML5, Tailwind CSS (compiled locally), modular Vanilla JavaScript (ES modules), IndexedDB, MediaRecorder, Canvas compression, `window.speechSynthesis`.
- **Database:** Supabase PostgreSQL 17.12 (production); SQLite with WAL (concurrent local tests) and `QueuePool` (sequential tests).
- **External Services:** Groq, Gnani.ai, Sarvam AI, Open-Meteo.
- **Prerequisites:** Python `3.12+` and Node.js `20+`.

---

## 3. Environment Variables

All names match `.env.example`:

| Variable | Purpose | Required For |
| :--- | :--- | :--- |
| `APP_NAME`, `APP_VERSION`, `APP_ENV`, `DEBUG` | Runtime metadata (`production` enforces strong secret and `Secure` cookie checks) | All environments |
| `DATABASE_URL` | `sqlite:///./bloomreserve.db` locally or `postgresql+psycopg://...` in production | Database |
| `DB_ECHO` | SQLAlchemy query logging (`false` by default) | Debugging |
| `SESSION_SECRET_KEY` | HMAC-SHA256 signing key (at least 32 random chars in production) | Auth sessions |
| `SESSION_TTL_SECONDS`, `SESSION_COOKIE_NAME` | Session duration and cookie name | Auth sessions |
| `RECOVERY_PROPOSAL_TTL_SECONDS` | Expiration window for recovery proposals | Optimizer |
| `GROQ_API_KEY` | Vision inspection (`qwen/qwen3.8-27b`) and draft extraction (`openai/gpt-oss-20b`) | AI intake & inspection |
| `SARVAM_API_KEY` | Optional STT fallback (`saaras:v4`) | Voice fallback |
| `GNANI_API_KEY`, `GNANI_API_URL` | Primary STT (`prisma-v3.0`) and Bengali TTS (`timbre-v3.0`) | Voice & TTS |
| `OPEN_METEO_BASE_URL` | Outdoor district macro-weather (`https://api.open-meteo.com/v1/forecast`) | Freshness risk |

Tables initialize automatically on FastAPI startup (`init_db()`).

---

## 4. Local Commands & API Examples

### Servers & Tests

```bash
# Single-origin production-equivalent server (serves frontend/dist/ + /api)
python -m uvicorn scripts.serve_production:app --host 127.0.0.1 --port 8000

# Local dev helper
python scripts/serve_local.py

# Backend tests (SQLite)
pytest -q --ignore=tests/test_postgres_integration.py

# Frontend tests, build, and bundle-size check (< 300 KB gzip budget)
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run check:size
```

Open `http://127.0.0.1:8000` for the app and `http://127.0.0.1:8000/docs` for interactive OpenAPI documentation.

### Example Demo Session API Calls

```bash
# 1. Health check
curl https://bloomreserve.onrender.com/health

# 2. Create isolated demo farmer workspace (stores HttpOnly cookie)
curl -c cookies.txt -X POST https://bloomreserve.onrender.com/api/sessions/demo \
  -H "Content-Type: application/json" \
  -d '{"role":"farmer"}'

# 3. Verify active session
curl -b cookies.txt https://bloomreserve.onrender.com/api/sessions/me
```

---

## 5. Complete Verified Engineering Evidence

| Area | Verification Type | Recorded Result |
| :--- | :--- | :--- |
| **Backend unit & regression suite** | Automated (local SQLite, Python 3.14.3) | `281 passed, 0 failed` in `30.64s` (includes `1,200+` Hypothesis weather-parser cases) |
| **Database concurrency & RLS** | Live Supabase PostgreSQL 17.12 (`ap-southeast-2`, isolated schema, cleaned up) | `7 passed, 0 failed` in `199.32s` (row locks, stale proposals, rollbacks, idempotency) |
| **Frontend regression suite** | Automated (`node --test ./tests/*.test.mjs`) | `80 passed, 0 failed` in `1.99s` (recovery FSM, privacy, forms, EN/BN/HI, selling summary) |
| **Exact optimizer benchmarks** | Synthetic local benchmark (Python `Decimal`, verified against brute-force oracle) | Median `0.350 ms` (`n=5`), `1.838 ms` (`n=10`), `1.668 ms` (`n=15`); worst-case `Adv6` `20.806 ms` median (`25.262 ms` max) |
| **Vision 2-gate benchmark** | Live Groq `qwen/qwen3.8-27b` on 20 unseen images | `0` unrelated accepted (`4/4` rejected), `100%` Gate 2 clarity (`16/16`), `70%` Gate 1 (`14/20`), `60%` exact / `65%` acceptable condition, median `989.02 ms` |
| **Voice intake evaluation** | Live Gnani `prisma-v3.0`, Sarvam `saaras:v4`, Groq `openai/gpt-oss-20b` | `100%` critical-field accuracy across tested clean, noisy (8 dB), Hindi, English, mixed, and fallback clips; `2/2` ambiguity traps abstained |
| **Frontend bundle size** | Local production build (`frontend/dist/`) | `563.1 KB` raw / `158.6 KB` gzip (budget: `300 KB`) |
| **Live production deployment** | Public HTTPS (`https://bloomreserve.onrender.com/`) | `/health` returns `200` (`dialect: postgresql`); end-to-end demo verified live |

*Software tests and synthetic demos verify code behavior under tested conditions. They do not establish real-world adoption or guaranteed income improvements.*

---

## 6. Project Directory Structure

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
├── docs/
│   ├── TECHNICAL.md    # This document
│   └── assets/         # Live 1920x1080 production screenshots
├── scripts/            # Local/production ASGI wrappers & vision benchmark runner
├── tests/              # Pytest backend, optimizer, concurrency, weather property, and PostgreSQL tests
├── Dockerfile          # Multi-stage Node 20 + Python 3.12 non-root image
├── render.yaml         # Render Blueprint configuration
├── requirements.txt
└── .env.example
```

---

## 7. Security & Privacy

- **Zero identity collection:** Demo workspaces collect no Aadhaar numbers, bank details, passwords, or OTPs.
- **Workspace & role isolation:** HMAC-SHA256 signed `HttpOnly` cookies (`Secure; SameSite=Lax` in production) scope every query to one workspace. Composite foreign keys block cross-workspace links. Buyer views never receive private farmer reserve/backup prices, external contacts, or inspection thumbnails.
- **Upload protection:** Custom ASGI middleware authenticates requests and enforces cumulative byte limits before multipart parsing.
- **Image retention:** Inspection photos are processed in memory and not stored on the backend. Optional farmer thumbnails stay inside `sessionStorage` (`<= 64 KB` JPEG, max 20 per workspace) and clear on role or workspace switch.
- **Secrets:** `.env` files, private docs, and raw recordings are gitignored.

---

## 8. Known Limitations & Future Roadmap

### Limitations
- **Open-Meteo HTTP 429 on Render:** Render's shared Singapore egress IP currently receives `HTTP 429` rate limits from Open-Meteo. BloomReserve degrades honestly to `Uncertain` spoilage risk and moves raw error details inside expandable technical sections.
- **No persistent server image storage:** Farmer lot thumbnails remain in the current browser session only.
- **Spoken selling summary voices:** Client-side `window.speechSynthesis` availability varies by browser/OS; a fallback notice appears when unavailable.
- **Santali preview:** Ol Chiki support covers verified headings only (no Santali speech input).
- **Single-worker rate limiting:** Shared provider rate limiters live in process memory.

### Roadmap
- Short-TTL coordinate weather caching with backoff or a keyed weather provider.
- Encrypted object storage for cross-device farmer lot thumbnails.
- Expanded Indian language speech support.
- Cooperative onboarding and delivery/payment confirmation workflows for real pilots.

---

## 9. Hackathon Requirement Coverage (Code Clash 2026, Round 2)

| Requirement | Implementation |
| :--- | :--- |
| Clear user and problem at top of README | One-sentence farmer problem statement placed directly below the title. |
| Working live demo link | `https://bloomreserve.onrender.com/` with instant isolated demo workspaces. |
| AI at the core | Bengali/Hindi/English speech-to-draft extraction, two-gate flower vision inspection, and Bengali spoken explanations. |
| Built for Bharat | English, Bengali, and Hindi UI (plus Santali heading preview), voice I/O, `158.6 KB` gzip bundle, IndexedDB offline drafts, and WhatsApp offer links. |
| Honest AI | Abstains cleanly on blurry/unrelated photos and unavailable weather; separates stock reservations from payments and external offers. |
| Synthetic data disclosure | All demo personas, buyers, orders, and earnings are explicitly labelled synthetic. |
