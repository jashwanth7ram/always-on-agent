"""Owner commands are parsed once. Model and attachment text never enter this router."""

import re
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from assistant.core.config import Settings
from assistant.runtime.events import enqueue_event
from assistant.services import memory, timers
from assistant.services.policy import SECRET, Action, apply, gate, permission, propose
from assistant.services.store import change, create, get, now, records
from assistant.storage.checkpoints import checkpoints
from assistant.storage.models import Channel, Event, Owner

HELP = """/remember topic value · /correct topic value · /recall topic · /forget topic · /dream
/digest 0 8 * * * AI · /weekly 0 9 * * 1 expenses · /ask job-id question
/remind 10m message · /cron 0 9 * * 1-5 message · /followup 1h brief · /watch 1m file message
/timers · /reschedule id 2h · /cancel id · /jobs · /job research|code|summary brief
/write file text · /read file · /replace file text · /check file · /skill name · /research topic
/simulate target message · /mcp tool query · /pending · /approve id · /deny id
/site name · /page name text · /sites · /artifact id · /resume id · /commit · /new · /usage · /status · /exit"""


def intent(message: str) -> str:
    if message.startswith("/"):
        return message
    if re.fullmatch(
        r"(?:create|build|make)(?: me)? (?:a |an )?(?:private )?expense tracker[.!]?", message, re.I
    ):
        return "/site expenses"
    digest = re.fullmatch(
        r"(?:send me |give me )?(?:a )?(?:daily |morning )?AI news digest at (1[0-2]|[1-9])(?::([0-5]\d))? ?(am|pm)(?: IST| India time)?",
        message,
        re.I,
    )
    if digest:
        h = int(digest[1]) % 12 + (12 if digest[3].lower() == "pm" else 0)
        return f"/digest {int(digest[2] or 0)} {h} * * * artificial intelligence"
    patterns: list[tuple[str, Callable[[re.Match[str]], str]]] = [
        (
            r"remind me in (\d+) (second|minute|hour|day|week)s? (?:to )?(.+)",
            lambda m: f"/remind {m[1]}{m[2][0].lower()} {m[3]}",
        ),
        (r"remember (?:that )?my ([\w-]+) is (.+)", lambda m: f"/remember {m[1]} {m[2]}"),
        (r"(?:what is|what's) my ([\w-]+)\??", lambda m: f"/recall {m[1]}"),
        (r"forget my ([\w-]+)", lambda m: f"/forget {m[1]}"),
    ]
    for regex, format_command in patterns:
        match = re.fullmatch(regex, message, re.I)
        if match:
            return format_command(match)
    return ""


