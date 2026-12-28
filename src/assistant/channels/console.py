"""Local, single-owner console adapter."""

import asyncio
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.runtime.events import enqueue_event
from assistant.services.policy import SECRET
from assistant.storage.models import Channel, Owner


class ConsoleUnavailable(Exception):
    """Local ownership is ambiguous or disabled."""


async def submit(
    session: AsyncSession,
    message: str,
    message_id: UUID,
    *,
    mode: str = "echo",
    timezone: str = "Asia/Kolkata",
) -> UUID:
    """Resolve the local identity and enqueue a message in one transaction."""
    if not message.strip():
        raise ValueError("Empty message")

    if SECRET.search(message):
        raise ConsoleUnavailable("Sensitive input rejected. Use local setup.")

    # Serialize first-use setup, including when two terminals start together.
    await session.execute(text("SELECT pg_advisory_xact_lock(817001)"))
    channel = await session.scalar(
        select(Channel).where(Channel.channel_type == "cli", Channel.external_id == "local")
    )
    owner: Owner | None
    if channel is None:
        owners = (await session.scalars(select(Owner).limit(2))).all()
        if len(owners) > 1:
            raise ConsoleUnavailable("Multiple owners found. Bind the local channel first.")
        owner = owners[0] if owners else Owner(name="Local owner", timezone=timezone)
        channel = Channel(owner=owner, channel_type="cli", external_id="local")
        session.add(channel)
        await session.flush()
    else:
        owner = await session.get(Owner, channel.owner_id)

    if not channel.is_active or owner is None or not owner.is_active:
        raise ConsoleUnavailable("Local owner or console channel is disabled.")

    event, created = await enqueue_event(
        session,
        owner_id=owner.id,
        channel_id=channel.id,
        event_type="chat_message" if mode != "echo" else "user_message",
        source="cli",
        payload={"text": message, "mode": mode} if mode != "echo" else {"text": message},
        deduplication_key=f"cli:local:{message_id}",
    )
    if not created and (
        event.owner_id != owner.id
        or event.channel_id != channel.id
        or event.payload.get("text") != message
        or event.payload.get("mode", "echo") != mode
    ):
        raise ValueError("Message ID already used for another request")
    return event.id


async def write_reply(message: str) -> None:
    # Keep terminal control characters from acting as commands on the display.
    safe = "".join(c if c.isprintable() or c in "\n\t" else "�" for c in message)
    await asyncio.to_thread(print, f"Assistant: {safe}", flush=True)
