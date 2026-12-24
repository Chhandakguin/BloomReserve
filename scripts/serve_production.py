"""Production single-origin ASGI entrypoint for Render deployment.

Mounts built `frontend/dist/` at `/` behind the frozen FastAPI backend (`app.main:app`)
so `/api/*` and `/health` routes retain precedence and `HttpOnly; Secure; SameSite=Lax`
cookies work on a single origin without modifying frozen backend code under `app/`.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.staticfiles import StaticFiles
import uvicorn

from app.main import app as api_app

ROOT_DIR = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT_DIR / "frontend" / "dist"

if not (DIST_DIR / "index.html").is_file():
    raise RuntimeError(
        f"Built frontend not found at {DIST_DIR / 'index.html'}. "
        "Run `npm --prefix frontend ci && npm --prefix frontend run build` before starting."
    )

api_app.mount("/", StaticFiles(directory=str(DIST_DIR), html=True), name="frontend")
app = api_app


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=port,
        workers=1,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )
