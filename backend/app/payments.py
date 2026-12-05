from __future__ import annotations

import base64
import binascii
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.auth import current_user
from backend.app.database import get_db
from backend.app.models import FinanceEntry, PaymentOrder, User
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


class RecordExpenseRequest(BaseModel):
    category: str = Field(pattern="^(openai|video|railway|storage|other)$")
    amount_usdt: Decimal = Field(gt=0, max_digits=12, decimal_places=6)
    description: str = Field(min_length=3, max_length=255)
    reference: str = Field(min_length=3, max_length=100)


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


def _split_revenue(amount_micro: int) -> tuple[int, int]:
    if amount_micro <= 0:
        raise ValueError("Revenue must be positive")
    operating = amount_micro * 70 // 100
    return operating, amount_micro - operating


def _plan_details(plan: str) -> tuple[int, int, str]:
    if plan == "weekly":
        return settings.weekly_price_usd, 7, "Starter · 7 days"
    if plan in {"creator", "monthly"}:
        return settings.monthly_price_usd, 30, "Creator · 30 days"
    if plan == "pro":
        return settings.pro_price_usd, 30, "Pro · 30 days"
    if plan == "studio":
        return settings.studio_price_usd, 30, "Studio · 30 days"
    if plan == "yearly":
        return settings.yearly_price_usd, 365, "Legacy Yearly"
    raise HTTPException(status_code=422, detail="Unknown subscription plan")


# AI video generation is not connected to the production backend yet.
# Never accept payment for video entitlements until the provider and endpoint are live.
VIDEO_GENERATION_AVAILABLE = False


def _add_finance_entry(
    db: Session,
    *,
    source_key: str,
    entry_type: str,
    account: str,
    amount_micro: int,
    description: str,
    user_id: int | None = None,
    payment_order_id: str | None = None,
    basis: str = "actual",
) -> None:
    if amount_micro <= 0:
        return
    exists = db.scalar(select(FinanceEntry.id).where(FinanceEntry.source_key == source_key))
    if exists:
        return
    db.add(FinanceEntry(
        source_key=source_key,
        entry_type=entry_type,
        account=account,
        amount_micro=amount_micro,
        basis=basis,
        description=description[:255],
        user_id=user_id,
        payment_order_id=payment_order_id,
        created_at=datetime.now(timezone.utc),
    ))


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
    was_active = bool(current_end and current_end > now and user.subscription_status == "active")
    base = current_end if was_active else now
    canonical_plan = "creator" if order.plan == "monthly" else order.plan
    _, days, _ = _plan_details(canonical_plan)
    old_plan = "creator" if user.subscription_plan == "monthly" else user.subscription_plan
    period_anchor = user.subscription_period_start
    if period_anchor and period_anchor.tzinfo is None:
        period_anchor = period_anchor.replace(tzinfo=timezone.utc)
    if not was_active or old_plan != canonical_plan or not period_anchor:
        period_anchor = now

    order.status = "paid"
    order.plan = canonical_plan
    order.transaction_hash = transfer["transaction_hash"]
    order.paid_at = datetime.fromtimestamp(transfer["transaction_now"], timezone.utc)
    user.subscription_status = "active"
    user.subscription_plan = canonical_plan
    user.subscription_period_start = period_anchor
    user.subscription_expires_at = base + timedelta(days=days)

    gross = int(order.amount_micro)
    operating, owner_share = _split_revenue(gross)
    _add_finance_entry(
        db, source_key=f"payment:{order.id}:received", entry_type="payment_received",
        account="gross", amount_micro=gross, description=f"USDT TON payment for {canonical_plan}",
        user_id=user.id, payment_order_id=order.id,
    )
    _add_finance_entry(
        db, source_key=f"payment:{order.id}:operating", entry_type="operating_allocation",
        account="operating", amount_micro=operating, description="70% operating allocation",
        user_id=user.id, payment_order_id=order.id,
    )
    _add_finance_entry(
        db, source_key=f"payment:{order.id}:owner", entry_type="owner_allocation",
        account="owner", amount_micro=owner_share, description="30% owner allocation",
        user_id=user.id, payment_order_id=order.id,
    )
    infrastructure_budget = 250_000 if canonical_plan == "weekly" else 1_000_000
    _add_finance_entry(
        db, source_key=f"payment:{order.id}:infra-estimate", entry_type="estimated_infrastructure_cost",
        account="operating", amount_micro=infrastructure_budget,
        description="Allocated infrastructure budget estimate for subscription period",
        user_id=user.id, payment_order_id=order.id, basis="estimated",
    )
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

    if data.plan == "yearly":
        raise HTTPException(status_code=410, detail="The legacy yearly plan is no longer available for new purchases.")
    canonical_plan = "creator" if data.plan == "monthly" else data.plan
    if canonical_plan in {"creator", "pro", "studio"} and not VIDEO_GENERATION_AVAILABLE:
        raise HTTPException(status_code=503, detail="AI video plans are not available yet. The video generation provider is not connected to production.")
    base_price, days, label = _plan_details(canonical_plan)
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
        plan=canonical_plan,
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


