from datetime import date
from decimal import Decimal

import pytest

from assistant.storage.enums import ReservationStatus
from assistant.storage.models import BudgetPeriod, BudgetReservation, UsageRecord
from tests.integration.checks import rejected


@pytest.fixture
async def period(db_session):
    row = BudgetPeriod(month_start=date(2026, 12, 1))
    db_session.add(row)
    await db_session.flush()
    return row


@pytest.fixture
async def reservation(db_session, period, sample_run):
    row = BudgetReservation(
        period=period, run=sample_run, attempt_key="call-1", estimated_usd=Decimal("0.01")
    )
    db_session.add(row)
    await db_session.flush()
    return row


def sample_usage(reservation):
    return UsageRecord(
        reservation_id=reservation.id,
        model="test-model",
        input_tokens=100,
        cached_input_tokens=1,
        output_tokens=10,
        latency_ms=150,
        input_usd_per_million=Decimal("0.75"),
        cached_usd_per_million=Decimal("0.075"),
        output_usd_per_million=Decimal("4.50"),
        actual_usd=Decimal("0.000119325"),
    )


async def test_monthly_defaults(period, reservation):
    assert period.allowance_usd == Decimal("20")
    assert period.stop_usd == Decimal("19")
    assert reservation.status == ReservationStatus.HELD


async def test_unique_month(db_session, period):
    async with rejected(db_session, "23505"):
        db_session.add(BudgetPeriod(month_start=period.month_start))


async def test_month_must_start_on_first(db_session):
    async with rejected(db_session, "23514", "ck_budget_periods_month_start"):
        db_session.add(BudgetPeriod(month_start=date(2026, 12, 2)))


async def test_stop_cannot_exceed_cap(db_session, period):
    async with rejected(db_session, "23514", "ck_budget_periods_limits"):
        period.stop_usd = Decimal("19.01")


async def test_retry_has_its_own_reservation(db_session, reservation):
    reservation.status = ReservationStatus.UNCERTAIN
    retry = BudgetReservation(
        period_id=reservation.period_id,
        run_id=reservation.run_id,
        attempt_key="call-2",
        estimated_usd=Decimal("0.01"),
    )
    db_session.add(retry)
    await db_session.flush()
    assert retry.status == ReservationStatus.HELD
    assert retry.id != reservation.id


async def test_duplicate_attempt(db_session, reservation):
    async with rejected(db_session, "23505"):
        db_session.add(
            BudgetReservation(
                period_id=reservation.period_id,
                run_id=reservation.run_id,
                attempt_key=reservation.attempt_key,
                estimated_usd=Decimal("0.01"),
            )
        )


async def test_positive_estimate(db_session, reservation):
    async with rejected(db_session, "23514", "ck_budget_reservations_estimate"):
        reservation.estimated_usd = Decimal("0")


async def test_cost_precision_and_single_charge(db_session, reservation):
    reservation.status = ReservationStatus.SETTLED
    db_session.add(sample_usage(reservation))
    await db_session.flush()
    await db_session.refresh(reservation, ["usage"])
    assert reservation.usage.actual_usd == Decimal("0.000119325")
    async with rejected(db_session, "23505"):
        db_session.add(sample_usage(reservation))


async def test_cached_tokens_cannot_exceed_input(db_session, reservation):
    usage = sample_usage(reservation)
    usage.cached_input_tokens = 101
    async with rejected(db_session, "23514", "ck_usage_records_tokens"):
        db_session.add(usage)


async def test_negative_cost(db_session, reservation):
    usage = sample_usage(reservation)
    usage.actual_usd = Decimal("-0.01")
    async with rejected(db_session, "23514", "ck_usage_records_cost"):
        db_session.add(usage)
