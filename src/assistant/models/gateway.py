import asyncio
import math
from collections.abc import Callable
from time import monotonic

import httpx2
from openai import APIError, APITimeoutError, AsyncOpenAI, RateLimitError
from openai.types.responses import Response, ResponseInputParam, ResponseTextConfigParam
from pydantic import ValidationError

from assistant.core.config import Settings
from assistant.models.contracts import GatewayError, ModelResult, Reply, Usage


def create_client(settings: Settings) -> AsyncOpenAI:
    """Use this client inside an async with block."""
    key = settings.openai_api_key
    if not key or not key.get_secret_value().strip():
        raise GatewayError("missing_api_key")
    return AsyncOpenAI(
        api_key=key.get_secret_value(),
        base_url="https://api.openai.com/v1",
        max_retries=0,
        timeout=settings.openai_timeout_seconds,
    )


def _usage(response: Response, started: float) -> Usage | None:
    counts = response.usage
    if counts is None:
        return None
    return Usage(
        response_id=response.id,
        model=response.model,
        input_tokens=counts.input_tokens,
        cached_input_tokens=counts.input_tokens_details.cached_tokens,
        output_tokens=counts.output_tokens,
        latency_ms=int((monotonic() - started) * 1000),
    )


def _finish(response: Response, started: float, structured: bool) -> ModelResult:
    # A failed or invalid reply can still cost money.
    usage = _usage(response, started)
    if response.status != "completed":
        raise GatewayError(
            "incomplete" if response.status == "incomplete" else "failed", usage=usage
        )
    if usage is None:
        raise GatewayError("missing_usage")
    for item in response.output:
        if item.type == "function_call":
            raise GatewayError("tool_disabled", usage=usage)
        if item.type == "message" and any(part.type == "refusal" for part in item.content):
            raise GatewayError("refusal", usage=usage)
    text = response.output_text
    if not text.strip():
        raise GatewayError("invalid_output", usage=usage)
    if structured:
        try:
            text = Reply.model_validate_json(text).answer
        except ValidationError:
            raise GatewayError("invalid_output", usage=usage) from None
    return ModelResult(text, usage)


def _retry_after(error: RateLimitError) -> float | None:
    try:
        seconds = float(error.response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


class OpenAIGateway:
    def __init__(self, client: AsyncOpenAI, settings: Settings):
        # The budget layer must approve every retry.
        self.client = client.with_options(max_retries=0)
        self.model = settings.openai_model
        self.timeout = settings.openai_timeout_seconds

    async def generate(
        self,
        messages: ResponseInputParam,
        *,
        max_output_tokens: int,
        structured: bool = False,
        on_delta: Callable[[str], None] | None = None,
    ) -> ModelResult:
        """Make one request using the caller's local conversation history."""
        if not messages or max_output_tokens < 16:
            raise ValueError("Provide messages and at least 16 output tokens")
        text: ResponseTextConfigParam = {}
        if structured:
            text["format"] = {
                "type": "json_schema",
                "name": "reply",
                "strict": True,
                "schema": Reply.model_json_schema(),
            }

        started = monotonic()
        try:
            async with asyncio.timeout(self.timeout):
                stream = await self.client.responses.create(
                    model=self.model,
                    input=messages,
                    store=False,
                    stream=True,
                    max_output_tokens=max_output_tokens,
                    text=text,
                )
                async with stream:
                    async for event in stream:
                        if event.type == "response.output_text.delta":
                            # Never display partial JSON before validation.
                            if on_delta and not structured:
                                on_delta(event.delta)
                        elif event.type in (
                            "response.completed",
                            "response.failed",
                            "response.incomplete",
                        ):
                            return _finish(event.response, started, structured)
                        elif event.type == "error":
                            raise GatewayError("provider_error")
        except RateLimitError as error:
            raise GatewayError("rate_limited", retry_after=_retry_after(error)) from None
        except (APITimeoutError, httpx2.TimeoutException, TimeoutError):
            raise GatewayError("timeout") from None
        except (APIError, httpx2.HTTPError):
            raise GatewayError("provider_error") from None
        except (ValueError, AttributeError, TypeError):
            raise GatewayError("invalid_response") from None
        raise GatewayError("interrupted_stream")
