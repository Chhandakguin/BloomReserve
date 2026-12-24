"""Same-origin server mounting frozen FastAPI `app.main:app` + built `frontend/dist/`.

Keeps `app/` completely untouched (frozen Phase 1+2 backend) while enabling
single-origin `HttpOnly; SameSite=Lax` cookie auth for local demos and deployment.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.staticfiles import StaticFiles
import uvicorn

from app.main import app as api_app

ROOT_DIR = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT_DIR / "frontend" / "dist"

if DIST_DIR.is_dir():
    api_app.mount("/", StaticFiles(directory=str(DIST_DIR), html=True), name="frontend")


if __name__ == "__main__":
    uvicorn.run(api_app, host="127.0.0.1", port=8000, workers=1)
