from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.storage.enums import EventStatus, MessageRole, RunStatus, SessionEndReason
from assistant.storage.models import ChatSession, Conversation, Event, Message, Run


async def open_session(
    db: AsyncSession, owner: UUID, now: datetime, *, reset: bool = False
) -> ChatSession:
    conversation = await db.scalar(
        select(Conversation)
        .where(Conversation.owner_id == owner)
        .order_by(Conversation.created_at, Conversation.id)
        .limit(1)
    )
    if conversation is None:
        conversation = Conversation(owner_id=owner)
        db.add(conversation)
        await db.flush()
    current = await db.scalar(
        select(ChatSession)
        .where(ChatSession.conversation_id == conversation.id, ChatSession.ended_at.is_(None))
        .with_for_update()
    )
    if current:
        if not reset and now - current.last_active_at < timedelta(minutes=60):
            return current
        current.ended_at = now
        current.end_reason = SessionEndReason.MANUAL_RESET if reset else SessionEndReason.TIMEOUT
        await db.flush()
    fresh = ChatSession(conversation_id=conversation.id, last_active_at=now)
    db.add(fresh)
    await db.flush()
    return fresh


async def history(db: AsyncSession, chat: ChatSession, mode: str = "mock") -> list[Message]:
    # Never forward a local mock conversation when switching to live mode.
    source = select(Message).join(Event).where(Event.payload["mode"].astext == mode)
    recent = list(
        await db.scalars(
            source.where(Message.session_id == chat.id).order_by(Message.position.desc()).limit(40)
        )
    )
    previous = await db.scalar(
        select(ChatSession)
        .where(
            ChatSession.conversation_id == chat.conversation_id, ChatSession.ended_at.is_not(None)
        )
        .order_by(ChatSession.ended_at.desc())
        .limit(1)
    )
    if previous and previous.end_reason == SessionEndReason.TIMEOUT:
        recent.extend(
            await db.scalars(
                source.where(Message.session_id == previous.id)
                .order_by(Message.position.desc())
                .limit(6)
            )
        )
    return list(reversed(recent))


def trim(rows: list[Message], limit: int = 3000) -> list[Message]:
    # Count bytes conservatively and keep complete question/answer pairs.
    start = len(rows)
    while start >= 2:
        pair = rows[start - 2 : start]
        limit -= sum(len(m.content.encode()) + 16 for m in pair)
        if limit < 0:
            break
        start -= 2
    return rows[start:]


async def collect(db: AsyncSession, event: Event) -> bool:
    """Remember compatible queued messages for this turn, including late steering."""
    from assistant.services.commands import intent

    waiting = await db.scalars(
        select(Event)
        .where(
            Event.event_type == "chat_message",
            Event.status.in_([EventStatus.PENDING, EventStatus.RETRY_SCHEDULED]),
        )
        .order_by(Event.created_at, Event.id)
        .limit(8)
    )
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    ids: list[str] = []
    pieces = [event.payload["text"]]
    for other in waiting:
        text = other.payload.get("text")
        if (
            other.channel_id != event.channel_id
            or other.owner_id != event.owner_id
            or other.status != EventStatus.PENDING
            or not isinstance(text, str)
            or intent(text.strip())
            or other.available_at > now
            or other.payload.get("mode") != event.payload.get("mode")
        ):
            break
        if len("\n".join([*pieces, text]).encode()) > 3000:
            break
        pieces.append(text)
        ids.append(str(other.id))
    if ids == event.payload.get("batch_ids", []):
        return False
    event.payload = {**event.payload, "batch_ids": ids, "combined": "\n".join(pieces)}
    return True


async def save_exchange(db: AsyncSession, event: Event, chat_id: UUID, reply: str) -> None:
    chat = await db.get(ChatSession, chat_id, with_for_update=True)
    if chat is None or chat.ended_at:
        raise ValueError("Inactive session")
    position = (
        await db.scalar(select(func.max(Message.position)).where(Message.session_id == chat.id))
        or 0
    )
    prompt = event.payload.get("combined", event.payload["text"])
    for offset, (role, content) in enumerate(
        [(MessageRole.USER, prompt), (MessageRole.ASSISTANT, reply)], 1
    ):
        db.add(
            Message(
                session_id=chat.id,
                event_id=event.id,
                role=role,
                content=content,
                position=position + offset,
            )
        )
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    chat.last_active_at = now
    for key in event.payload.get("batch_ids", []):
        other = await db.get(Event, UUID(key), with_for_update=True)
        if other is None or other.status != EventStatus.PENDING or other.owner_id != event.owner_id:
            raise ValueError("Invalid batch member")
        other.status = EventStatus.COMPLETED
        other.attempts += 1
        db.add(
            Run(
                event_id=other.id,
                run_type="main_agent",
                attempt_number=other.attempts,
                status=RunStatus.COMPLETED,
                result={"batched_into": str(event.id)},
                started_at=now,
                finished_at=now,
            )
        )


async def notices(db: AsyncSession, owner: UUID) -> str:
    """Deliver background notices once, in the same transaction as the reply."""
    rows = await db.scalars(
        select(Event)
        .where(
            Event.event_type == "background_notice",
            Event.owner_id == owner,
            Event.status == EventStatus.PENDING,
            Event.available_at <= func.now(),
        )
        .order_by(Event.created_at)
        .limit(10)
        .with_for_update()
    )
    texts = []
    for row in rows:
        texts.append(f"Background: {str(row.payload.get('text', ''))[:500]}")
        row.status = EventStatus.COMPLETED
    return "\n".join(texts)
