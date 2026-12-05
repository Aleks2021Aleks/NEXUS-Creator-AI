from datetime import datetime, timedelta, timezone
import hashlib
import secrets
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models import User, PaymentOrder, UsageEvent, CreatorProject
from backend.app.settings import settings

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])
bearer = HTTPBearer(auto_error=False)
password_hash = PasswordHash.recommended()


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=32, max_length=256)


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class ProfileUpdateRequest(BaseModel):
    display_name: str = Field(default="", max_length=80)
    preferred_language: str = Field(default="English", min_length=2, max_length=16)
    timezone_name: str = Field(default="Europe/Kyiv", min_length=2, max_length=64)


class DeleteAccountRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    confirmation: str = Field(min_length=6, max_length=16)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _send_verification_email(email: str, token: str) -> None:
    if not settings.resend_api_key or not settings.resend_from_email:
        raise HTTPException(
            status_code=503,
            detail="Email delivery is not configured yet. Please contact support.",
        )

    link = f"{settings.app_base_url.rstrip('/')}/api/v1/auth/verify-email?token={token}"
    payload = {
        "from": settings.resend_from_email,
        "to": [email],
        "subject": "Verify your NEXUS Creator AI email",
        "text": (
            "Welcome to NEXUS Creator AI!\n\n"
            "Confirm your email using this link (valid for 30 minutes):\n"
            f"{link}\n\n"
            "If you did not create this account, ignore this message."
        ),
    }
    request = Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.resend_api_key}",
            "Content-Type": "application/json",
            "User-Agent": "NEXUS-Creator-AI/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            if response.status not in (200, 201, 202):
                raise HTTPException(status_code=502, detail="Email provider rejected the verification email.")
    except HTTPError as exc:
        # Do not expose provider response bodies, credentials, or recipient data to the client.
        raise HTTPException(status_code=502, detail="Email provider rejected the verification email. Check Resend sender configuration.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise HTTPException(status_code=502, detail="Could not reach the email provider. Try again later.") from exc


def make_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": str(user.id), "iat": now, "exp": now + timedelta(days=7)}, settings.secret_key, algorithm="HS256")


def current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer), db: Session = Depends(get_db)) -> User:
    if not credentials:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        payload = jwt.decode(credentials.credentials, settings.secret_key, algorithms=["HS256"])
        user = db.get(User, int(payload["sub"]))
    except (jwt.InvalidTokenError, KeyError, ValueError):
        user = None
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    return user


@router.post("/register", status_code=201)
def register(data: RegisterRequest, db: Session = Depends(get_db)):
    email = data.email.lower().strip()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    now = datetime.now(timezone.utc)
    raw_token = secrets.token_urlsafe(32)
    user = User(
        email=email,
        password_hash=password_hash.hash(data.password),
        email_verified=False,
        verification_token_hash=_token_hash(raw_token),
        verification_expires_at=now + timedelta(minutes=30),
        created_at=now,
        trial_ends_at=now + timedelta(days=settings.trial_days),
        subscription_status="trial",
    )
    db.add(user)
    db.commit()
    try:
        _send_verification_email(email, raw_token)
    except HTTPException:
        db.delete(user)
        db.commit()
        raise
    return {"message": "Account created. Check your email to verify your address.", "verification_required": True}



@router.post("/resend-verification")
def resend_verification(data: ResendVerificationRequest, db: Session = Depends(get_db)):
    email = data.email.lower().strip()
    user = db.query(User).filter(User.email == email).first()
    # Return the same response whether or not the account exists.
    if user and not user.email_verified:
        raw_token = secrets.token_urlsafe(32)
        user.verification_token_hash = _token_hash(raw_token)
        user.verification_expires_at = datetime.now(timezone.utc) + timedelta(minutes=30)
        db.commit()
        _send_verification_email(email, raw_token)
    return {"message": "If the account exists and is not verified, a new confirmation link has been sent."}


def _confirm_email(token: str, db: Session):
    user = db.query(User).filter(User.verification_token_hash == _token_hash(token)).first()
    if not user or not user.verification_expires_at:
        raise HTTPException(status_code=400, detail="Invalid or expired verification link")
    expires = user.verification_expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) >= expires:
        raise HTTPException(status_code=400, detail="Verification link expired. Request a new one.")
    user.email_verified = True
    user.verification_token_hash = None
    user.verification_expires_at = None
    db.commit()
    return {"message": "Email verified. You can now sign in."}


