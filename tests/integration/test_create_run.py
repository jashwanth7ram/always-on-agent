import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from assistant.runtime.events import claim_next_event, enqueue_event
from assistant.runtime.runs import create_run
from assistant.storage.enums import EventStatus, RunStatus
from assistant.storage.models import Event, Run
from tests.integration.checks import rejected


async def claim(session):
    return await claim_next_event(session, worker_id="worker-a", lease_seconds=60)


@pytest.mark.parametrize("kind", ["echo", "main_agent", "specialist", "dream", "maintenance"])
async def test_create_running_attempt(db_session, sample_event, kind):
    event = await claim(db_session)
    run = await create_run(db_session, event=event, run_type=kind)
    assert run.id is not None
    assert run.event_id == sample_event.id
    assert run.attempt_number == event.attempts == 1
    assert run.run_type == kind
    assert run.status is RunStatus.RUNNING
    assert run.started_at.tzinfo is not None
    assert run.finished_at is run.result is run.error_message is None
    # Bypass ORM autoflush to confirm create_run already issued the INSERT.
    connection = await db_session.connection()
    assert await connection.scalar(select(Run.id).where(Run.event_id == event.id)) == run.id


@pytest.mark.parametrize("status", [s for s in EventStatus if s != EventStatus.PROCESSING])
async def test_requires_processing(db_session, sample_event, status):
    sample_event.status = status
    sample_event.attempts = 1
    with pytest.raises(ValueError):
        await create_run(db_session, event=sample_event, run_type="echo")
    assert await db_session.scalar(select(Run.id)) is None


@pytest.mark.parametrize("number", [0, -1])
async def test_requires_positive_attempt(db_session, sample_event, number):
    sample_event.status = EventStatus.PROCESSING
    sample_event.attempts = number
    with pytest.raises(ValueError):
        await create_run(db_session, event=sample_event, run_type="echo")


async def test_invalid_run_type(db_session, sample_event):
    event = await claim(db_session)
    with pytest.raises(ValueError, match="Invalid run_type"):
        await create_run(db_session, event=event, run_type="unsupported")


async def test_duplicate_preserves_original(db_session, sample_event):
    event = await claim(db_session)
    original = await create_run(db_session, event=event, run_type="echo")
    async with rejected(db_session, "23505", "uq_runs_event_attempt"):
        await create_run(db_session, event=event, run_type="maintenance")
    assert (await db_session.scalars(select(Run.id))).one() == original.id


async def test_retry_preserves_previous_attempt(db_session, sample_event):
    event = await claim(db_session)
    first = await create_run(db_session, event=event, run_type="echo")
    first.status = RunStatus.FAILED
    first.finished_at = first.started_at
    event.status = EventStatus.RETRY_SCHEDULED
    event.claimed_by = event.lease_expires_at = None
    await db_session.flush()
    retry = await claim(db_session)
    second = await create_run(db_session, event=retry, run_type="echo")
    assert second.id != first.id
    rows = await db_session.execute(
        select(Run.attempt_number, Run.status).order_by(Run.attempt_number)
    )
    assert rows.all() == [(1, RunStatus.FAILED), (2, RunStatus.RUNNING)]


@pytest.mark.parametrize("outcome", ["commit", "rollback", "duplicate"])
async def test_claim_and_run_atomicity(committed_owner, outcome):
    sessions, owner_id = committed_owner
    async with sessions.begin() as seed:
        event, _ = await enqueue_event(
            seed,
            owner_id=owner_id,
            channel_id=None,
            event_type="timer_fired",
            source="scheduler",
            payload={},
            deduplication_key=f"timer:{owner_id}",
        )
        event_id = event.id

    async with sessions() as worker:
        claimed = await claim(worker)
        run = await create_run(worker, event=claimed, run_type="echo")
        run_id = run.id
        if outcome == "commit":
            await worker.commit()
        else:
            if outcome == "duplicate":
                with pytest.raises(IntegrityError) as failure:
                    await create_run(worker, event=claimed, run_type="echo")
                assert failure.value.orig.sqlstate == "23505"
            await worker.rollback()

    # A fresh session sees only durable changes from the worker transaction.
    async with sessions() as check:
        saved = await check.get(Event, event_id)
        ids = list(await check.scalars(select(Run.id).where(Run.event_id == event_id)))
        if outcome == "commit":
            assert ids == [run_id]
            assert saved.status is EventStatus.PROCESSING
            assert saved.claimed_by == "worker-a" and saved.attempts == 1
            assert saved.lease_expires_at is not None
        else:
            assert ids == []
            assert saved.status is EventStatus.PENDING
            assert saved.attempts == 0
            assert saved.claimed_by is saved.lease_expires_at is None
