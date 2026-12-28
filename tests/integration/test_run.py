from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import selectinload

from assistant.storage.enums import RunStatus
from assistant.storage.models import Event, Run
from tests.integration.checks import rejected


async def test_create_run(sample_run, sample_event):
    assert sample_run.event_id == sample_event.id
    assert sample_run.started_at.tzinfo and sample_run.finished_at is None


async def test_running_by_default(sample_run):
    assert sample_run.status is RunStatus.RUNNING


async def test_retry_preserves_history(db_session, sample_run):
    sample_run.status = RunStatus.FAILED
    sample_run.finished_at = sample_run.started_at
    retry = Run(event_id=sample_run.event_id, run_type="echo", attempt_number=2)
    db_session.add(retry)
    await db_session.flush()
    assert list(await db_session.scalars(select(Run.status).order_by(Run.attempt_number))) == [
        RunStatus.FAILED,
        RunStatus.RUNNING,
    ]


async def test_duplicate_attempt(db_session, sample_run):
    async with rejected(db_session, "23505", "uq_runs_event_attempt"):
        db_session.add(Run(event_id=sample_run.event_id, run_type="echo", attempt_number=1))


@pytest.mark.parametrize("number", [0, -1])
async def test_invalid_attempt(db_session, sample_run, number):
    async with rejected(db_session, "23514", "ck_runs_attempt_positive"):
        sample_run.attempt_number = number


async def test_invalid_status(db_session, sample_run):
    async with rejected(db_session, "23514", "ck_runs_status"):
        await db_session.execute(
            text("UPDATE runs SET status='invalid' WHERE id=:id"), {"id": sample_run.id}
        )


async def test_finish_before_start(db_session, sample_run):
    async with rejected(db_session, "23514", "ck_runs_finished_after_started"):
        sample_run.finished_at = sample_run.started_at - timedelta(seconds=1)


async def test_event_runs(db_session, sample_run):
    db_session.expunge_all()
    event = await db_session.scalar(
        select(Event).options(selectinload(Event.runs).selectinload(Run.event))
    )
    assert [r.id for r in event.runs] == [sample_run.id]
    assert event.runs[0].event is event


async def test_missing_event(db_session, sample_run):
    async with rejected(db_session, "23503"):
        sample_run.event_id = uuid4()
