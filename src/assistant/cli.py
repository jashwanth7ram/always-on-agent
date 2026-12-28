"""Run the local assistant with python -m assistant.cli."""

import asyncio
import os
import stat
import sys
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from assistant.channels.console import ConsoleUnavailable, submit
from assistant.core.config import get_settings
from assistant.core.logging import configure_logging
from assistant.runtime.lifecycle import stop_workers
from assistant.runtime.worker import run_workers
from assistant.storage.database import AsyncSessionLocal, engine
from assistant.storage.enums import EventStatus, OutboxStatus
from assistant.storage.models import Event, Outbox, Run


async def queue_message(message: str) -> UUID:
    # Reuse the same key even if PostgreSQL committed but the connection dropped.
    message_id = uuid4()
    attempt = 0
    while True:
        try:
            async with AsyncSessionLocal.begin() as session:
                event_id = await submit(
                    session,
                    message,
                    message_id,
                    mode=get_settings().chat_mode,
                    timezone=get_settings().timezone,
                )
            return event_id
        except (DBAPIError, OSError, TimeoutError):
            if attempt == 2:
                raise
            attempt += 1
            await asyncio.sleep(0.5 * attempt)


async def wait_for_reply(event_id: UUID) -> None:
    """Wait for the outbox worker to print. Never print the reply a second time."""
    query = (
        select(Event.status, Outbox.status, Run.result)
        .outerjoin(Run, Run.event_id == Event.id)
        .outerjoin(Outbox, Outbox.run_id == Run.id)
        .order_by(Run.attempt_number.desc())
        .limit(1)
    )
    async with asyncio.timeout(130):
        while True:
            async with AsyncSessionLocal() as session:
                event, delivery, result = (
                    await session.execute(query.where(Event.id == event_id))
                ).one()
            if result and "batched_into" in result:
                event_id = UUID(result["batched_into"])
                continue
            if delivery == OutboxStatus.SENT:
                return
            if delivery in (OutboxStatus.UNKNOWN, OutboxStatus.FAILED):
                print(f"Delivery {delivery.value} for {event_id}. Check before resending.")
                return
            if event in (EventStatus.FAILED, EventStatus.CANCELLED):
                print(f"Event {event_id} ended as {event.value}.")
                return
            await asyncio.sleep(0.15)


async def confirm(event_id: UUID) -> None:
    try:
        await wait_for_reply(event_id)
    except (SQLAlchemyError, OSError, TimeoutError):
        print(f"Saved {event_id}. Delivery still unconfirmed.", file=sys.stderr)


async def chat() -> None:
    # On macOS, an async pipe lets Ctrl+C interrupt an idle terminal cleanly.
    interactive = sys.stdin.isatty()
    transport = None
    if stat.S_ISREG(os.fstat(sys.stdin.fileno()).st_mode):
        reader = None
    else:
        reader = asyncio.StreamReader(limit=1024 * 1024)
        transport, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader),
            os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0),
        )
    pending: set[asyncio.Task[None]] = set()
    try:
        while True:
            if interactive:
                print("You: ", end="", flush=True)
            raw = await reader.readline() if reader else sys.stdin.buffer.readline()
            if not raw:
                break
            message = raw.decode("utf-8", errors="replace").strip()
            if message == "/exit":
                break
            if not message:
                continue
            try:
                event_id = await queue_message(message)
            except ConsoleUnavailable as exc:
                print(exc, file=sys.stderr)
                break
            except (SQLAlchemyError, OSError, TimeoutError):
                print(
                    "Could not confirm submission. Check PostgreSQL and migrations.",
                    file=sys.stderr,
                )
                continue
            if interactive and get_settings().chat_mode != "echo":
                # Keep reading while the graph works so the owner can steer it.
                pending.add(asyncio.create_task(confirm(event_id)))
                for task in tuple(pending):
                    if task.done():
                        pending.remove(task)
                        task.result()
            else:
                await confirm(event_id)
        await asyncio.gather(*pending)
    finally:
        for task in pending:
            task.cancel()
        if transport:
            transport.close()


async def control(args: list[str]) -> None:
    """One-shot messages run locally. Inbox and watch never claim queued work."""
    command, *parts = args
    if command in {"inbox", "watch"}:
        from assistant.channels.console import write_reply
        from assistant.storage.models import Channel

        seen = set[UUID]()
        while True:
            async with AsyncSessionLocal() as db:
                rows = list(
                    await db.scalars(
                        select(Outbox)
                        .join(Channel)
                        .where(Channel.channel_type == "cli", Channel.external_id == "local")
                        .order_by(Outbox.created_at.desc())
                        .limit(20)
                    )
                )
                for row in reversed(rows):
                    if row.id not in seen:
                        await write_reply(f"[{row.status.value}] {row.payload.get('text', '')}")
                        seen.add(row.id)
            if command == "inbox":
                return
            await asyncio.sleep(1)
    if command == "say":
        message = " ".join(parts)
    elif command in {"timers", "jobs", "status", "approve", "deny", "pending", "usage"}:
        message = "/" + " ".join(args)
    else:
        raise SystemExit(
            "Use say, inbox, timers, approve, deny, watch, jobs, status, pending or usage."
        )
    if not message.strip():
        raise SystemExit("Provide message text.")
    await confirm(await queue_message(message))


async def main() -> None:
    configure_logging(get_settings().log_level)
    args = [value for value in sys.argv[1:] if value != "--sites"]
    if args and args[0] in {"watch", "inbox"}:
        try:
            await control(args)
        finally:
            await engine.dispose()
        return
    stop = asyncio.Event()
    from assistant.services.supervisor import supervise

    sites = asyncio.create_task(supervise(stop, get_settings())) if "--sites" in sys.argv else None
    workers = asyncio.create_task(run_workers(stop))
    console = asyncio.create_task(control(args) if args else chat())
    try:
        done, _ = await asyncio.wait({workers, console}, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        console.cancel()
        await asyncio.gather(console, return_exceptions=True)
        try:
            await stop_workers(stop, workers)
        finally:
            if sites:
                sites.cancel()
                await asyncio.gather(sites, return_exceptions=True)
            await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
