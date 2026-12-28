import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from assistant.budget.ledger import MAX_STEPS, Balance, cost
from assistant.graphs.main import run_turn
from assistant.runtime.sessions import trim
from assistant.storage.models import Message


def test_cached_price():
    assert cost(100, 1, 10) == Decimal("0.000119325")


@pytest.mark.parametrize(
    "amount,warning",
    [
        (9, ""),
        (10, "Monitor"),
        (15, "Monthly"),
        (16, "Nonessential"),
        (18, "Optional"),
        (19, "Paid"),
    ],
)
def test_thresholds_include_holds(amount, warning):
    account = Balance(Decimal(amount - 1), Decimal(1), Decimal(19), 1)
    assert account.warning().split(" ")[0] == warning


def test_trim_complete_exchanges():
    rows = [Message(content=word) for word in ["old", "old reply", "new", "new reply"]]
    assert trim(rows, 44) == rows[-2:]
    assert trim(rows, 43) == []


async def test_replay_completed_checkpoint_without_inference():
    saver = InMemorySaver()
    infer = AsyncMock(return_value="saved")
    for _ in range(2):
        assert (
            await run_turn(saver, "chat", "event", infer, AsyncMock(return_value=False), 5)
            == "saved"
        )
    infer.assert_awaited_once()


async def test_interrupted_review_resumes_without_repeating_model():
    saver = InMemorySaver()
    infer = AsyncMock(return_value="saved")
    with pytest.raises(RuntimeError):
        await run_turn(saver, "chat", "event", infer, AsyncMock(side_effect=RuntimeError), 5)
    assert (
        await run_turn(saver, "chat", "event", infer, AsyncMock(return_value=False), 5) == "saved"
    )
    infer.assert_awaited_once()


async def test_runaway_loop_stops():
    infer = AsyncMock(return_value="more")
    result = await run_turn(
        InMemorySaver(), "chat", "event", infer, AsyncMock(return_value=True), 5
    )
    assert "step limit" in result
    assert infer.await_count == MAX_STEPS


async def test_deadline():
    async def slow():
        await asyncio.sleep(10)

    with pytest.raises(TimeoutError):
        await run_turn(InMemorySaver(), "chat", "event", slow, AsyncMock(), 0.05)
