from datetime import datetime, time, timedelta, timezone
import base64
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth import current_user
from backend.app.database import get_db
from backend.app.models import CreatorProject, FinanceEntry, UsageEvent, User
from backend.app.settings import settings

router = APIRouter(prefix="/api/v1/creator", tags=["creator workspace"])
OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"


class IdeaRequest(BaseModel):
    niche: str = Field(min_length=1, max_length=120)
    platform: str = Field(default="TikTok", min_length=1, max_length=40)
    language: str = Field(default="English", min_length=1, max_length=40)
    audience: str = Field(default="general audience", min_length=1, max_length=120)
    country: str = Field(default="United States", min_length=1, max_length=80)


class ScriptRequest(BaseModel):
    idea: str = Field(min_length=1, max_length=1500)
    platform: str = Field(default="TikTok", pattern="^(TikTok|YouTube Shorts|Instagram Reels|All platforms|Both)$")
    language: str = Field(default="English", min_length=2, max_length=40)
    duration_seconds: int = Field(default=35, ge=15, le=180)
    tone: str = Field(default="energetic and clear", min_length=1, max_length=80)


PLAN_QUOTAS = {
    "weekly": {"image": 10, "voice": 1, "ideas": 10, "script": 5, "video": 0, "period_days": 7},
    "creator": {"image": 20, "voice": 2, "ideas": 20, "script": 10, "video": 1, "period_days": 30},
    "monthly": {"image": 20, "voice": 2, "ideas": 20, "script": 10, "video": 1, "period_days": 30},
    "pro": {"image": 20, "voice": 2, "ideas": 20, "script": 10, "video": 5, "period_days": 30},
    "studio": {"image": 20, "voice": 2, "ideas": 20, "script": 10, "video": 10, "period_days": 30},
    "yearly": {"image": 20, "voice": 2, "ideas": 20, "script": 10, "video": 0, "period_days": 30},
}

# Budget estimates only; reconcile these against provider usage and invoices.
ESTIMATED_COST_MICRO_USD = {
    "image": 100_000,   # $0.10 per image
    "voice": 300_000,   # $0.30 per voiceover
    "ideas": 5_000,     # $0.005 per request
    "script": 15_000,   # $0.015 per request
}


def _is_owner(user: User) -> bool:
    return bool(settings.owner_email and user.email_verified and user.email.lower() == settings.owner_email.lower())


def _access_and_limit(user: User) -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    trial_end = user.trial_ends_at
    if trial_end.tzinfo is None:
        trial_end = trial_end.replace(tzinfo=timezone.utc)
    subscription_end = user.subscription_expires_at
    if subscription_end and subscription_end.tzinfo is None:
        subscription_end = subscription_end.replace(tzinfo=timezone.utc)
    if _is_owner(user):
        return "owner", 500
    if subscription_end and now < subscription_end and user.subscription_status == "active":
        return user.subscription_plan or "creator", 100
    if now < trial_end:
        return "trial", 10
    raise HTTPException(status_code=402, detail="Your free trial has ended. Choose a subscription to continue.")