@router.get("/finance-summary")
def finance_summary(user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not (settings.owner_email and user.email_verified and user.email.lower() == settings.owner_email.lower()):
        raise HTTPException(status_code=403, detail="Owner access required")

    entries = list(db.scalars(select(FinanceEntry).order_by(FinanceEntry.created_at.desc()).limit(100)))
    totals = {
        "gross_revenue": 0,
        "operating_allocated": 0,
        "owner_allocated": 0,
        "estimated_costs": 0,
        "actual_costs": 0,
    }
    for entry in db.scalars(select(FinanceEntry)):
        if entry.entry_type == "payment_received":
            totals["gross_revenue"] += entry.amount_micro
        elif entry.entry_type == "operating_allocation":
            totals["operating_allocated"] += entry.amount_micro
        elif entry.entry_type == "owner_allocation":
            totals["owner_allocated"] += entry.amount_micro
        elif entry.entry_type in {"estimated_ai_cost", "estimated_infrastructure_cost"}:
            totals["estimated_costs"] += entry.amount_micro
        elif entry.entry_type in {"actual_ai_cost", "actual_infrastructure_cost", "refund"}:
            totals["actual_costs"] += entry.amount_micro

    operating_balance = totals["operating_allocated"] - totals["estimated_costs"] - totals["actual_costs"]
    def dollars(value: int) -> str:
        return f"{Decimal(value) / Decimal(10 ** USDT_DECIMALS):.6f}"

    return {
        **{key: dollars(value) for key, value in totals.items()},
        "operating_balance_estimated": dollars(operating_balance),
        "video_generation_available": VIDEO_GENERATION_AVAILABLE,
        "entries": [{
            "id": item.id,
            "type": item.entry_type,
            "account": item.account,
            "amount_usdt": dollars(item.amount_micro),
            "basis": item.basis,
            "description": item.description,
            "created_at": item.created_at.isoformat(),
        } for item in entries],
    }


@router.post("/finance-expenses", status_code=201)
def record_finance_expense(
    data: RecordExpenseRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if not (settings.owner_email and user.email_verified and user.email.lower() == settings.owner_email.lower()):
        raise HTTPException(status_code=403, detail="Owner access required")

    source_key = f"manual-expense:{data.reference.strip()}"
    existing = db.scalar(select(FinanceEntry.id).where(FinanceEntry.source_key == source_key))
    if existing:
        raise HTTPException(status_code=409, detail="This expense reference has already been recorded")

    amount_micro = int((data.amount_usdt * Decimal(10 ** USDT_DECIMALS)).quantize(Decimal("1")))
    if amount_micro <= 0:
        raise HTTPException(status_code=422, detail="Expense amount is too small")

    entry_type = "actual_ai_cost" if data.category in {"openai", "video"} else "actual_infrastructure_cost"
    entry = FinanceEntry(
        source_key=source_key,
        entry_type=entry_type,
        account="operating",
        amount_micro=amount_micro,
        basis="actual",
        description=f"{data.category.upper()}: {data.description.strip()}",
        created_at=datetime.now(timezone.utc),
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return {
        "id": entry.id,
        "amount_usdt": _micros_to_usdt(entry.amount_micro),
        "entry_type": entry.entry_type,
        "description": entry.description,
        "reference": data.reference.strip(),
    }
