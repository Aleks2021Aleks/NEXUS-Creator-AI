from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.app.creator import PLAN_QUOTAS, _period_window
from backend.app.payments import _split_revenue


def test_revenue_split_is_exact_and_preserves_every_micro_usdt():
    operating, owner = _split_revenue(20_000_001)
    assert operating == 14_000_000
    assert owner == 6_000_001
    assert operating + owner == 20_000_001


def test_revenue_split_rejects_non_positive_amounts():
    with pytest.raises(ValueError):
        _split_revenue(0)


def test_starter_quota_matches_weekly_offer():
    assert PLAN_QUOTAS["weekly"] == {
        "image": 10,
        "voice": 1,
        "ideas": 10,
        "script": 5,
        "video": 0,
        "period_days": 7,
    }


def test_video_tiers_have_expected_monthly_video_allowances():
    assert [PLAN_QUOTAS[name]["video"] for name in ("creator", "pro", "studio")] == [1, 5, 10]
    for name in ("creator", "pro", "studio"):
        assert PLAN_QUOTAS[name]["image"] == 20
        assert PLAN_QUOTAS[name]["voice"] == 2
        assert PLAN_QUOTAS[name]["ideas"] == 20
        assert PLAN_QUOTAS[name]["script"] == 10


def test_period_window_advances_on_the_subscription_cycle_boundary():
    anchor = datetime(2026, 12, 1, tzinfo=timezone.utc)
    user = SimpleNamespace(subscription_period_start=anchor, subscription_expires_at=anchor + timedelta(days=60))
    start, end = _period_window(user, "creator", anchor + timedelta(days=31))
    assert start == anchor + timedelta(days=30)
    assert end == anchor + timedelta(days=60)