@router.post("/verify-email")
def verify_email(data: VerifyEmailRequest, db: Session = Depends(get_db)):
    return _confirm_email(data.token, db)


@router.get("/verify-email", response_class=HTMLResponse)
def verify_email_link(token: str = Query(min_length=32, max_length=256), db: Session = Depends(get_db)):
    try:
        _confirm_email(token, db)
        return "<main><h1>Email verified</h1><p>Your NEXUS Creator AI account is confirmed. You can now sign in.</p></main>"
    except HTTPException as exc:
        return HTMLResponse(f"""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>NEXUS Creator AI</title></head><body style="font-family:Arial,sans-serif;max-width:520px;margin:12vh auto;padding:24px;color:#e8edf7;background:#101522"><h1>Verification failed</h1><p>{exc.detail}</p><p>Request a fresh confirmation email:</p><form id="resend"><input name="email" type="email" required placeholder="Your email address" style="box-sizing:border-box;width:100%;padding:12px;margin:8px 0"><button style="padding:12px 18px">Send new link</button></form><p id="result"></p><script>document.getElementById('resend').addEventListener('submit',async e=>{{e.preventDefault();const email=new FormData(e.target).get('email');const r=await fetch('/api/v1/auth/resend-verification',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{email}})}});document.getElementById('result').textContent=r.ok?'If the account exists and is not verified, a new confirmation link has been sent. Check your inbox.':'Could not send the email. Please try again later.';}});</script></body></html>""", status_code=exc.status_code)


@router.post("/login")
def login(data: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == data.email.lower().strip()).first()
    if not user or not password_hash.verify(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Incorrect email or password")
    if not user.email_verified:
        raise HTTPException(status_code=403, detail="Verify your email before signing in")
    return {"access_token": make_token(user), "token_type": "bearer"}


@router.get("/profile")
def get_profile(user: User = Depends(current_user)):
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name or "",
        "preferred_language": user.preferred_language or "English",
        "timezone_name": user.timezone_name or "Europe/Kyiv",
        "email_verified": user.email_verified,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


@router.patch("/profile")
def update_profile(data: ProfileUpdateRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    user.display_name = data.display_name.strip() or None
    user.preferred_language = data.preferred_language
    user.timezone_name = data.timezone_name
    db.commit()
    db.refresh(user)
    return get_profile(user)


@router.get("/me")
def me(user: User = Depends(current_user)):
    owner = bool(settings.owner_email and user.email_verified and user.email.lower() == settings.owner_email.lower())
    now = datetime.now(timezone.utc)
    trial_end = user.trial_ends_at
    if trial_end.tzinfo is None:
        trial_end = trial_end.replace(tzinfo=timezone.utc)
    trial_active = now < trial_end
    subscription_end = user.subscription_expires_at
    if subscription_end and subscription_end.tzinfo is None:
        subscription_end = subscription_end.replace(tzinfo=timezone.utc)
    subscription_active = bool(subscription_end and now < subscription_end and user.subscription_status == "active")
    access_active = owner or trial_active or subscription_active
    return {
        "id": user.id,
        "email": user.email,
        "email_verified": user.email_verified,
        "is_owner": owner,
        "plan": "owner" if owner else (user.subscription_plan if subscription_active else ("trial" if trial_active else "inactive")),
        "trial_ends_at": trial_end.isoformat(),
        "trial_active": trial_active or owner,
        "subscription_status": user.subscription_status,
        "subscription_expires_at": subscription_end.isoformat() if subscription_end else None,
        "subscription_active": subscription_active,
        "access_active": access_active,
    }


@router.delete("/account")
def delete_account(data: DeleteAccountRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if data.confirmation != "DELETE":
        raise HTTPException(status_code=400, detail='Type DELETE to confirm permanent account removal')
    if not password_hash.verify(data.password, user.password_hash):
        raise HTTPException(status_code=403, detail="Password is incorrect")
    db.query(CreatorProject).filter(CreatorProject.user_id == user.id).delete(synchronize_session=False)
    db.query(UsageEvent).filter(UsageEvent.user_id == user.id).delete(synchronize_session=False)
    db.query(PaymentOrder).filter(PaymentOrder.user_id == user.id).delete(synchronize_session=False)
    db.delete(user)
    db.commit()
    return {"message": "Account and associated data permanently deleted"}
