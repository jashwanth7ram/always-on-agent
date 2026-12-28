"""The graph decides when to call the model again. Tools stay disabled on Day 2."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from assistant.budget.ledger import MAX_STEPS


class Turn(TypedDict):
    event_id: str
    steps: int
    reply: str
    done: bool


async def run_turn(
    saver: BaseCheckpointSaver[Any],
    thread: str,
    event_id: str,
    infer: Callable[[], Awaitable[str]],
    steer: Callable[[], Awaitable[bool]],
    seconds: float,
) -> str:
    async def respond(state: Turn) -> dict[str, object]:
        if state["steps"] >= MAX_STEPS:
            return {"reply": "Task step limit reached.", "done": True}
        return {"reply": await infer(), "steps": state["steps"] + 1}

    async def review(state: Turn) -> dict[str, bool]:
        return {"done": state["done"] or not await steer()}

    builder = StateGraph(Turn)
    builder.add_node("respond", respond)
    builder.add_node("review", review)
    builder.add_edge(START, "respond")
    builder.add_edge("respond", "review")
    builder.add_conditional_edges("review", lambda state: END if state["done"] else "respond")
    graph = builder.compile(checkpointer=saver)
    config: RunnableConfig = {"configurable": {"thread_id": thread}}
    initial: Turn | None = {"event_id": event_id, "steps": 0, "reply": "", "done": False}
    async with asyncio.timeout(seconds):
        saved = await graph.aget_state(config)
        if saved.values.get("event_id") == event_id:
            if saved.values.get("done"):
                return str(saved.values["reply"])
            # Resume at the next saved node after a worker restart.
            initial = None
        result = await graph.ainvoke(initial, config, durability="sync")
        return str(result["reply"])
