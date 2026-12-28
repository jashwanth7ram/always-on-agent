"""Check an explicitly configured release repository and pin an approved commit."""

import asyncio
import json
import re
from pathlib import Path

import httpx2
from sqlalchemy.ext.asyncio import AsyncSession

from assistant.core.config import Settings
from assistant.runtime.events import enqueue_event
from assistant.services.maintenance import REPO, atomic
from assistant.services.policy import NAME, Action
from assistant.services.store import create, get
from assistant.storage.models import Owner


async def release(settings: Settings) -> tuple[str, str, str]:
    if not re.fullmatch(REPO, settings.update_repo):
        raise ValueError("No release source")
    async with httpx2.AsyncClient(
        base_url=f"https://api.github.com/repos/{settings.update_repo}/", timeout=10
    ) as client:
        response = await client.get("releases/latest")
        response.raise_for_status()
        version = response.json()["tag_name"]
        if not re.fullmatch(NAME, version):
            raise ValueError("Unexpected version")
        commit = await client.get("commits/" + version)
        commit.raise_for_status()
        sha = commit.json()["sha"]
        if not re.fullmatch("[a-f0-9]{40}", sha):
            raise ValueError("Unexpected commit")
        return version, sha, str(response.json().get("body", ""))[:500]


async def offer(db: AsyncSession, user: Owner, info: tuple[str, str, str]) -> None:
    version, sha, notes = info
    if await get(db, user.id, "release", version):
        return
    await create(db, user.id, "release", version, {"commit": sha}, state="offered")
    await enqueue_event(
        db,
        owner_id=user.id,
        channel_id=None,
        source="maintenance",
        event_type="background_notice",
        payload={"text": f"Release {version}. Review /upgrade {version}. {notes}"},
        deduplication_key=f"release:{user.id}:{version}",
    )


async def stage(settings: Settings, action: Action) -> str:
    version, sha, _ = await release(settings)
    if action.target != version or action.content != sha:
        raise ValueError("Release changed")
    await asyncio.to_thread(
        atomic,
        Path(settings.workspace_root) / "updates" / "approved.json",
        json.dumps({"version": version, "commit": sha, "repo": settings.update_repo}).encode(),
    )
    return f"Approved {version}. Run the separate local updater to test and activate it."
