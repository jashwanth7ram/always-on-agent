import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Request


@pytest.fixture
def runtime(monkeypatch, committed_owner):
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    from assistant.api import health, main
    from assistant.runtime import outbox_worker, worker

    for module in (worker, outbox_worker):
        monkeypatch.setattr(module, "AsyncSessionLocal", committed_owner[0])
    monkeypatch.setattr(main, "engine", AsyncMock())
    return main, health, worker


async def test_start_stop(runtime, db_session):
    main, health, _ = runtime
    async with asyncio.timeout(4):
        async with main.lifespan(main.app):
            task = main.app.state.worker_task
            request = Request({"type": "http", "app": main.app})
            assert (await health.readiness(request, db_session))["status"] == "ready"
        assert task.done() and not task.cancelled() and task.exception() is None
        main.engine.dispose.assert_awaited_once()
        with pytest.raises(HTTPException) as err:
            await health.readiness(request, db_session)
        assert err.value.status_code == 503


async def test_crash(runtime, monkeypatch, db_session):
    main, health, _ = runtime

    async def crash(stop):
        raise RuntimeError()

    monkeypatch.setattr(main, "run_workers", crash)
    async with main.lifespan(main.app):
        await asyncio.wait({main.app.state.worker_task}, timeout=1)
        with pytest.raises(HTTPException) as err:
            await health.readiness(Request({"type": "http", "app": main.app}), db_session)
        assert err.value.status_code == 503


async def test_drain(runtime, monkeypatch):
    main, _, worker = runtime
    started = asyncio.Event()
    finished = []

    async def work(worker_id):
        started.set()
        await main.app.state.stop.wait()
        assert not main.engine.dispose.called
        finished.append(worker_id)
        return True

    monkeypatch.setattr(worker, "process_next_event", work)
    monkeypatch.setattr(worker.settings, "worker_concurrency", 1)
    async with main.lifespan(main.app):
        await asyncio.wait_for(started.wait(), 2)
    assert len(finished) == 1
    main.engine.dispose.assert_awaited_once()


async def test_overdue():
    from assistant.runtime.lifecycle import stop_workers

    task = asyncio.create_task(asyncio.sleep(60))
    await stop_workers(asyncio.Event(), task, grace=0.01)
    assert task.cancelled()
