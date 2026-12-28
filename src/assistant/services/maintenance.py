"""Encrypted, independent snapshots. Restore always targets an empty destination."""

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx2
import jwt
from cryptography.fernet import Fernet
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from assistant.core.config import Settings
from assistant.services.memory import dream, write
from assistant.services.policy import NAME, SECRET
from assistant.services.store import change, create, now, records
from assistant.services.timers import next_cron
from assistant.storage.models import Channel, Event, Message, Owner, Record

REPO = r"[\w-]+/[\w.-]+"
KINDS = {"memory", "site", "timer", "file"}


def cipher(settings: Settings) -> Fernet:
    if not settings.backup_key:
        raise ValueError("Configure a backup key using local setup")
    return Fernet(settings.backup_key.get_secret_value().encode())


def atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(content)
    os.replace(stream.name, path)


async def bundle(db: AsyncSession, owner: UUID, kind: str) -> bytes:
    rows: list[dict[str, Any]] = []
    if kind == "history":
        for m in await db.scalars(
            select(Message)
            .join(Event)
            .where(Event.owner_id == owner)
            .order_by(Message.created_at, Message.position)
        ):
            rows.append(
                {
                    "role": m.role.value,
                    "at": m.created_at.isoformat(),
                    "text": "[redacted]" if SECRET.search(m.content) else m.content,
                }
            )
    elif kind == "workspace":
        for category in sorted(KINDS):
            for row in await records(db, owner, category):
                if category == "timer" and (
                    row.data["profile"] not in {"cron", "digest", "weekly"}
                    or row.state not in {"active", "paused"}
                ):
                    continue
                data = {
                    k: v
                    for k, v in row.data.items()
                    if k not in {"last", "channel", "notes", "fired_at"}
                }
                if SECRET.search(json.dumps(data)):
                    raise ValueError("Sensitive record excluded. Review workspace.")
                rows.append(
                    {
                        "kind": category,
                        "key": row.key,
                        "data": data,
                        "revision": row.revision,
                        "state": row.state,
                    }
                )
    else:
        raise ValueError("Unknown backup")
    return json.dumps({"format": 1, "kind": kind, "rows": rows}, sort_keys=True).encode()


async def restore_bundle(
    db: AsyncSession, settings: Settings, owner: UUID, kind: str, encrypted: bytes
) -> int:
    payload = json.loads(cipher(settings).decrypt(encrypted))
    if payload["format"] != 1 or payload["kind"] != kind:
        raise ValueError("Invalid backup type")
    rows = payload["rows"]
    if kind == "history":
        grouped: dict[str, list[str]] = {}
        for entry in rows:
            date = entry["at"][:10]
            if not re.fullmatch(r"\d{4}-\d\d-\d\d", date):
                raise ValueError("Invalid date")
            grouped.setdefault(date, []).append(f"{entry['role']}: {entry['text']}")
        for date, lines in grouped.items():
            write(Path(settings.workspace_root), f"recovered-history/{date}.md", "\n\n".join(lines))
        return len(rows)
    if kind != "workspace" or await db.scalar(
        select(Record.id).where(Record.owner_id == owner, Record.kind.in_(KINDS)).limit(1)
    ):
        raise ValueError("Restore needs a clean workspace")
    channel = await db.scalar(
        select(Channel).where(Channel.owner_id == owner, Channel.channel_type == "cli")
    )
    if not channel:
        raise ValueError("Initialize the local console first")
    for entry in rows:
        category, key, data = entry["kind"], entry["key"], entry["data"]
        if category not in KINDS or not re.fullmatch(NAME, key) or ".." in key:
            raise ValueError("Invalid workspace key")
        due = None
        if category == "timer":
            if data["profile"] not in {"cron", "digest", "weekly"}:
                raise ValueError("Unexpected timer")
            due = next_cron(data["spec"], now(), data["zone"])
            data.update(channel=str(channel.id), mode="mock")
        if category == "site":
            data.update(channel=str(channel.id), notes=[])
        state = "paused" if category == "timer" else entry["state"]
        restored = await create(db, owner, category, key, data, due=due, state=state)
        restored.revision = entry["revision"]
    await db.flush()
    await dream(db, owner, Path(settings.workspace_root), settings.timezone, now(), force=True)
    return len(rows)


async def remote(settings: Settings, kind: str, content: bytes | None = None) -> bytes:
    """Use an installation token scoped to a single private repository."""
    repo = {"history": settings.history_repo, "workspace": settings.workspace_repo}[kind]
    if (
        not settings.backup_enabled
        or not re.fullmatch(REPO, repo)
        or settings.workspace_repo == settings.history_repo
    ):
        raise ValueError("Configure separate private repositories")
    key = await asyncio.to_thread(Path(settings.github_key_path).read_bytes)
    stamp = int(time.time())
    signed = jwt.encode(
        {"iat": stamp - 60, "exp": stamp + 480, "iss": settings.github_app_id},
        key,
        algorithm="RS256",
    )
    async with httpx2.AsyncClient(
        base_url="https://api.github.com", timeout=20, follow_redirects=False
    ) as client:
        auth = await client.post(
            f"/app/installations/{int(settings.github_installation)}/access_tokens",
            headers={"Authorization": "Bearer " + signed},
            json={
                "repositories": [repo.split("/")[1]],
                "permissions": {"contents": "write" if content else "read"},
            },
        )
        auth.raise_for_status()
        client.headers["Authorization"] = "Bearer " + auth.json()["token"]
        details = await client.get("/repos/" + repo)
        details.raise_for_status()
        if details.json()["private"] is not True:
            raise ValueError("Private repository required")
        path = f"/repos/{repo}/contents/assistant-{kind}.enc"
        old = await client.get(path)
        if content is None:
            old.raise_for_status()
            return base64.b64decode(old.json()["content"])
        if len(content) > 950000:
            raise ValueError("Snapshot exceeds configured repository limit")
        body = {"message": f"Snapshot {kind}", "content": base64.b64encode(content).decode()}
        if old.status_code != 404:
            old.raise_for_status()
            body["sha"] = old.json()["sha"]
        saved = await client.put(path, json=body)
        saved.raise_for_status()
    return content


