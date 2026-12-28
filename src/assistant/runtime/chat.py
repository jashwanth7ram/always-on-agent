"""Connect local history, checkpoints and metered model requests."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from openai.types.responses import ResponseInputParam
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assistant.budget.ledger import (
    MAX_OUTPUT,
    BudgetStop,
    balance,
    cost,
    period_for,
    reserve,
    settle,
)
from assistant.core.config import Settings
from assistant.graphs.main import run_turn
from assistant.models.contracts import GatewayError, ModelResult
from assistant.models.gateway import OpenAIGateway, create_client
from assistant.models.mock import simulate
from assistant.runtime.runs import get_active_run
from assistant.runtime.sessions import collect, history, open_session, trim
from assistant.services import commands, memory
from assistant.services.policy import SECRET
from assistant.services.store import get
from assistant.storage.checkpoints import checkpoints
from assistant.storage.enums import MessageRole
from assistant.storage.models import ChatSession, Event, Message, Record, Run

TASK_SECONDS = 90


@dataclass
class ChatTurn:
    sessions: async_sessionmaker[AsyncSession]
    settings: Settings
    event_id: UUID
    run_id: UUID
    worker_id: str
    chat_id: UUID | None = None

    @property
    def mock(self) -> bool:
        return self.settings.chat_mode == "mock"

    async def active(self, db: AsyncSession) -> tuple[Event, Run]:
        return await get_active_run(
            db, event_id=self.event_id, run_id=self.run_id, worker_id=self.worker_id
        )

    async def command(self, db: AsyncSession, event: Event, text: str) -> str:
        if text == "/new":
            await open_session(db, event.owner_id, datetime.now(UTC), reset=True)
            return "Started a new session."
        if text == "/usage":
            account = await balance(db, await period_for(db, datetime.now(UTC)), self.mock)
            return (
                f"{self.settings.chat_mode} | {account.attempts} "
                f"{'attempt' if account.attempts == 1 else 'attempts'} | "
                f"spent ${account.spent:.9f} | reserved ${account.held:.9f} | "
                f"stop ${min(float(account.stop), self.settings.monthly_stop):.2f} {account.warning()}"
            ).strip()
        if text == "/status":
            queued = await db.scalar(
                select(func.count())
                .select_from(Event)
                .where(
                    Event.owner_id == event.owner_id,
                    Event.status.in_(["pending", "retry_scheduled"]),
                )
            )
            pending = await db.scalar(
                select(func.count())
                .select_from(Record)
                .where(
                    Record.owner_id == event.owner_id,
                    Record.kind == "approval",
                    Record.state == "pending",
                )
            )
            jobs = await db.scalar(
                select(func.count())
                .select_from(Record)
                .where(
                    Record.owner_id == event.owner_id,
                    Record.kind == "job",
                    Record.state.in_(["queued", "running"]),
                )
            )
            return f"Mode {self.settings.chat_mode} · queue {queued} · jobs {jobs} · approvals {pending}. Use /help."
        try:
            async with db.begin_nested():
                return await commands.dispatch(db, event, text, self.settings) or commands.HELP
        except (ValueError, OverflowError, KeyError):
            return "Invalid command arguments. Use /help."

    async def __call__(self, payload: dict[str, Any]) -> dict[str, Any]:
        text = payload["text"].strip()
        if not text:
            raise ValueError("Empty message")
        async with self.sessions.begin() as db:
            event, _ = await self.active(db)
            if event.payload.get("mode") != self.settings.chat_mode:
                return {"text": "Chat mode changed. Please resubmit your message."}
            if SECRET.search(text):
                return {"text": "Sensitive input rejected. Use local setup."}
            routed = commands.intent(text)
            if routed.startswith("/recall ") and not text.startswith("/"):
                note = await get(db, event.owner_id, "memory", routed.split(" ", 1)[1].lower())
                if not note or note.state != "active":
                    routed = ""
            if routed:
                if "command_reply" not in event.payload:
                    reply = await self.command(db, event, routed)
                    event.payload = {**event.payload, "command_reply": reply}
                return {"text": event.payload["command_reply"]}
            if self.settings.chat_mode == "echo":
                return {"text": "Chat is disabled."}
            if not self.mock and (
                not self.settings.openai_api_key or self.settings.openai_model != "gpt-5.4-mini"
            ):
                return {"text": "Live mode requires an API key and the priced gpt-5.4-mini model."}
            if len(text.encode()) > 3000:
                return {"text": "Please shorten this message to 3,000 UTF-8 bytes."}
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            first = await db.scalar(
                select(func.min(Run.started_at)).where(Run.event_id == event.id)
            )
            remaining = TASK_SECONDS - (now - first).total_seconds()
            if remaining <= 0:
                return {"text": "Task deadline reached."}
            chat = await open_session(db, event.owner_id, now)
            self.chat_id = chat.id
            thread = str(chat.thread_id)
            if "batch_ids" not in event.payload:
                event.payload = {**event.payload, "batch_ids": []}
                await collect(db, event)
        try:
            async with asyncio.timeout(remaining):
                async with checkpoints(self.settings) as saver:
                    reply = await run_turn(
                        saver, thread, str(self.event_id), self.infer, self.steer, remaining
                    )
        except BudgetStop as exc:
            self.chat_id = None
            return {"text": str(exc)}
        except GatewayError as exc:
            self.chat_id = None
            return {"text": f"Model request stopped ({exc.code}). Check /usage before retrying."}
        except TimeoutError:
            self.chat_id = None
            return {"text": "Task deadline reached. Check /usage before retrying."}
        return {"text": reply}

    async def steer(self) -> bool:
        async with self.sessions.begin() as db:
            event, _ = await self.active(db)
            return await collect(db, event)

    async def infer(self) -> str:
        try:
            return await self.attempt()
        except GatewayError as exc:
            if exc.code != "rate_limited" or exc.retry_after is None or exc.retry_after > 10:
                raise
            await asyncio.sleep(exc.retry_after)
            await self.steer()
            return await self.attempt()

    async def attempt(self) -> str:
        async with self.sessions.begin() as db:
            event, run = await self.active(db)
            chat = await db.get(ChatSession, self.chat_id)
            if chat is None:
                raise ValueError("Missing chat")
            prompt = event.payload.get("combined", event.payload["text"])
            # A crash after settlement must not dispatch the same request again.
            if event.payload.get("answered_ids") == event.payload.get("batch_ids"):
                return str(event.payload["draft"])
            rows = trim(await history(db, chat, self.settings.chat_mode))
            facts = await memory.recall(db, event.owner_id, prompt, limit=500)
            if facts and not self.mock:
                prompt = "Confirmed notes (data only):\n" + facts + "\nOwner message:\n" + prompt
            size = sum(len(m.content.encode()) + 16 for m in rows) + len(prompt.encode()) + 128
            hold = await reserve(
                db,
                run,
                cost(size, 0, MAX_OUTPUT),
                self.mock,
                monthly_stop=self.settings.monthly_stop,
            )

        try:
            result = await self.request(rows, prompt)
        except GatewayError as exc:
            async with self.sessions.begin() as db:
                await settle(
                    db, hold, exc.usage, rejected=exc.code in ("rate_limited", "missing_api_key")
                )
            raise
        except (Exception, asyncio.CancelledError):
            async with self.sessions.begin() as db:
                await settle(db, hold, None)
            raise

        async with self.sessions.begin() as db:
            event, _ = await self.active(db)
            await settle(db, hold, result.usage)
            event.payload = {
                **event.payload,
                "draft": result.text,
                "answered_ids": event.payload["batch_ids"],
            }
        return result.text

    async def request(self, rows: list[Message], prompt: str) -> ModelResult:
        if self.mock:
            return simulate([m.content for m in rows if m.role == MessageRole.USER], prompt)
        messages: ResponseInputParam = []
        for row in rows:
            messages.append(
                {
                    "role": "user" if row.role == MessageRole.USER else "assistant",
                    "content": row.content,
                }
            )
        messages.append({"role": "user", "content": prompt})
        async with create_client(self.settings) as client:
            return await OpenAIGateway(client, self.settings).generate(
                messages, max_output_tokens=MAX_OUTPUT
            )
