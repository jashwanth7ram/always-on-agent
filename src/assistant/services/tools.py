import asyncio
import re
from urllib.parse import quote

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from assistant.core.config import Settings
from assistant.services.policy import Action, permission


async def check_python(source: str, settings: Settings) -> str:
    """Compile without running code. Only stdin reaches the isolated container."""
    if not settings.runner_enabled:
        return "Runner disabled. Set RUNNER_ENABLED=true after installing the runner image."
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=16",
        "--memory=96m",
        "--cpus=0.5",
        "--user=65534:65534",
        "-i",
        "python:3.12-slim",
        "python",
        "-I",
        "-B",
        "-c",
        "import sys,signal; signal.alarm(5); compile(sys.stdin.read(), 'workspace.py','exec')",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(10):
            _, err = await proc.communicate(source.encode())
        return (
            "Syntax OK."
            if proc.returncode == 0
            else "Check failed: " + err[-512:].decode(errors="replace")
        )
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def research(topic: str) -> str:
    """Use a fixed public source. Returned text cannot invoke a tool."""
    url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + quote(
        topic.replace(" ", "_"), safe=""
    )
    async with httpx2.AsyncClient(timeout=10, follow_redirects=False) as client:
        response = await client.get(
            url, headers={"User-Agent": "LocalAssistant/0.1 (personal research client)"}
        )
        response.raise_for_status()
        result = str(response.json()["extract"])[:2400]
    return f"{result}\nhttps://en.wikipedia.org/wiki/{quote(topic.replace(' ', '_'), safe='')}"


async def mcp_read(action: Action, settings: Settings) -> str:
    if (
        action.tool != "mcp"
        or permission(action, "owner") != "ask"
        or action.target not in settings.mcp_read_tools.split(",")
        or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/mcp", settings.mcp_url)
    ):
        return "MCP tool unavailable."
    async with asyncio.timeout(15), streamable_http_client(settings.mcp_url) as streams:
        async with ClientSession(streams[0], streams[1]) as client:
            await client.initialize()
            result = await client.call_tool(action.target, {"query": action.content})
            return "\n".join(
                str(c.text) for c in getattr(result, "content", []) if c.type == "text"
            )[:2400]


async def digest(topic: str) -> str:
    """Return source headlines only. Never follow links from the feed."""
    from html import unescape

    url = "https://news.google.com/rss/search"
    async with httpx2.AsyncClient(timeout=12, follow_redirects=False) as client:
        async with client.stream(
            "GET",
            url,
            params={"q": topic[:120] + " when:1d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"},
        ) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > 1_000_000:
                    raise ValueError("Feed too large")
    lines = []
    for block in data.decode(errors="replace").split("<item>")[1:6]:
        title = re.search(r"<title>([^<]+)</title>", block)
        link = re.search(r"<link>(https://news\.google\.com/[^<]+)</link>", block)
        if title and link:
            lines.append(unescape(title[1])[:260] + "\n" + unescape(link[1])[:600])
    return "\n\n".join(lines) or "No headlines in the last day."
