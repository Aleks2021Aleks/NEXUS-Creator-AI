from pathlib import Path
import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.responses import FileResponse
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from fastapi.staticfiles import StaticFiles

from backend.app.auth import router as auth_router
from backend.app.creator import router as creator_router
from backend.app.payments import router as payments_router, payment_monitor_loop
from backend.app.database import Base, engine
from backend.app import models  # noqa: F401 - registers ORM models
from backend.app.settings import settings

BASE_DIR = Path(__file__).resolve().parents[2]
FRONTEND_DIR = BASE_DIR / "frontend"

if settings.app_env == "production" and settings.secret_key == "development-only-change-me":
    raise RuntimeError("Set a strong SECRET_KEY in the production environment")


def migrate_user_columns(db_engine: Engine) -> None:
    """Small additive migration for existing installations; safe to run on each startup."""
    inspector = inspect(db_engine)
    if "users" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("users")}
    additions = {
        "email_verified": "BOOLEAN NOT NULL DEFAULT FALSE",
        "verification_token_hash": "VARCHAR(64)",
        "verification_expires_at": "TIMESTAMP",
        "subscription_plan": "VARCHAR(16)",
        "subscription_expires_at": "TIMESTAMP",
        "subscription_period_start": "TIMESTAMP",
        "display_name": "VARCHAR(80)",
        "preferred_language": "VARCHAR(16) NOT NULL DEFAULT 'English'",
        "timezone_name": "VARCHAR(64) NOT NULL DEFAULT 'Europe/Kyiv'",
    }
    with db_engine.begin() as connection:
        for name, definition in additions.items():
            if name not in existing:
                connection.execute(text(f"ALTER TABLE users ADD COLUMN {name} {definition}"))
        connection.execute(text(
            "UPDATE users SET subscription_period_start = CURRENT_TIMESTAMP "
            "WHERE subscription_status = 'active' "
            "AND subscription_expires_at > CURRENT_TIMESTAMP "
            "AND subscription_period_start IS NULL"
        ))


Base.metadata.create_all(bind=engine)
migrate_user_columns(engine)

@asynccontextmanager
async def lifespan(app: FastAPI):
    monitor = asyncio.create_task(payment_monitor_loop())
    try:
        yield
    finally:
        monitor.cancel()
        with suppress(asyncio.CancelledError):
            await monitor


app = FastAPI(
    title=settings.app_name,
    version="0.3.0",
    description="AI-assisted short-form video creation platform.",
    lifespan=lifespan,
)
app.include_router(auth_router)
app.include_router(payments_router)
app.include_router(creator_router)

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
        "weekly_price_usd": settings.weekly_price_usd,
        "monthly_price_usd": settings.monthly_price_usd,
        "pro_price_usd": settings.pro_price_usd,
        "studio_price_usd": settings.studio_price_usd,
        "currency": "USD",
        "contact_email": settings.contact_email,
        "crypto_payment": {
            "network": settings.ton_payment_network,
            "currency": "USDT",
            "wallet_address": settings.ton_receiver_address,
            "enabled": bool(settings.ton_receiver_address),
        },
    }