async def snapshot(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, owner: UUID
) -> str:
    root = Path(settings.workspace_root)
    changed = []
    # Serialize maintenance with dream exports. No worker lease is held here.
    async with sessions.begin() as db:
        await db.execute(text("SELECT pg_advisory_xact_lock(817005)"))
        user = await db.get(Owner, owner)
        if not user or not user.is_active:
            raise ValueError("Inactive owner")
        await dream(db, owner, root, user.timezone, now())
        for kind in ("workspace", "history"):
            plain = await bundle(db, owner, kind)
            if kind == "workspace":
                timers = [r for r in json.loads(plain)["rows"] if r["kind"] == "timer"]
                write(root, "schedules/recurring.json", json.dumps(timers, indent=2))
            if not settings.backup_key:
                continue
            marker = await create(db, owner, "snapshot", kind, {})
            digest = hashlib.sha256(plain).hexdigest()
            if (
                marker.data.get("digest") == digest
                and marker.data.get("remote") == settings.backup_enabled
            ):
                continue
            encrypted = cipher(settings).encrypt(plain)
            await asyncio.to_thread(atomic, root / "backups" / f"{kind}.enc", encrypted)
            if settings.backup_enabled:
                await remote(settings, kind, encrypted)
            change(marker, digest=digest, remote=settings.backup_enabled)
            changed.append(kind)
    if not settings.backup_key:
        return "Local exports updated. Set a backup key to create encrypted snapshots."
    return "Saved " + ", ".join(changed) if changed else "No changes."


def pg_tool(name: str) -> str:
    tool = shutil.which(name) or "/Applications/Postgres.app/Contents/Versions/latest/bin/" + name
    if not Path(tool).is_file():
        raise ValueError("Install PostgreSQL client tools")
    return tool


async def database_backup(settings: Settings, restore: str | None = None) -> None:
    box = cipher(settings)
    path = Path(settings.workspace_root) / "backups" / "database.enc"
    env = {
        "PGPASSWORD": settings.postgres_password.get_secret_value(),
        "PGHOST": settings.postgres_host,
        "PGPORT": str(settings.postgres_port),
        "PGUSER": settings.postgres_user,
        "PGCONNECT_TIMEOUT": "5",
    }
    if restore:
        if not re.fullmatch(r"restore_[a-z0-9_]+", restore) or restore == settings.postgres_db:
            raise ValueError("Use a new restore_ database")
        raw = box.decrypt(await asyncio.to_thread(path.read_bytes))
        import psycopg

        async with await psycopg.AsyncConnection.connect(
            host=settings.postgres_host,
            port=settings.postgres_port,
            user=settings.postgres_user,
            password=env["PGPASSWORD"],
            dbname=settings.postgres_db,
            autocommit=True,
        ) as conn:
            await conn.execute(
                psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(restore))
            )
        args = [
            pg_tool("pg_restore"),
            "--exit-on-error",
            "--single-transaction",
            "--no-owner",
            "--no-privileges",
            "-d",
            restore,
        ]
    else:
        raw = None
        args = [
            pg_tool("pg_dump"),
            "--format=custom",
            "--no-owner",
            "--no-privileges",
            "-d",
            settings.postgres_db,
        ]
    proc = await asyncio.create_subprocess_exec(
        *args,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(300):
            output, _ = await proc.communicate(raw)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode != 0:
        raise RuntimeError("Database operation failed")
    if not restore:
        await asyncio.to_thread(atomic, path, box.encrypt(output))
        return
    async with await psycopg.AsyncConnection.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=env["PGPASSWORD"],
        dbname=restore,
    ) as conn:
        for stmt in RECONCILE:
            await conn.execute(stmt)


RECONCILE = (
    "UPDATE records SET state='expired' WHERE kind='approval' AND state IN ('pending','authorized')",
    "UPDATE records SET state='cancelled' WHERE kind='job' AND state IN ('queued','running')",
    "UPDATE records SET state='paused' WHERE kind='timer' AND state='active'",
    "UPDATE outbox SET status='unknown',lease_expires_at=NULL,claimed_by=NULL WHERE status IN ('pending','sending','retry_scheduled')",
    "UPDATE events SET status='cancelled',lease_expires_at=NULL,claimed_by=NULL WHERE status IN ('pending','processing','retry_scheduled')",
    "UPDATE runs SET status='cancelled',finished_at=now() WHERE status='running'",
    "UPDATE budget_reservations SET status='uncertain' WHERE status='held'",
)
