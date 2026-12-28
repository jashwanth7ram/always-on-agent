import asyncio
import logging
from typing import Any, TypedDict
from uuid import UUID

import httpx2

from assistant.channels.console import write_reply
from assistant.channels.telegram import Bot, NotSent
from assistant.core.config import get_settings
from assistant.core.logging import LogEvent
from assistant.runtime.lifecycle import pause
from assistant.runtime.outbox import (
    claim_next_outbox_message,
    fail_outbox_message,
    mark_outbox_sent,
    mark_outbox_unknown,
)
from assistant.storage.database import AsyncSessionLocal
from assistant.storage.models import Channel

logger = logging.getLogger(__name__)

settings = get_settings()


class DeliveryClaim(TypedDict):
    message_id: UUID
    worker_id: str
    attempt_number: int


class DeliveryRejected(Exception):
    """The destination or payload is invalid."""


class RetryableDeliveryError(Exception):
    """The sender confirmed nothing was delivered."""


async def deliver(
    channel: Channel | None,
    payload: dict[str, Any],
) -> None:

    if channel is None or not channel.is_active:
        raise DeliveryRejected("Inactive or missing channel")

    if channel.channel_type not in {"cli", "telegram"}:
        raise DeliveryRejected("Unsupported channel")

    text = payload.get("text") if isinstance(payload, dict) else None

    if not isinstance(text, str) or not text.strip():
        raise DeliveryRejected("Invalid reply")

    if channel.channel_type == "telegram":
        if not settings.telegram_token or channel.external_id != str(settings.telegram_owner_id):
            raise DeliveryRejected("Unpaired destination")
        try:
            async with httpx2.AsyncClient(timeout=12) as client:
                await Bot(settings, client).send(text)
        except NotSent:
            raise RetryableDeliveryError("Telegram rejected delivery") from None

        return
    await write_reply(text)


async def process_next_outbox_message(
    worker_id: str,
) -> bool:

    # Transaction 1: Claim the outgoing message.
    async with AsyncSessionLocal.begin() as session:
        message = await claim_next_outbox_message(
            session,
            worker_id=worker_id,
            lease_seconds=settings.worker_lease_seconds,
        )

        if message is None:
            return False

        channel = await session.get(
            Channel,
            message.channel_id,
        )

        payload = message.payload

        claim = DeliveryClaim(
            message_id=message.id,
            worker_id=worker_id,
            attempt_number=message.attempts,
        )

    context = {"message_id": message.id, "worker_id": worker_id, "attempt": message.attempts}
    # Deliver outside the database transaction.
    try:
        async with asyncio.timeout(settings.worker_lease_seconds / 2):
            await deliver(channel, payload)

    # Case 1: Confirmed delivery failure.
    except (
        DeliveryRejected,
        RetryableDeliveryError,
    ) as exc:
        async with AsyncSessionLocal.begin() as session:
            await fail_outbox_message(
                session,
                **claim,
                max_retries=settings.worker_max_retries,
                retryable=isinstance(
                    exc,
                    RetryableDeliveryError,
                ),
            )

        logger.warning(LogEvent.REJECTED, extra={**context, "error_type": type(exc)})

    # Case 2: Uncertain delivery outcome.
    except Exception as exc:
        logger.warning(LogEvent.UNCERTAIN, extra={**context, "error_type": type(exc)})

        async with AsyncSessionLocal.begin() as session:
            await mark_outbox_unknown(
                session,
                **claim,
            )

    # Case 3: Successful delivery.
    else:
        async with AsyncSessionLocal.begin() as session:
            await mark_outbox_sent(
                session,
                **claim,
            )

        logger.info(LogEvent.SENT, extra=context)

    return True


async def outbox_worker_loop(worker_id: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            if not await process_next_outbox_message(worker_id):
                await pause(stop, settings.worker_poll_interval)
        except Exception as exc:
            logger.error(
                LogEvent.DELIVERY_ERROR, extra={"worker_id": worker_id, "error_type": type(exc)}
            )
            await pause(stop, 5)
