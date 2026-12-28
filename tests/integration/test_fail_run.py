from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from assistant.runtime.events import claim_next_event, enqueue_event
from assistant.runtime.runs import create_run, fail_run
from assistant.storage.enums import EventStatus, RunStatus
from assistant.storage.models import Event, Run


async def start(session):
    event = await claim_next_event(session, worker_id="A", lease_seconds=60)
    run = await create_run(session, event=event, run_type="echo")
    return event, run


async def fail(session, run, **options):
    args = dict(worker_id="A", max_retries=3, error_message="temporary outage")
    args.update(options)
    return await fail_run(session, event_id=run.event_id, run_id=run.id, **args)


async def test_retry_limit_and_history(db_session, sample_event):
    for attempt, delay in enumerate([5, 10, 20, None], start=1):
        event, run = await start(db_session)
        assert run.attempt_number == attempt
        assert await fail(db_session, run) is run
        await db_session.refresh(event)
        await db_session.refresh(run)
        assert event.attempts == attempt
        assert event.claimed_by is event.lease_expires_at is None
        assert run.status is RunStatus.FAILED
        assert run.started_at <= run.finished_at
        assert run.error_message == "temporary outage"
        assert run.result is None
        if delay is None:
            assert event.status is EventStatus.FAILED
        else:
            assert event.status is EventStatus.RETRY_SCHEDULED
            assert delay * 0.8 <= (event.available_at - run.finished_at).total_seconds() <= delay
            # Advance eligibility without sleeping or changing the server clock.
            assert await claim_next_event(db_session, worker_id="B", lease_seconds=60) is None
            event.available_at = await db_session.scalar(select(func.now()))
            await db_session.flush()
    assert await claim_next_event(db_session, worker_id="B", lease_seconds=60) is None
    history = await db_session.execute(
        select(Run.attempt_number, Run.status)
        .where(Run.event_id == sample_event.id)
        .order_by(Run.attempt_number)
    )
    assert history.all() == [(i, RunStatus.FAILED) for i in range(1, 5)]


@pytest.mark.parametrize("options", [{"retryable": False}, {"max_retries": 0}])
async def test_terminal_failure(db_session, sample_event, options):
    event, run = await start(db_session)
    await fail(db_session, run, **options)
    await db_session.refresh(event)
    await db_session.refresh(run)
    assert run.status is RunStatus.FAILED
    assert event.status is EventStatus.FAILED
    assert event.claimed_by is event.lease_expires_at is None
    assert event.attempts == 1


@pytest.mark.parametrize("case", ["negative-limit", "wrong-worker", "expired", "stale"])
async def test_invalid_failure_preserves_state(db_session, sample_event, case):
    event, run = await start(db_session)
    options = {}
    if case == "negative-limit":
        options["max_retries"] = -1
    elif case == "wrong-worker":
        options["worker_id"] = "B"
    elif case == "expired":
        event.lease_expires_at = event.available_at - timedelta(seconds=1)
    else:
        event.attempts += 1
    await db_session.flush()
    lease = event.lease_expires_at
    with pytest.raises(ValueError):
        await fail(db_session, run, **options)
    await db_session.flush()
    await db_session.refresh(event)
    await db_session.refresh(run)
    assert event.status is EventStatus.PROCESSING
    assert event.claimed_by == "A" and event.lease_expires_at == lease
    assert run.status is RunStatus.RUNNING
    assert run.error_message is run.finished_at is None


@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
async def test_failure_transaction_visibility(committed_owner, commit):
    sessions, owner_id = committed_owner
    async with sessions.begin() as seed:
        event, _ = await enqueue_event(
            seed,
            owner_id=owner_id,
            channel_id=None,
            event_type="timer_fired",
            source="scheduler",
            payload={},
            deduplication_key=str(uuid4()),
        )
    async with sessions.begin() as worker:
        _, run = await start(worker)

    query = (
        select(Event.status, Run.status, Event.claimed_by, Run.error_message)
        .join(Run, Run.event_id == Event.id)
        .where(Event.id == event.id, Run.id == run.id)
    )
    before = (EventStatus.PROCESSING, RunStatus.RUNNING, "A", None)
    after = (EventStatus.RETRY_SCHEDULED, RunStatus.FAILED, None, "temporary outage")
    async with sessions() as writer:
        await fail(writer, run)
        # Direct connection reads cannot trigger an implicit ORM flush.
        connection = await writer.connection()
        assert (await connection.execute(query)).one() == after
        async with sessions() as reader:
            assert (await reader.execute(query)).one() == before
        if commit:
            await writer.commit()
        else:
            await writer.rollback()
    async with sessions() as reader:
        assert (await reader.execute(query)).one() == (after if commit else before)