def _period_window(user: User, plan: str, now: datetime) -> tuple[datetime, datetime]:
    days = PLAN_QUOTAS[plan]["period_days"]
    anchor = user.subscription_period_start
    if anchor and anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    if not anchor:
        expiry = user.subscription_expires_at
        if expiry and expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        anchor = expiry - timedelta(days=days) if expiry else now
    if anchor > now:
        return anchor, anchor + timedelta(days=days)
    index = int((now - anchor).total_seconds() // (days * 86400))
    start = anchor + timedelta(days=index * days)
    return start, start + timedelta(days=days)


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
            provider_code = ""
            provider_type = ""
            try:
                error_data = exc.response.json().get("error", {})
                provider_code = str(error_data.get("code") or "").lower()
                provider_type = str(error_data.get("type") or "").lower()
            except (ValueError, AttributeError):
                pass
            if provider_code in {"insufficient_quota", "billing_hard_limit_reached"} or provider_type == "insufficient_quota":
                detail = "OpenAI API balance or monthly spending limit reached. Add API billing/credits or raise the project spending limit in the OpenAI Platform."
            elif provider_code in {"rate_limit_exceeded", "requests"} or provider_type == "rate_limit_exceeded":
                detail = "OpenAI API rate limit reached. Wait briefly and retry; if it persists, review your model/project rate limits."
            else:
                detail = "OpenAI returned HTTP 429. This is separate from your NEXUS 0/500 daily allowance; check API billing and rate limits in the OpenAI Platform."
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


def _count_action(db: Session, user: User, action: str, start: datetime, end: datetime | None = None) -> int:
    query = select(func.count(UsageEvent.id)).where(
        UsageEvent.user_id == user.id,
        UsageEvent.action == action,
        UsageEvent.created_at >= start,
    )
    if end:
        query = query.where(UsageEvent.created_at < end)
    return int(db.scalar(query) or 0)


def _check_usage_limit(db: Session, user: User, limit: int, action: str) -> None:
    now = datetime.now(timezone.utc)
    plan, daily_limit = _access_and_limit(user)
    if plan == "owner":
        return
    if plan in PLAN_QUOTAS:
        quota = PLAN_QUOTAS[plan].get(action, 0)
        if quota <= 0:
            raise HTTPException(status_code=403, detail="This feature is not included in your subscription.")
        start, end = _period_window(user, plan, now)
        if _count_action(db, user, action, start, end) >= quota:
            raise HTTPException(status_code=429, detail=f"{action.title()} quota reached ({quota} per subscription period).")
        return
    day_start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
    count = db.scalar(select(func.count(UsageEvent.id)).where(
        UsageEvent.user_id == user.id, UsageEvent.created_at >= day_start
    )) or 0
    if count >= daily_limit:
        raise HTTPException(status_code=429, detail=f"Daily AI generation limit reached ({daily_limit} per day).")


def _record_usage(db: Session, user: User, action: str) -> None:
    now = datetime.now(timezone.utc)
    db.add(UsageEvent(user_id=user.id, action=action, created_at=now))
    estimate = ESTIMATED_COST_MICRO_USD.get(action, 0)
    if estimate:
        db.add(FinanceEntry(
            user_id=user.id,
            source_key=f"usage:{user.id}:{uuid.uuid4()}",
            entry_type="estimated_ai_cost",
            account="operating",
            amount_micro=estimate,
            basis="estimated",
            description=f"Estimated provider cost for {action}",
            created_at=now,
        ))
    db.commit()


@router.get("/usage")
def usage(user: User = Depends(current_user), db: Session = Depends(get_db)):
    plan, daily_limit = _access_and_limit(user)
    now = datetime.now(timezone.utc)
    if plan == "owner":
        quotas = {"ideas": 500, "script": 500, "images": 500, "voice": 500, "video": 0}
        start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
        end = start + timedelta(days=1)
        used = {key: _count_action(db, user, "image" if key == "images" else key, start, end) for key in ("ideas", "script", "images", "voice")}
        return {"plan": plan, "is_owner": True, "used_today": sum(used.values()), "daily_limit": daily_limit,
                "remaining_today": max(0, daily_limit - sum(used.values())), "period_start": start.isoformat(),
                "period_end": end.isoformat(), "quotas": quotas, "used": used,
                "remaining": {key: max(0, quotas[key] - used.get(key, 0)) for key in quotas}}
    if plan in PLAN_QUOTAS:
        start, end = _period_window(user, plan, now)
        plan_quota = PLAN_QUOTAS[plan]
        used = {key: _count_action(db, user, "image" if key == "images" else key, start, end) for key in ("ideas", "script", "images", "voice", "video")}
        quotas = {"ideas": plan_quota["ideas"], "script": plan_quota["script"], "images": plan_quota["image"], "voice": plan_quota["voice"], "video": plan_quota["video"]}
        return {"plan": "creator" if plan == "monthly" else plan, "is_owner": False,
                "period_start": start.isoformat(), "period_end": end.isoformat(),
                "quotas": quotas, "used": used,
                "remaining": {key: max(0, quotas[key] - used[key]) for key in quotas},
                "used_today": 0, "daily_limit": 0, "remaining_today": 0}
    day_start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
    count = db.scalar(select(func.count(UsageEvent.id)).where(
        UsageEvent.user_id == user.id, UsageEvent.created_at >= day_start
    )) or 0
    return {"plan": plan, "is_owner": False, "used_today": count, "daily_limit": daily_limit,
            "remaining_today": max(0, daily_limit - count),
            "quotas": {"ideas": daily_limit, "script": daily_limit, "images": daily_limit, "voice": daily_limit, "video": 0},
            "used": {}, "remaining": {}}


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
    _check_usage_limit(db, user, limit, "ideas")
    result = _generate(
        "You are NEXUS Creator AI, an expert short-form content strategist. Be specific, original, practical, and concise. Avoid guarantees of virality.",
        prompt,
    )
    _record_usage(db, user, "ideas")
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
    _check_usage_limit(db, user, limit, "script")
    result = _generate(
        "You are NEXUS Creator AI, a senior short-form video scriptwriter and video editor. Produce clear, shootable instructions and natural spoken language.",
        prompt,
    )
    _record_usage(db, user, "script")
    return {"result": result, "platform": data.platform, "duration_seconds": data.duration_seconds, "plan": plan}


class ImageRequest(BaseModel):
    prompt: str = Field(min_length=8, max_length=1500)
    style: str = Field(default="cinematic", max_length=80)


class VoiceRequest(BaseModel):
    text: str = Field(min_length=5, max_length=1200)
    voice: str = Field(default="marin", pattern="^(alloy|ash|ballad|coral|echo|sage|shimmer|verse|marin|cedar)$")
    style: str = Field(default="Natural", pattern="^(Natural|Warm|Confident|Expressive)$")


def _generate_realtime_voice(text: str, voice: str, style: str) -> bytes:
    """Generate a downloadable WAV voiceover using the Realtime API."""
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="Voice generation is not configured. Add an OpenAI API key.")

    import io
    import json
    import wave

    from websockets.exceptions import WebSocketException
    from websockets.sync.client import connect

    model = "gpt-realtime-2.1-mini"
    url = f"wss://api.openai.com/v1/realtime?model={model}"
    style_instructions = {
        "Natural": "Use a clear, natural, conversational narration.",
        "Warm": "Use a warm, friendly, reassuring narrator delivery.",
        "Confident": "Use a confident, polished, authoritative narrator delivery.",
        "Expressive": "Use expressive, engaging storytelling with varied intonation.",
    }
    instructions = (
        "You are a professional voiceover narrator. Speak the user's supplied text exactly as written, "
        "without adding an introduction, conclusion, commentary, or extra words. "
        "Preserve the language, wording, punctuation, and meaning. "
        + style_instructions.get(style, style_instructions["Natural"])
    )
    audio_chunks: list[bytes] = []
    completed = False

    try:
        with connect(
            url,
            additional_headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            open_timeout=25,
            close_timeout=5,
            max_size=16 * 1024 * 1024,
        ) as ws:
            # Wait for the server to create the Realtime session.
            first_event = json.loads(ws.recv(timeout=30))
            if first_event.get("type") == "error":
                raise RuntimeError(first_event.get("error", {}).get("message", "Realtime session failed"))
            if first_event.get("type") != "session.created":
                raise RuntimeError("Realtime session did not initialize correctly")

            ws.send(json.dumps({
                "type": "session.update",
                "session": {
                    "type": "realtime",
                    "instructions": instructions,
                    "audio": {
                        "output": {
                            "format": {"type": "audio/pcm", "rate": 24000},
                            "voice": voice,
                        }
                    },
                },
            }))

            # Do not submit text until the server confirms the session settings.
            while True:
                event = json.loads(ws.recv(timeout=30))
                if event.get("type") == "error":
                    raise RuntimeError(event.get("error", {}).get("message", "Realtime session configuration failed"))
                if event.get("type") == "session.updated":
                    break

            ws.send(json.dumps({
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{
                        "type": "input_text",
                        "text": "Narrate the following text exactly as provided:\n\n" + text,
                    }],
                },
            }))
            ws.send(json.dumps({
                "type": "response.create",
                "response": {
                    "output_modalities": ["audio"],
                    "audio": {
                        "output": {
                            "format": {"type": "audio/pcm", "rate": 24000},
                            "voice": voice,
                        }
                    },
                    "max_output_tokens": 4096,
                },
            }))

            while True:
                event = json.loads(ws.recv(timeout=180))
                event_type = event.get("type")
                if event_type == "response.output_audio.delta":
                    delta = event.get("delta")
                    if delta:
                        audio_chunks.append(base64.b64decode(delta))
                elif event_type == "error":
                    raise RuntimeError(event.get("error", {}).get("message", "Realtime voice generation failed"))
                elif event_type == "response.done":
                    response = event.get("response", {})
                    if response.get("status") != "completed":
                        details = response.get("status_details") or {}
                        error = details.get("error") or {}
                        raise RuntimeError(error.get("message") or "Realtime voice generation did not complete")
                    completed = True
                    break

        pcm_audio = b"".join(audio_chunks)
        if not completed or not pcm_audio:
            raise RuntimeError("Realtime API returned no audio data")

        # Realtime PCM output is mono, signed 16-bit little-endian at 24 kHz.
        wav_buffer = io.BytesIO()
        with wave.open(wav_buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(24000)
            wav_file.writeframes(pcm_audio)
        return wav_buffer.getvalue()

    except HTTPException:
        raise
    except (WebSocketException, OSError, TimeoutError, ValueError, RuntimeError) as exc:
        message = str(exc).lower()
        if "insufficient_quota" in message or "billing" in message or "quota" in message:
            raise HTTPException(status_code=502, detail="OpenAI API balance or spending limit reached. Check API billing in the OpenAI Platform.") from exc
        raise HTTPException(status_code=502, detail="Realtime voice generation failed or timed out. Please retry; if it continues, check OpenAI API access and model availability.") from exc



class ProjectSaveRequest(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    project_type: str = Field(min_length=2, max_length=32)
    content: str = Field(min_length=1, max_length=20000)


@router.post("/image")
def generate_image(data: ImageRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    plan, limit = _access_and_limit(user)
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="Image generation is not configured. Add an OpenAI API key.")
    _check_usage_limit(db, user, limit, "image")
    try:
        response = httpx.post(
            "https://api.openai.com/v1/images/generations",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            json={"model": "gpt-image-2.5-flare", "prompt": f"{data.prompt}. Art direction: {data.style}. Vertical social media composition, no watermarks, no embedded text unless requested.", "size": "1024x1536", "quality": "medium"},
            timeout=120.0,
        )
        response.raise_for_status()
        payload = response.json()
        encoded = payload["data"][0].get("b64_json")
        if not encoded:
            raise ValueError("No image returned")
        _record_usage(db, user, "image")
        return {"image_data_url": "data:image/png;base64," + encoded, "plan": plan}
    except httpx.HTTPStatusError as exc:
        detail = "Image provider rejected the request. Check OpenAI API access and billing."
        if exc.response.status_code == 429:
            detail = "Image generation rate or balance limit reached. Try again later."
        raise HTTPException(status_code=502, detail=detail) from exc
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
        raise HTTPException(status_code=502, detail="Could not generate image right now. Please retry.") from exc


@router.post("/voice")
def generate_voice(data: VoiceRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    plan, limit = _access_and_limit(user)
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="Voice generation is not configured. Add an OpenAI API key.")
    _check_usage_limit(db, user, limit, "voice")
    audio_wav = _generate_realtime_voice(data.text, data.voice, data.style)
    _record_usage(db, user, "voice")
    return {
        "audio_base64": base64.b64encode(audio_wav).decode("ascii"),
        "mime_type": "audio/wav",
        "file_extension": "wav",
        "model": "gpt-realtime-2.1-mini",
        "plan": plan,
    }



@router.get("/projects")
def list_projects(user: User = Depends(current_user), db: Session = Depends(get_db)):
    projects = db.scalars(select(CreatorProject).where(CreatorProject.user_id == user.id).order_by(CreatorProject.created_at.desc()).limit(100)).all()
    return {"projects": [{"id": p.id, "title": p.title, "project_type": p.project_type, "content": p.content, "created_at": p.created_at.isoformat()} for p in projects]}


@router.post("/projects", status_code=201)
def save_project(data: ProjectSaveRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = CreatorProject(user_id=user.id, title=data.title, project_type=data.project_type, content=data.content)
    db.add(project)
    db.commit()
    db.refresh(project)
    return {"id": project.id, "title": project.title, "project_type": project.project_type, "created_at": project.created_at.isoformat()}


@router.delete("/projects/{project_id}")
def delete_project(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = db.scalar(select(CreatorProject).where(CreatorProject.id == project_id, CreatorProject.user_id == user.id))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    db.delete(project)
    db.commit()
    return {"deleted": True}
