import asyncio
import json

import httpx2
import pytest
from openai import AsyncOpenAI

from assistant.core.config import Settings
from assistant.models.contracts import GatewayError
from assistant.models.gateway import OpenAIGateway, create_client

HISTORY = [{"role": "user", "content": "Hello"}]


def settings(**kwargs):
    return Settings(_env_file=None, postgres_password="test", openai_api_key="fake", **kwargs)


def completed(text="Hello!", status="completed"):
    return {
        "type": f"response.{status}",
        "response": {
            "id": "resp_test",
            "model": "test-model",
            "status": status,
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": text}],
                }
            ],
            "usage": {
                "input_tokens": 100,
                "output_tokens": 12,
                "total_tokens": 112,
                "input_tokens_details": {"cached_tokens": 40},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
        },
    }


def delta(text):
    return {"type": "response.output_text.delta", "delta": text}


def stream(*events):
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return httpx2.Response(200, text=body, headers={"Content-Type": "text/event-stream"})


@pytest.fixture
async def call():
    # Run the real SDK against a fake HTTP endpoint.
    requests = []

    async def invoke(response, deadline=5, **options):
        async def handle(request):
            requests.append(request)
            if response is None:
                await asyncio.sleep(10)
            return response

        transport = httpx2.MockTransport(handle)
        async with AsyncOpenAI(
            api_key="fake",
            base_url="https://test.invalid/v1",
            http_client=httpx2.AsyncClient(transport=transport),
        ) as client:
            gateway = OpenAIGateway(client, settings(openai_timeout_seconds=deadline))
            return await gateway.generate(HISTORY, max_output_tokens=256, **options)

    return invoke, requests


async def test_stream_and_usage(call):
    invoke, requests = call
    chunks = []
    result = await invoke(stream(delta("Hel"), delta("lo!"), completed()), on_delta=chunks.append)
    assert chunks == ["Hel", "lo!"]
    assert result.text == "Hello!"
    assert result.usage.response_id == "resp_test"
    assert result.usage.input_tokens == 100
    assert result.usage.cached_input_tokens == 40
    assert result.usage.output_tokens == 12
    assert result.usage.latency_ms >= 0
    assert requests[0].url.path == "/v1/responses"
    body = json.loads(requests[0].content)
    assert body["store"] is False and body["stream"] is True
    assert body["input"] == HISTORY and body["max_output_tokens"] == 256


async def test_structured_reply(call):
    invoke, requests = call
    chunks = []
    result = await invoke(
        stream(delta("{"), completed('{"answer":"Hello"}')), structured=True, on_delta=chunks.append
    )
    assert chunks == []
    assert result.text == "Hello"
    schema = json.loads(requests[0].content)["text"]["format"]
    assert schema["strict"] is True
    assert schema["schema"]["additionalProperties"] is False


@pytest.mark.parametrize("text", ["private", '{"answer":" "}', '{"answer":"ok","action":"send"}'])
async def test_invalid_json_keeps_usage(call, text):
    invoke, _ = call
    with pytest.raises(GatewayError, match="invalid_output") as failure:
        await invoke(stream(completed(text)), structured=True)
    assert failure.value.usage.output_tokens == 12
    assert text not in str(failure.value)


@pytest.mark.parametrize("status", ["failed", "incomplete"])
async def test_unfinished_response(call, status):
    invoke, _ = call
    with pytest.raises(GatewayError, match=status) as failure:
        await invoke(stream(completed(status=status)))
    assert failure.value.usage.input_tokens == 100


async def test_refusal(call):
    invoke, _ = call
    event = completed()
    event["response"]["output"][0]["content"] = [{"type": "refusal", "refusal": "private"}]
    with pytest.raises(GatewayError, match="refusal"):
        await invoke(stream(event))


async def test_missing_usage(call):
    invoke, _ = call
    event = completed()
    event["response"]["usage"] = None
    with pytest.raises(GatewayError, match="missing_usage"):
        await invoke(stream(event))


async def test_invalid_usage(call):
    invoke, _ = call
    event = completed()
    event["response"]["usage"]["input_tokens_details"]["cached_tokens"] = 101
    with pytest.raises(GatewayError, match="invalid_response"):
        await invoke(stream(event))


async def test_truncated_stream(call):
    invoke, _ = call
    with pytest.raises(GatewayError, match="interrupted_stream"):
        await invoke(stream(delta("part")))


@pytest.mark.parametrize("status,code", [(429, "rate_limited"), (500, "provider_error")])
async def test_no_automatic_retries(call, status, code):
    invoke, requests = call
    response = httpx2.Response(
        status, json={"error": {"message": "private"}}, headers={"Retry-After": "2"}
    )
    with pytest.raises(GatewayError, match=code) as failure:
        await invoke(response)
    assert len(requests) == 1
    if status == 429:
        assert failure.value.retry_after == 2


async def test_deadline(call):
    invoke, requests = call
    with pytest.raises(GatewayError, match="timeout"):
        await invoke(None, deadline=0.05)
    assert len(requests) == 1


def test_missing_key():
    config = settings()
    config.openai_api_key = None
    with pytest.raises(GatewayError, match="missing_api_key"):
        create_client(config)


async def test_tool_decision_is_rejected_before_execution(call):
    invoke, _ = call
    event = completed()
    event["response"]["output"] = [
        {"type": "function_call", "name": "send_message", "arguments": "{}", "call_id": "demo"}
    ]
    with pytest.raises(GatewayError, match="tool_disabled") as failure:
        await invoke(stream(event))
    assert failure.value.usage.output_tokens == 12
