"""Private Telegram chat. Ignore groups and anyone outside the configured owner ID."""

import asyncio
import re
from pathlib import Path
from typing import Any

import httpx2
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assistant.core.config import Settings
from assistant.runtime.events import enqueue_event
from assistant.runtime.lifecycle import pause
from assistant.services.policy import SECRET
from assistant.storage.models import Channel, Owner


class NotSent(Exception):
    """Telegram explicitly rejected the first chunk."""


def extract(update: dict[str, Any], owner: int) -> tuple[str, dict[str, Any]] | None:
    callback = update.get("callback_query")
    msg = (callback or update).get("message") or {}
    chat = msg.get("chat", {})
    if (
        chat.get("type") != "private"
        or chat.get("id") != owner
        or (callback or msg).get("from", {}).get("id") != owner
    ):
        return None
    if callback:
        data = callback.get("data", "")
        if not re.fullmatch(r"(approve|deny):[a-f0-9]{16}", data):
            return None
        return "/" + data.replace(":", " "), {}
    if msg.get("document") or msg.get("voice") or msg.get("photo"):
        return "", msg
    message = msg.get("text", "").strip()
    return (message, {}) if message else None


def chunks(value: str) -> list[str]:
    return [value[i : i + 1900] for i in range(0, len(value), 1900)]


class Bot:
    def __init__(self, settings: Settings, client: httpx2.AsyncClient):
        if not settings.telegram_token or not settings.telegram_owner_id:
            raise ValueError("Telegram disabled")
        self.settings = settings
        self.client = client
        self.owner = settings.telegram_owner_id
        self.token = settings.telegram_token.get_secret_value()

    async def call(self, method: str, **args: Any) -> Any:
        response = await self.client.post(
            f"https://api.telegram.org/bot{self.token}/{method}", json=args
        )
        if response.status_code in {400, 401, 403, 429}:
            raise NotSent()
        response.raise_for_status()
        data = response.json()
        if not data["ok"]:
            raise NotSent()
        return data["result"]

    async def send(self, message: str) -> None:
        match = re.match(r"Approval ([a-f0-9]{16})\n", message)
        parts = chunks(message)
        for index, part in enumerate(parts):
            args: dict[str, Any] = {"chat_id": self.owner, "text": part}
            if match and index == len(parts) - 1:
                args["reply_markup"] = {
                    "inline_keyboard": [
                        [
                            {"text": name.title(), "callback_data": f"{name}:{match[1]}"}
                            for name in ("approve", "deny")
                        ]
                    ]
                }
            try:
                await self.call("sendMessage", **args)
            except (NotSent, httpx2.ConnectError, httpx2.ConnectTimeout):
                if index:
                    raise RuntimeError("Partial delivery") from None
                raise NotSent() from None

    async def attachment(self, msg: dict[str, Any], update_id: int) -> str:
        media = msg.get("document") or msg.get("voice") or msg["photo"][-1]
        info = await self.call("getFile", file_id=media["file_id"])
        path = info["file_path"]
        if (
            not re.fullmatch(r"[A-Za-z0-9_/.-]+", path)
            or ".." in path
            or info.get("file_size", 0) > 4_000_000
        ):
            return "Attachment too large or unavailable."
        data = bytearray()
        async with self.client.stream(
            "GET", f"https://api.telegram.org/file/bot{self.token}/{path}"
        ) as response:
            response.raise_for_status()
            async for block in response.aiter_bytes():
                data.extend(block)
                if len(data) > 4_000_000:
                    return "Attachment exceeds 4 MB."
        name = f"upload-{update_id}"
        root = Path(self.settings.workspace_root) / "uploads"
        await asyncio.to_thread(save_upload, root, name, bytes(data))
        if "document" in msg:
            if path.lower().endswith((".txt", ".md", ".csv", ".json")):
                return data[:10000].decode("utf8", errors="replace")[:4000]
            if path.lower().endswith(".pdf") and self.settings.runner_enabled:
                return await pdf_text(bytes(data))
        return f"Stored {name} locally. No text extraction for this attachment."


def save_upload(root: Path, name: str, data: bytes) -> None:
    if root.is_symlink():
        raise ValueError("Unsafe upload folder")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = root / name
    if target.is_symlink():
        raise ValueError("Unsafe upload")
    if not target.exists():
        with target.open("xb") as stream:
            stream.write(data)
        target.chmod(0o600)


async def pdf_text(data: bytes) -> str:
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--read-only",
        "--network=none",
        "--user=65534:65534",
        "--memory=128m",
        "--pids-limit=16",
        "--cap-drop=ALL",
        "-i",
        "assistant-pdf:local",
        "pdftotext",
        "-f",
        "1",
        "-l",
        "4",
        "-",
        "-",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(12):
            out, _ = await proc.communicate(data)
        return out.decode(errors="replace")[:4000] or "No readable PDF text."
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def ingest(
    db: AsyncSession, settings: Settings, update_id: int, message: str, *, attachment: bool = False
) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(817001)"))
    users = list(await db.scalars(select(Owner).limit(2)))
    if len(users) > 1 or not settings.telegram_owner_id:
        raise ValueError("Ambiguous owner")
    user = users[0] if users else Owner(name="Local owner", timezone=settings.timezone)
    if not users:
        db.add(user)
        await db.flush()
    if not user.is_active:
        return
    remote = str(settings.telegram_owner_id)
    channel = await db.scalar(
        select(Channel).where(Channel.channel_type == "telegram", Channel.external_id == remote)
    )
    if channel is None:
        channel = Channel(owner_id=user.id, channel_type="telegram", external_id=remote)
        db.add(channel)
        await db.flush()
    if channel.owner_id != user.id or not channel.is_active:
        return
    if SECRET.search(message):
        message = "Sensitive input rejected. Use local setup."
        attachment = True
    if attachment:
        message = "/job summary " + message
    await enqueue_event(
        db,
        owner_id=user.id,
        channel_id=channel.id,
        event_type="chat_message",
        source="telegram",
        payload={"text": message, "mode": settings.chat_mode},
        deduplication_key=f"telegram:{remote}:{update_id}",
    )


async def poll(
    stop: asyncio.Event, sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    offset = 0
    async with httpx2.AsyncClient(timeout=28, follow_redirects=False) as client:
        bot = Bot(settings, client)
        while not stop.is_set():
            try:
                updates = await bot.call(
                    "getUpdates",
                    offset=offset,
                    timeout=4,
                    allowed_updates=["message", "callback_query"],
                )
                for update in updates:
                    data = extract(update, bot.owner)
                    uid = int(update["update_id"])
                    if data:
                        message, media = data
                        if media:
                            try:
                                message = await bot.attachment(media, uid)
                            except Exception:
                                message = "Attachment unavailable."
                        async with sessions.begin() as db:
                            await ingest(db, settings, uid, message, attachment=bool(media))
                        offset = uid + 1
                        if update.get("callback_query"):
                            await bot.call(
                                "answerCallbackQuery",
                                callback_query_id=update["callback_query"]["id"],
                            )
                        else:
                            await bot.call("sendChatAction", chat_id=bot.owner, action="typing")
                    offset = uid + 1
            except Exception:
                await pause(stop, 5)
