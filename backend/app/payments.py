from __future__ import annotations

import base64
import binascii
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.auth import current_user
from backend.app.database import get_db
from backend.app.models import PaymentOrder, User
from backend.app.settings import settings

router = APIRouter(prefix="/api/v1/payments", tags=["payments"])

# Official Tether USDt Jetton master on TON Mainnet.
USDT_TON_MASTER = "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs"
USDT_DECIMALS = 6
ORDER_TTL_MINUTES = 30
INDEXER_GRACE_MINUTES = 30
TONCENTER_V3 = "https://toncenter.com/api/v3/jetton/transfers"


class CreateOrderRequest(BaseModel):
    plan: str


def _raw_address(value: str) -> str:
    value = value.strip()
    if ":" in value:
        workchain, account = value.split(":", 1)
        return f"{int(workchain)}:{account.lower()}"
    padded = value.replace("-", "+").replace("_", "/")
    padded += "=" * ((4 - len(padded) % 4) % 4)
    decoded = base64.b64decode(padded)
    if len(decoded) != 36:
        raise ValueError("Invalid TON address")
    payload, checksum = decoded[:-2], decoded[-2:]
    crc = 0x0000
    for byte in payload:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    expected = crc.to_bytes(2, "big")
    if checksum != expected:
        raise ValueError("Invalid TON address checksum")
    workchain = int.from_bytes(payload[1:2], "big", signed=True)
    return f"{workchain}:{payload[2:34].hex()}"


def _micros_to_usdt(amount: int) -> str:
    return f"{Decimal(amount) / Decimal(10 ** USDT_DECIMALS):.6f}"


def _plan_details(plan: str) -> tuple[int, int, str]:
    if plan == "weekly":
        return settings.weekly_price_usd, 7, "7 Days"
    if plan == "monthly":
        return settings.monthly_price_usd, 30, "Monthly"
    if plan == "yearly":
        return settings.yearly_price_usd, 365, "Yearly"
    raise HTTPException(status_code=422, detail="Unknown subscription plan")


def _api_headers() -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if settings.toncenter_api_key:
        headers["X-API-Key"] = settings.toncenter_api_key
    return headers


def _fetch_incoming_transfers(start_utime: int) -> list[dict]:
    if not settings.ton_receiver_address:
        return []
    params = {
        "owner_address": settings.ton_receiver_address,
        "jetton_master": USDT_TON_MASTER,
        "direction": "in",
        "start_utime": max(0, start_utime - 60),
        "limit": 1000,
        "sort": "desc",
    }
    response = httpx.get(TONCENTER_V3, params=params, headers=_api_headers(), timeout=15.0)
    response.raise_for_status()
    return response.json().get("jetton_transfers", [])


def _find_matching_transfer(order: PaymentOrder, transfers: list[dict]) -> dict | None:
    try:
        receiver_raw = _raw_address(settings.ton_receiver_address)
        master_raw = _raw_address(USDT_TON_MASTER)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(status_code=500, detail="TON payment address configuration is invalid") from exc

    order_created = int(order.created_at.replace(tzinfo=timezone.utc).timestamp())
    for transfer in transfers:
        if transfer.get("transaction_aborted") is True:
            continue
        try:
            destination_raw = _raw_address(transfer.get("destination", ""))
            token_raw = _raw_address(transfer.get("jetton_master", ""))
            amount = int(transfer.get("amount", "0"))
            tx_hash = str(transfer.get("transaction_hash", "")).lower()
            tx_time = int(transfer.get("transaction_now", 0))
        except (ValueError, TypeError, binascii.Error):
            continue
        if destination_raw != receiver_raw or token_raw != master_raw:
            continue
        if amount != order.amount_micro or not tx_hash or tx_time < order_created:
            continue
        return {
            "transaction_hash": tx_hash,
            "amount_micro": amount,
            "transaction_now": tx_time,
        }
    return None


def _scan_for_payment(order: PaymentOrder) -> dict | None:
    if not settings.ton_receiver_address:
        raise HTTPException(status_code=503, detail="Crypto payments are not configured")
    try:
        start_utime = int(order.created_at.replace(tzinfo=timezone.utc).timestamp())
        return _find_matching_transfer(order, _fetch_incoming_transfers(start_utime))
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Could not verify TON blockchain payment right now") from exc


def _process_pending_payments() -> None:
    from backend.app.database import SessionLocal

    with SessionLocal() as db:
        pending = list(db.scalars(
            select(PaymentOrder).where(PaymentOrder.status == "pending").order_by(PaymentOrder.created_at.asc()).limit(500)
        ))
        if not pending or not settings.ton_receiver_address:
            return
        oldest = min(int(item.created_at.replace(tzinfo=timezone.utc).timestamp()) for item in pending)
        try:
            transfers = _fetch_incoming_transfers(oldest)
        except (httpx.HTTPError, ValueError):
            return
        for order in pending:
            match = _find_matching_transfer(order, transfers)
            if not match:
                if datetime.now(timezone.utc) > (order.expires_at.replace(tzinfo=timezone.utc) if order.expires_at.tzinfo is None else order.expires_at) + timedelta(minutes=INDEXER_GRACE_MINUTES):
                    order.status = "expired"
                continue
            expires = order.expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if match["transaction_now"] <= int(expires.timestamp()):
                try:
                    _activate_order(db, order, match)
                except HTTPException:
                    db.rollback()
        db.commit()


