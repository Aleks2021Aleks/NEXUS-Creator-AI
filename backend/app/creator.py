from datetime import datetime, time, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth import current_user
from backend.app.database import get_db
from backend.app.models import UsageEvent, User
from backend.app.settings import settings

router = APIRouter(prefix="/api/v1/creator", tags=["creator workspace"])
OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"


class IdeaRequest(BaseModel):
    niche: str = Field(min_length=2, max_length=120)
    platform: str = Field(default="TikTok", pattern="^(TikTok|YouTube Shorts|Both)$")
    language: str = Field(default="English", min_length=2, max_length=40)
    audience: str = Field(default="general audience", min_length=2, max_length=120)
    country: str = Field(default="United States", min_length=2, max_length=80)


class ScriptRequest(BaseModel):
    idea: str = Field(min_length=8, max_length=1500)
    platform: str = Field(default="TikTok", pattern="^(TikTok|YouTube Shorts|Both)$")
    language: str = Field(default="English", min_length=2, max_length=40)
    duration_seconds: int = Field(default=35, ge=15, le=180)
    tone: str = Field(default="energetic and clear", min_length=2, max_length=80)


def _access_and_limit(user: User) -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    owner = bool(settings.owner_email and user.email_verified and user.email.lower() == settings.owner_email.lower())
    trial_end = user.trial_ends_at
    if trial_end.tzinfo is None:
        trial_end = trial_end.replace(tzinfo=timezone.utc)
    subscription_end = user.subscription_expires_at
    if subscription_end and subscription_end.tzinfo is None:
        subscription_end = subscription_end.replace(tzinfo=timezone.utc)
    trial_active = now < trial_end
    paid_active = bool(subscription_end and now < subscription_end and user.subscription_status == "active")
    if owner:
        return "owner", 500
    if paid_active:
        return "subscriber", 100
    if trial_active:
        return "trial", 10
    raise HTTPException(status_code=402, detail="Your free trial has ended. Choose a subscription to continue.")


def _generate(instructions: str, prompt: str) -> str:
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="AI generation is not configured yet. Please try again later.")
    try:
        response = httpx.post(
            OPENAI_RESPONSES_URL,
            headers={
                "Authorization": f"Bearer {settings.openai_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": settings.openai_model,
                "instructions": instructions,
                "input": prompt,
                "max_output_tokens": 1800,
            },
            timeout=90.0,
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        detail = "AI provider rejected the request. Check the configured API key and billing."
        if exc.response.status_code == 429:
            detail = "AI provider rate limit or balance limit reached. Please try again later."
        raise HTTPException(status_code=502, detail=detail) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="AI generation service is temporarily unavailable.") from exc

    if data.get("output_text"):
        return data["output_text"].strip()
    chunks = []
    for item in data.get("output", []):
        if item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") == "output_text" and part.get("text"):
                    chunks.append(part["text"])
    result = "\n".join(chunks).strip()
    if not result:
        raise HTTPException(status_code=502, detail="AI returned an empty result. Please retry.")
    return result


def _reserve_usage(db: Session, user: User, action: str, limit: int) -> None:
    now = datetime.now(timezone.utc)
    day_start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
    count = db.scalar(
        select(func.count(UsageEvent.id)).where(
            UsageEvent.user_id == user.id,
            UsageEvent.created_at >= day_start,
        )
    ) or 0
    if count >= limit:
        raise HTTPException(status_code=429, detail=f"Daily AI generation limit reached ({limit} per day).")
    db.add(UsageEvent(user_id=user.id, action=action, created_at=now))
    db.commit()


@router.get("/usage")
def usage(user: User = Depends(current_user), db: Session = Depends(get_db)):
    plan, limit = _access_and_limit(user)
    now = datetime.now(timezone.utc)
    day_start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
    count = db.scalar(
        select(func.count(UsageEvent.id)).where(
            UsageEvent.user_id == user.id,
            UsageEvent.created_at >= day_start,
        )
    ) or 0
    return {"plan": plan, "used_today": count, "daily_limit": limit, "remaining_today": max(0, limit - count)}


@router.post("/ideas")
def generate_ideas(
    data: IdeaRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    plan, limit = _access_and_limit(user)
    prompt = (
        f"Create exactly 5 original short-form video ideas for the niche: {data.niche}. "
        f"Target platform: {data.platform}. Language: {data.language}. Audience: {data.audience}. "
        f"Target country: {data.country}. For each idea include a strong opening hook, the core concept, "
        "a visual approach, and a clear viewer payoff. Prioritize ideas that are easy for a solo creator "
        "to produce. Do not claim these are live trends or cite fabricated view/search statistics. "
        "Label the ideas 1 through 5."
    )
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="AI generation is not configured yet. Please try again later.")
    _reserve_usage(db, user, "ideas", limit)
    result = _generate(
        "You are NEXUS Creator AI, an expert short-form content strategist. Be specific, original, practical, and concise. Avoid guarantees of virality.",
        prompt,
    )
    return {"result": result, "platform": data.platform, "language": data.language, "plan": plan}


@router.post("/script")
def generate_script(
    data: ScriptRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    plan, limit = _access_and_limit(user)
    prompt = (
        f"Turn this video idea into a production-ready short-form script: {data.idea}\n"
        f"Platform: {data.platform}. Language: {data.language}. Target duration: {data.duration_seconds} seconds. "
        f"Tone: {data.tone}. Provide: (1) title, (2) hook for first 2 seconds, (3) timed scene-by-scene narration, "
        "(4) on-screen text per scene, (5) visual/B-roll direction, (6) caption, (7) CTA, "
        "(8) a short list of relevant hashtags. Keep spoken words suitable for the requested duration."
    )
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="AI generation is not configured yet. Please try again later.")
    _reserve_usage(db, user, "script", limit)
    result = _generate(
        "You are NEXUS Creator AI, a senior short-form video scriptwriter and video editor. Produce clear, shootable instructions and natural spoken language.",
        prompt,
    )
    return {"result": result, "platform": data.platform, "duration_seconds": data.duration_seconds, "plan": plan}
