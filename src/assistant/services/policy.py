"""Only an authenticated owner can issue a command. Model replies are inert."""

import re
from datetime import timedelta
from typing import Any, Literal, TypedDict
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.services.store import change, create, get, now
from assistant.storage.models import Record

NAME = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,59}"
SECRET = re.compile(
    r"(?i)(?:sk-[a-z0-9_-]{12,}|-----BEGIN .*PRIVATE KEY|(?:api[_-]?key|password|token|secret)\s*[:=]|gh[pors]_[a-z0-9]{12,}|\d{7,}:[\w-]{25,})"
)


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    tool: Literal[
        "read", "write", "replace", "simulate", "research", "check", "upgrade", "mcp", "skill"
    ]
    target: str = Field(pattern=f"^{NAME}$")
    content: str = Field(default="", max_length=2000)
    revision: int = Field(default=0, ge=0)


def permission(action: Action, role: str) -> Literal["allow", "ask", "deny"]:
    if (
        SECRET.search(action.content)
        or ".." in action.target
        or action.target.lower() in {"secrets", "credentials"}
    ):
        return "deny"
    if role == "research" and action.tool == "research":
        return "allow"
    if role == "coder" and action.tool in {"read", "check", "skill"}:
        return "allow"
    if role != "owner":
        return "deny"
    if action.tool in {"replace", "simulate", "upgrade", "mcp"}:
        return "ask"
    return "allow"


class Review(TypedDict):
    action: dict[str, Any]
    approved: bool


async def gate(saver: BaseCheckpointSaver[Any], row: Record, decision: bool | None) -> bool:
    """This node may replay. Keep all side effects outside it."""

    def pause(state: Review) -> dict[str, bool]:
        return {"approved": interrupt(state["action"]) is True}

    graph = StateGraph(Review)
    graph.add_node("approval", pause)
    graph.add_edge(START, "approval")
    graph.add_edge("approval", END)
    app = graph.compile(checkpointer=saver)
    config: RunnableConfig = {"configurable": {"thread_id": f"approval:{row.id}"}}
    previous = await app.aget_state(config)
    if previous.values and previous.values.get("action") != row.data["action"]:
        return False
    if not previous.values:
        await app.ainvoke(
            {"action": row.data["action"], "approved": False}, config, durability="sync"
        )
    if decision is None:
        return False
    if previous.values and not previous.next:
        return decision and previous.values.get("approved") is True
    result = await app.ainvoke(Command(resume=decision), config, durability="sync")
    return decision and result.get("approved") is True


async def propose(db: AsyncSession, owner: UUID, key: str, action: Action) -> Record:
    if permission(action, "owner") != "ask":
        raise ValueError("Not approvable")
    row = await create(
        db,
        owner,
        "approval",
        key,
        {"action": action.model_dump()},
        state="pending",
        due=now() + timedelta(minutes=5),
    )
    if row.data["action"] != action.model_dump():
        raise ValueError("Action changed")
    return row


async def apply(db: AsyncSession, owner: UUID, row: Record, action: Action, approved: bool) -> str:
    if row.owner_id != owner or row.kind != "approval" or row.state != "pending":
        return "No pending approval."
    if not row.due or row.due <= now():
        row.state = "expired"
        return "Approval expired."
    if not approved:
        row.state = "denied"
        return "Request denied."
    if action.model_dump() != row.data["action"] or permission(action, "owner") != "ask":
        row.state = "invalid"
        return "Action changed. No effect."
    if action.tool == "replace":
        file = await get(db, owner, "file", action.target, lock=True)
        if not file or file.revision != action.revision:
            row.state = "stale"
            return "File changed. Request a fresh approval."
        change(file, text=action.content)
    elif action.tool == "simulate":
        await create(db, owner, "simulated_delivery", row.key, action.model_dump())
    elif action.tool in {"upgrade", "mcp"}:
        row.state = "authorized"
        return "Authorized once. Awaiting execution."
    else:
        return "Denied."
    row.state = "executed"
    return f"Completed {action.tool} for {action.target}."