async def payment_monitor_loop() -> None:
    import asyncio
    import logging

    logger = logging.getLogger("nexus.payments")
    while True:
        try:
            await asyncio.to_thread(_process_pending_payments)
        except Exception:
            logger.exception("Background TON payment scan failed")
        await asyncio.sleep(30)


def _activate_order(db: Session, order: PaymentOrder, transfer: dict) -> None:
    already_used = db.scalar(
        select(PaymentOrder.id).where(
            PaymentOrder.transaction_hash == transfer["transaction_hash"],
            PaymentOrder.status == "paid",
        )
    )
    if already_used:
        order.status = "duplicate"
        return
    user = db.get(User, order.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Account for this order no longer exists")

    now = datetime.now(timezone.utc)
    current_end = user.subscription_expires_at
    if current_end and current_end.tzinfo is None:
        current_end = current_end.replace(tzinfo=timezone.utc)
    base = current_end if current_end and current_end > now else now
    days = {"weekly": 7, "monthly": 30, "yearly": 365}[order.plan]

    order.status = "paid"
    order.transaction_hash = transfer["transaction_hash"]
    order.paid_at = datetime.fromtimestamp(transfer["transaction_now"], timezone.utc)
    user.subscription_status = "active"
    user.subscription_plan = order.plan
    user.subscription_expires_at = base + timedelta(days=days)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="This blockchain transaction has already been credited")


@router.post("/orders", status_code=201)
def create_order(
    data: CreateOrderRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if not user.email_verified:
        raise HTTPException(status_code=403, detail="Verify your email before purchasing")
    if not settings.ton_receiver_address:
        raise HTTPException(status_code=503, detail="Crypto payments are not configured")

    base_price, days, label = _plan_details(data.plan)
    base_micro = base_price * (10 ** USDT_DECIMALS)
    now = datetime.now(timezone.utc)
    # A tiny unique micro-USDT suffix identifies each order without requiring a memo.
    suffix = secrets.randbelow(999) + 1
    amount_micro = base_micro + suffix
    for _ in range(100):
        exists = db.scalar(
            select(PaymentOrder.id).where(
                PaymentOrder.amount_micro == amount_micro,
                PaymentOrder.status == "pending",
                PaymentOrder.expires_at > now,
            )
        )
        if not exists:
            break
        suffix = secrets.randbelow(999) + 1
        amount_micro = base_micro + suffix
    else:
        raise HTTPException(status_code=503, detail="Could not allocate a unique payment amount. Try again.")

    order = PaymentOrder(
        id=str(uuid.uuid4()),
        user_id=user.id,
        plan=data.plan,
        amount_micro=amount_micro,
        status="pending",
        created_at=now,
        expires_at=now + timedelta(minutes=ORDER_TTL_MINUTES),
    )
    db.add(order)
    db.commit()
    return {
        "order_id": order.id,
        "plan": order.plan,
        "plan_name": label,
        "amount_usdt": _micros_to_usdt(order.amount_micro),
        "base_price_usd": base_price,
        "network": "TON Mainnet",
        "token": "USDT",
        "token_master": USDT_TON_MASTER,
        "receiver_address": settings.ton_receiver_address,
        "expires_at": order.expires_at.isoformat(),
        "status": order.status,
        "subscription_days": days,
        "note": "Send the exact USDT amount shown. The small final decimal digits identify your order.",
    }



@router.get("/current-order")
def get_current_order(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    order = db.scalar(
        select(PaymentOrder)
        .where(PaymentOrder.user_id == user.id, PaymentOrder.status == "pending")
        .order_by(PaymentOrder.created_at.desc())
    )
    if not order:
        raise HTTPException(status_code=404, detail="No pending payment order")
    now = datetime.now(timezone.utc)
    expires = order.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    transfer = _scan_for_payment(order)
    if transfer and transfer["transaction_now"] <= int(expires.timestamp()):
        _activate_order(db, order, transfer)
        db.refresh(order)
    elif now > expires + timedelta(minutes=INDEXER_GRACE_MINUTES):
        order.status = "expired"
        db.commit()
    return {
        "order_id": order.id,
        "plan": order.plan,
        "plan_name": {"weekly": "7 Days", "monthly": "Monthly", "yearly": "Yearly"}[order.plan],
        "amount_usdt": _micros_to_usdt(order.amount_micro),
        "receiver_address": settings.ton_receiver_address,
        "expires_at": order.expires_at.isoformat(),
        "status": order.status,
        "transaction_hash": order.transaction_hash,
    }

@router.get("/orders/{order_id}")
def get_order_status(
    order_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    order = db.scalar(
        select(PaymentOrder).where(PaymentOrder.id == order_id, PaymentOrder.user_id == user.id)
    )
    if not order:
        raise HTTPException(status_code=404, detail="Payment order not found")

    now = datetime.now(timezone.utc)
    expires = order.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if order.status == "pending":
        transfer = _scan_for_payment(order)
        if transfer and transfer["transaction_now"] <= int(expires.timestamp()):
            _activate_order(db, order, transfer)
            db.refresh(order)
        elif now > expires + timedelta(minutes=INDEXER_GRACE_MINUTES):
            order.status = "expired"
            db.commit()

    return {
        "order_id": order.id,
        "status": order.status,
        "plan": order.plan,
        "amount_usdt": _micros_to_usdt(order.amount_micro),
        "transaction_hash": order.transaction_hash,
        "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        "expires_at": order.expires_at.isoformat(),
    }
