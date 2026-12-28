import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from assistant.storage.enums import MessageRole, SessionEndReason
from assistant.storage.models import ChatSession, Conversation, Message
from tests.integration.checks import rejected


@pytest.fixture
async def chat(db_session, sample_owner):
    session = ChatSession(conversation=Conversation(owner=sample_owner))
    db_session.add(session)
    await db_session.flush()
    return session


async def test_one_open_session(db_session, chat):
    async with rejected(db_session, "23505", "uq_sessions_one_open"):
        db_session.add(ChatSession(conversation_id=chat.conversation_id))


@pytest.mark.parametrize("reason", list(SessionEndReason))
async def test_new_thread_after_close(db_session, chat, reason):
    chat.ended_at = chat.last_active_at
    chat.end_reason = reason
    await db_session.flush()
    fresh = ChatSession(conversation_id=chat.conversation_id)
    db_session.add(fresh)
    await db_session.flush()
    assert fresh.thread_id != chat.thread_id
    assert fresh.ended_at is None and fresh.end_reason is None


async def test_closing_requires_reason(db_session, chat):
    async with rejected(db_session, "23514", "ck_sessions_end_pair"):
        chat.ended_at = chat.last_active_at


async def test_read_exchange_in_order(db_session, chat, sample_event):
    db_session.add_all(
        [
            Message(
                session=chat,
                event=sample_event,
                role=MessageRole.ASSISTANT,
                content="Hi!",
                position=2,
            ),
            Message(
                session=chat, event=sample_event, role=MessageRole.USER, content="Hello", position=1
            ),
        ]
    )
    await db_session.flush()
    db_session.expunge_all()
    saved = await db_session.scalar(
        select(ChatSession)
        .where(ChatSession.id == chat.id)
        .options(selectinload(ChatSession.messages))
    )
    assert [message.content for message in saved.messages] == ["Hello", "Hi!"]


@pytest.mark.parametrize("role", list(MessageRole))
async def test_retry_cannot_duplicate_message(db_session, chat, sample_event, role):
    fields = dict(session_id=chat.id, event_id=sample_event.id, role=role, content="Hello")
    db_session.add(Message(**fields, position=1))
    await db_session.flush()
    async with rejected(db_session, "23505", "uq_messages_event_role"):
        db_session.add(Message(**fields, position=2))
