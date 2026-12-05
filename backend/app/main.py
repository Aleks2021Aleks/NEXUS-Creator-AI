from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.app.settings import settings

BASE_DIR = Path(__file__).resolve().parents[2]
FRONTEND_DIR = BASE_DIR / "frontend"

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="AI-assisted short-form video creation platform.",
)

if FRONTEND_DIR.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIR), name="assets")


@app.get("/health", tags=["system"])
def health_check():
    return {"status": "ok", "app": settings.app_name, "environment": settings.app_env}


@app.get("/", include_in_schema=False)
def home():
    index_file = FRONTEND_DIR / "index.html"
    return FileResponse(index_file)


@app.get("/api/v1/config", tags=["system"])
def public_config():
    return {
        "trial_days": settings.trial_days,
        "monthly_price_usd": settings.monthly_price_usd,
        "yearly_price_usd": settings.yearly_price_usd,
        "currency": "USD",
    }
