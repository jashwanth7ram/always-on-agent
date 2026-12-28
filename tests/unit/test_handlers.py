import pytest

from assistant.runtime.handlers.registry import get_handler


async def test_route_message():
    entry = get_handler("user_message")
    assert entry.run_type == "echo"
    assert await entry.handler({"text": "Hi"}) == {"text": "Echo: Hi"}


def test_unknown_event_does_not_fall_back_to_echo():
    assert get_handler("unregistered") is None


@pytest.mark.parametrize("payload", [{}, {"text": 1}, {"text": "  "}])
async def test_invalid_message(payload):
    with pytest.raises(ValueError):
        await get_handler("user_message").handler(payload)