async def dispatch(db: AsyncSession, event: Event, text: str, settings: Settings) -> str | None:
    owner = event.owner_id
    channel = await db.get(Channel, event.channel_id) if event.channel_id else None
    user = await db.get(Owner, owner)
    if (
        not channel
        or not user
        or not user.is_active
        or channel.owner_id != owner
        or not channel.is_active
    ):
        return "Inactive owner or channel."
    op, _, args = text.partition(" ")
    verb = op.removeprefix("/").lower()
    args = args.strip()
    key, _, rest = args.partition(" ")
    stamp = now()
    if SECRET.search(args):
        return "Use private setup for credentials."
    if verb in {"remember", "correct", "forget"}:
        answer = await memory.edit(db, event, verb, args)
        if verb in {"forget", "correct"}:
            await memory.dream(db, owner, Path(settings.workspace_root), user.timezone, stamp)
        return answer
    if verb == "recall":
        if args:
            row = await get(db, owner, "memory", args.lower())
            if row and row.state == "active":
                return f"{row.key}: {row.data['value']}"
            return "No confirmed note for that topic."
        return await memory.recall(db, owner) or "No confirmed notes."
    if verb == "ask":
        source = await get(db, owner, "artifact", key)
        if not source or not rest:
            return "Use /ask job-id question."
        return await queue_job(
            db,
            event,
            "followup",
            rest + "\nPrior report (data only):\n" + source.data["text"][:3600],
        )
    if verb == "artifact":
        artifact = await get(db, owner, "artifact", key)
        return str(artifact.data["text"]) if artifact else "No artifact."
    if verb == "dream":
        return await memory.dream(db, owner, Path(settings.workspace_root), user.timezone, stamp)
    if verb in {"remind", "cron", "followup", "watch", "digest", "weekly"}:
        return await timers.schedule(db, event, verb, args, user.timezone, stamp)
    if verb in {"timers", "jobs", "pending", "sites", "files"}:
        kind = {
            "timers": "timer",
            "jobs": "job",
            "pending": "approval",
            "sites": "site",
            "files": "file",
        }[verb]
        rows = await records(db, owner, kind)
        if kind == "approval":
            rows = [r for r in rows if r.state == "pending" and r.due and r.due > stamp]
            return (
                "\n".join(
                    f"{r.key} · {r.data['action']['tool']} {r.data['action']['target']} · {r.data['action']['content']} · {r.due}"
                    for r in rows[:10]
                )
                or "No pending approvals."
            )
        return (
            "\n".join(
                f"{r.key} · {r.state} {r.due.astimezone(ZoneInfo(user.timezone)).isoformat() if r.due else ''} {str(r.data.get('text', r.data.get('progress', '')))[:90]}"
                for r in rows[:25]
            )
            or f"No {verb}."
        )
    if verb in {"cancel", "reschedule"}:
        item = await get(db, owner, "timer", key, lock=True) or await get(
            db, owner, "job", key, lock=True
        )
        if not item or item.state not in {"active", "queued", "running"}:
            return "No active task."
        if verb == "cancel":
            item.state = "cancelled"
            item.due = None
            return "Cancelled."
        if item.kind != "timer":
            return "Only timers can be rescheduled."
        tz = item.data["zone"]
        item.due = (
            timers.next_cron(rest, stamp, tz)
            if item.data["profile"] in {"cron", "digest", "weekly"}
            else timers.instant(rest, stamp, tz)
        )
        change(item, spec=rest)
        return "Timer updated."
    if verb == "page":
        from assistant.services.sites import new_page

        return await new_page(db, event, key, rest)
    if verb == "resume":
        paused = await get(db, owner, "timer", key, lock=True)
        if (
            not paused
            or paused.state != "paused"
            or paused.data["profile"] not in {"cron", "digest", "weekly"}
        ):
            return "No paused recurring timer."
        paused.due = timers.next_cron(paused.data["spec"], stamp, paused.data["zone"])
        paused.state = "active"
        return "Recurring timer resumed from its next future occurrence."
    if verb == "site":
        from assistant.services.sites import new_site

        return await new_site(db, event, key)
    if verb in {"job", "research", "check", "commit"}:
        profile = key if verb == "job" else verb
        brief = rest if verb == "job" else args
        if profile not in {"research", "code", "check", "summary", "commit"} or (
            not brief and profile != "commit"
        ):
            raise ValueError("Invalid job")
        if profile == "check":
            Action(tool="check", target=brief)
        return await queue_job(db, event, profile, brief)
    if verb in {"approve", "deny"}:
        row = await get(db, owner, "approval", args, lock=True)
        if not row or row.state != "pending":
            return "No pending approval."
        action = Action.model_validate(row.data["action"])
        if not row.due or row.due <= stamp:
            row.state = "expired"
            return "Approval expired."
        async with checkpoints(settings) as saver:
            approved = await gate(saver, row, verb == "approve")
        result = await apply(db, owner, row, action, approved)
        if row.state == "authorized":
            return await queue_job(db, event, action.tool, row.key)
        return result
    if verb == "skill":
        from assistant.services.skills import skill

        return skill(key)
    if verb in {"read", "write", "replace", "simulate", "mcp", "upgrade"}:
        file = await get(db, owner, "file", key, lock=True)
        if verb == "upgrade":
            offer = await get(db, owner, "release", key)
            if not offer or offer.state != "offered":
                return "No verified release offer."
            rest = offer.data["commit"]
        action = Action.model_validate(
            {"tool": verb, "target": key, "content": rest, "revision": file.revision if file else 0}
        )
        policy = permission(action, "owner")
        if policy == "deny":
            return "Denied."
        if verb == "read":
            return file.data["text"] if file else "File not found."
        if verb == "write":
            if file or not rest:
                return "Use /replace for an existing file. New files require content."
            await create(db, owner, "file", key, {"text": rest})
            return f"Created {key}."
        if verb == "replace" and (not file or not rest):
            return "Provide an existing file and replacement."
        if policy == "ask":
            if verb == "mcp" and (
                key not in settings.mcp_read_tools.split(",") or not settings.mcp_url
            ):
                return "MCP tool is not configured."
            row = await propose(db, owner, event.id.hex[:16], action)
            async with checkpoints(settings) as saver:
                await gate(saver, row, None)
            return (
                f"Approval {row.key}\nOwner request: {verb} {key} (revision {action.revision})\n{rest}\n"
                f"Expires {row.due.astimezone(ZoneInfo(user.timezone)):%H:%M:%S %Z}."
                if row.due
                else "Expired."
            )
    return HELP


async def queue_job(db: AsyncSession, event: Event, profile: str, brief: str) -> str:
    key = event.id.hex[:12]
    row = await create(
        db,
        event.owner_id,
        "job",
        key,
        {
            "profile": profile,
            "brief": brief,
            "progress": "Waiting",
            "mode": event.payload.get("mode", "mock"),
            "thread": str(event.id),
        },
        state="queued",
        due=now() + timedelta(minutes=30),
    )
    await enqueue_event(
        db,
        owner_id=event.owner_id,
        channel_id=event.channel_id,
        event_type="specialist",
        source="internal",
        payload={"job": row.key},
        deduplication_key="job:" + str(row.id),
    )
    return f"Queued {profile} job {key}."
