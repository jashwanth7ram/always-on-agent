from typing import Any


async def echo_handler(payload: dict[str, Any]) -> dict[str, Any]:
    """Exercise the message pipeline locally without a model request."""
    message = payload.get("text")
    if not isinstance(message, str) or not message.strip():
        raise ValueError("Invalid message payload")
    return {"text": f"Echo: {message}"}
