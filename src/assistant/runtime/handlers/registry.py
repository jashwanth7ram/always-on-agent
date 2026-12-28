from dataclasses import dataclass

from .base import EventHandler
from .echo import echo_handler


@dataclass(frozen=True)
class HandlerRegistration:
    run_type: str
    handler: EventHandler


async def reminder(payload: dict[str, object]) -> dict[str, object]:
    return {"text": f"Reminder: {payload['text']}"}


HANDLERS = {
    "reminder": HandlerRegistration("maintenance", reminder),
    "user_message": HandlerRegistration(run_type="echo", handler=echo_handler),
}


def get_handler(event_type: str) -> HandlerRegistration | None:
    return HANDLERS.get(event_type)
