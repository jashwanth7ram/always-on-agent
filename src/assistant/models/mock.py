"""Offline fixture for the restart and context demos."""

import re
from uuid import uuid4

from assistant.models.contracts import ModelResult, Usage


def simulate(history: list[str], prompt: str) -> ModelResult:
    answer = f"Mock: {prompt}"[:1024]
    if "what is my name" in prompt.lower():
        answer = "I don't know your name in this session."
        for line in reversed(history):
            match = re.search(r"\bmy name is ([\w'-]+)", line, re.I)
            if match:
                answer = f"Your name is {match[1]}."
                break
    elif prompt.lower().startswith("my name is "):
        answer = "Got it."
    return ModelResult(
        answer,
        Usage(
            response_id=f"mock_{uuid4()}",
            model="mock",
            input_tokens=sum(len(line.encode()) for line in [*history, prompt]),
            cached_input_tokens=0,
            output_tokens=len(answer),
            latency_ms=0,
        ),
    )
