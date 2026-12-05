from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.app.auth import router as auth_router
from backend.app.database import Base, engine
from backend.app import models  # noqa: F401 - registers ORM models
from backend.app.settings import settings

BASE_DIR = Path(__file__).resolve().parents[2]
FRONTEND_DIR = BASE_DIR / "frontend"

if settings.app_env == "production" and settings.secret_key == "development-only-change-me":
    raise RuntimeError("Set a strong SECRET_KEY in the production environment")

Base.metadata.create_all(bind=engine)

app = FastAPI(
    title=settings.app_name,
    version="0.2.0",
    description="AI-assisted short-form video creation platform.",
)
app.include_router(auth_router)

if FRONTEND_DIR.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIR), name="assets")


@app.get("/health", tags=["system"])
def health_check():
    return {"status": "ok", "app": settings.app_name, "environment": settings.app_env}


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/api/v1/config", tags=["system"])
def public_config():
    return {
        "trial_days": settings.trial_days,
        "monthly_price_usd": settings.monthly_price_usd,
        "yearly_price_usd": settings.yearly_price_usd,
        "currency": "USD",
        "crypto_payment": {
            "network": settings.ton_payment_network,
            "currency": "USDT",
            "wallet_address": settings.ton_receiver_address,
            "enabled": bool(settings.ton_receiver_address),
        },
    }
