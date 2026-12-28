"""Reserve before dispatch. Never hold a database lock during inference."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.models.contracts import Usage
from assistant.storage.enums import ReservationStatus as Status
from assistant.storage.models import BudgetPeriod, BudgetReservation, Run, UsageRecord

INPUT, CACHED, OUTPUT = Decimal("0.75"), Decimal("0.075"), Decimal("4.50")
MAX_OUTPUT = 1024
MAX_STEPS = 5
TASK_LIMIT = Decimal("0.03")


class BudgetStop(Exception):
    pass


def cost(inputs: int, cached: int, outputs: int) -> Decimal:
    return ((inputs - cached) * INPUT + cached * CACHED + outputs * OUTPUT) / 1_000_000


@dataclass(frozen=True)
class Balance:
    spent: Decimal
    held: Decimal
    stop: Decimal
    attempts: int

    @property
    def total(self) -> Decimal:
        return self.spent + self.held

    def warning(self) -> str:
        for limit, message in (
            (self.stop, "Paid calls paused."),
            (18, "Optional research paused."),
            (16, "Nonessential background calls paused."),
            (15, "Monthly spending alert."),
            (10, "Monitor spending pace."),
        ):
            if self.total >= limit:
                return message
        return ""


async def period_for(db: AsyncSession, now: datetime) -> BudgetPeriod:
    month = now.astimezone(UTC).date().replace(day=1)
    await db.execute(insert(BudgetPeriod).values(month_start=month).on_conflict_do_nothing())
    # Every worker locks the same monthly row before reading totals.
    return (
        await db.scalars(
            select(BudgetPeriod).where(BudgetPeriod.month_start == month).with_for_update()
        )
    ).one()


async def balance(db: AsyncSession, period: BudgetPeriod, mock: bool) -> Balance:
    r = BudgetReservation
    # Local fixtures never consume the live allowance.
    simulated = r.attempt_key.startswith("mock:")
    spent, held, count = (
        await db.execute(
            select(
                func.coalesce(func.sum(UsageRecord.actual_usd), 0),
                func.coalesce(
                    func.sum(
                        case(
                            (r.status.in_([Status.HELD, Status.UNCERTAIN]), r.estimated_usd),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.count(r.id),
            )
            .select_from(r)
            .outerjoin(UsageRecord)
            .where(r.period_id == period.id, simulated if mock else ~simulated)
        )
    ).one()
    return Balance(spent, held, period.stop_usd, count)


async def reserve(
    db: AsyncSession,
    run: Run,
    estimate: Decimal,
    mock: bool,
    *,
    monthly_stop: float = 19,
    background: bool = False,
    optional: bool = False,
) -> UUID:
    period = await period_for(db, datetime.now(UTC))
    account = await balance(db, period, mock)
    cap = min(account.stop, Decimal(str(monthly_stop)))
    if estimate <= 0 or account.total + estimate > cap:
        raise BudgetStop("Monthly spending limit reached.")
    if (background and account.total >= 16) or (optional and account.total >= 18):
        raise BudgetStop("Optional work paused for this month.")

    # An event keeps its task allowance across worker retries.
    r = BudgetReservation
    rows = (
        await db.execute(
            select(r.status, UsageRecord.actual_usd)
            .join(Run, Run.id == r.run_id)
            .outerjoin(UsageRecord, UsageRecord.reservation_id == r.id)
            .where(Run.event_id == run.event_id)
        )
    ).all()
    if any(status in (Status.HELD, Status.UNCERTAIN) for status, _ in rows):
        raise BudgetStop("Earlier charge unconfirmed. No automatic retry.")
    limit = Decimal("0.30") if run.run_type == "specialist" else TASK_LIMIT
    if len(rows) >= MAX_STEPS or sum(value or Decimal(0) for _, value in rows) + estimate > limit:
        raise BudgetStop("Task budget or step limit reached.")
    prefix = "mock" if mock else "live"
    hold = BudgetReservation(
        period_id=period.id,
        run_id=run.id,
        estimated_usd=estimate,
        attempt_key=f"{prefix}:{run.event_id}:{len(rows) + 1}",
    )
    db.add(hold)
    await db.flush()
    return hold.id


async def settle(
    db: AsyncSession, hold_id: UUID, usage: Usage | None, *, rejected: bool = False
) -> None:
    # Serialize reconciliation with reservations, including unexpected overages.
    await db.execute(
        select(BudgetPeriod.id)
        .join(BudgetReservation)
        .where(BudgetReservation.id == hold_id)
        .with_for_update(of=BudgetPeriod)
    )
    hold = await db.get(BudgetReservation, hold_id, with_for_update=True)
    if hold is None:
        raise ValueError("Unknown reservation")
    if hold.status in (Status.SETTLED, Status.RELEASED):
        return
    if usage is None:
        hold.status = Status.RELEASED if rejected else Status.UNCERTAIN
        return
    hold.status = Status.SETTLED
    db.add(
        UsageRecord(
            reservation_id=hold.id,
            provider_response_id=usage.response_id,
            model=usage.model,
            input_tokens=usage.input_tokens,
            cached_input_tokens=usage.cached_input_tokens,
            output_tokens=usage.output_tokens,
            latency_ms=usage.latency_ms,
            input_usd_per_million=INPUT,
            cached_usd_per_million=CACHED,
            output_usd_per_million=OUTPUT,
            actual_usd=cost(usage.input_tokens, usage.cached_input_tokens, usage.output_tokens),
        )
    )
