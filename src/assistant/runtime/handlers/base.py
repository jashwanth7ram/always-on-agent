from typing import Any, Protocol


class EventHandler(Protocol):
    """Accept an event payload and return a JSON-compatible result."""

    async def __call__(self, payload: dict[str, Any]) -> dict[str, Any]: ...
