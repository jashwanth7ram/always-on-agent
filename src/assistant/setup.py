"""Run python -m assistant.setup for private settings and recovery."""

import argparse
import asyncio
import getpass
import json
import secrets
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from assistant.core.config import Settings, get_settings
from assistant.services.maintenance import atomic, database_backup, remote, restore_bundle
from assistant.storage.models import Owner

LOCAL = Path("secrets/local.env")
FIELDS = {
    "POSTGRES_PASSWORD": "Database password",
    "OPENAI_API_KEY": "OpenAI key (optional)",
    "OPENAI_MODEL": "Priced model (gpt-5.4-mini)",
    "CHAT_MODE": "mock, echo or live",
    "MONTHLY_STOP": "Spending stop in USD (0–19)",
    "TIMEZONE": "Timezone, e.g. Asia/Kolkata",
    "TELEGRAM_TOKEN": "Telegram bot token",
    "TELEGRAM_OWNER_ID": "Your private Telegram numeric ID",
    "SITE_TOKEN": "Site access key (at least 24 characters)",
    "BACKUP_KEY": "Fernet key for recovery (blank generates one initially)",
    "GITHUB_APP_ID": "GitHub App ID",
    "GITHUB_INSTALLATION": "GitHub installation ID",
    "GITHUB_KEY_PATH": "Path to local App private key",
    "WORKSPACE_REPO": "Private workspace repository (owner/name)",
    "HISTORY_REPO": "Private history repository (owner/name)",
    "BACKUP_ENABLED": "Allow encrypted GitHub backups (true or false)",
    "UPDATE_REPO": "Optional public release source (owner/name)",
}
PRIVATE = {"OPENAI_API_KEY", "TELEGRAM_TOKEN", "SITE_TOKEN", "BACKUP_KEY", "POSTGRES_PASSWORD"}


def save(values: dict[str, str], path: Path = LOCAL) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Unsafe setup path")
    existing = {}
    if path.exists():
        for line in path.read_text().splitlines():
            key, _, raw = line.partition("=")
            if key in FIELDS:
                existing[key] = json.loads(raw)
    for k, v in values.items():
        if k not in FIELDS or any(c in v for c in ("\n", "\r", "\x00", "${")):
            raise ValueError("Invalid field")
        if v.strip():
            existing[k] = v.strip()
    existing.setdefault("BACKUP_KEY", Fernet.generate_key().decode())
    existing.setdefault("SITE_TOKEN", secrets.token_urlsafe(32))
    Fernet(existing["BACKUP_KEY"])
    if len(existing["SITE_TOKEN"]) < 24:
        raise ValueError("Short site key")
    cfg = Settings.model_validate({k.lower(): v for k, v in existing.items()})
    ZoneInfo(cfg.timezone)
    if cfg.chat_mode == "live" and (not cfg.openai_api_key or cfg.openai_model != "gpt-5.4-mini"):
        raise ValueError("Missing API key")
    if bool(cfg.telegram_token) != bool(cfg.telegram_owner_id):
        raise ValueError("Incomplete pairing")
    atomic(
        path,
        "".join(f"{k}={json.dumps(v, ensure_ascii=False)}\n" for k, v in existing.items()).encode(),
    )


def wizard() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    access = secrets.token_urlsafe(32)
    print("Open http://127.0.0.1:8765 and enter this one-time setup code:", access, flush=True)

    @app.get("/", response_class=HTMLResponse)
    def form() -> str:
        inputs = "".join(
            f'<label>{label}<input type="{"password" if k in PRIVATE else "text"}" name="{k}"></label>'
            for k, label in FIELDS.items()
        )
        return (
            """<!doctype html><title>Private setup</title><style>body{font:16px system-ui;margin:5% auto;width:min(90%,600px)}input,button{display:block;margin:6px 0 16px;width:100%;padding:10px;box-sizing:border-box}</style>
        <h1>Local assistant setup</h1><p>Leave fields blank to keep saved values. Use mock mode for testing. Keep your recovery key outside this computer.</p>
        <input type=password id=code placeholder="Setup code"><form autocomplete=off>"""
            + inputs
            + """<button>Save locally</button></form><p id=result></p>
        <script>document.querySelector('form').onsubmit=async e=>{e.preventDefault();let r=await fetch('/save',{method:'POST',headers:{'Content-Type':'application/json','X-Code':document.querySelector('#code').value},body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});document.querySelector('#result').textContent=r.ok?'Saved. Close setup and restart the assistant.':'Check the setup code and settings.';if(r.ok)e.target.reset()}</script>"""
        )

    @app.post("/save")
    async def submit(
        values: dict[str, str], x_code: str = Header(), origin: str = Header()
    ) -> dict[str, bool]:
        nonlocal access
        if (
            not access
            or origin != "http://127.0.0.1:8765"
            or not secrets.compare_digest(access.encode(), x_code.encode())
        ):
            raise HTTPException(403)
        try:
            save(values)
        except Exception:
            raise HTTPException(400, "Invalid settings") from None
        access = ""
        return {"saved": True}

    return app


async def recovery(args: argparse.Namespace) -> None:
    settings = get_settings()
    if args.restore_db or args.dump:
        await database_backup(settings, args.restore_db)
        print("Database operation complete. Restored timers remain paused.")
        return
    from assistant.storage.database import AsyncSessionLocal, engine

    kind = args.restore
    content = (
        await remote(settings, kind)
        if args.github
        else (Path(settings.workspace_root) / "backups" / f"{kind}.enc").read_bytes()
    )
    async with AsyncSessionLocal.begin() as db:
        owner = (await db.scalars(select(Owner.id))).one()
        count = await restore_bundle(db, settings, owner, kind, content)
    await engine.dispose()
    print(f"Restored {count} {kind} records.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--web", action="store_true")
    actions.add_argument("--dump", action="store_true")
    actions.add_argument("--restore-db")
    actions.add_argument("--restore", choices=["workspace", "history"])
    parser.add_argument("--github", action="store_true")
    args = parser.parse_args(argv)
    if args.web:
        import uvicorn

        uvicorn.run(wizard(), host="127.0.0.1", port=8765, access_log=False)
    elif args.restore_db or args.dump or args.restore:
        asyncio.run(recovery(args))
    else:
        print("Blank fields keep existing values. Default mode is mock.")
        save(
            {
                key: (getpass.getpass if key in PRIVATE else input)(label + ": ")
                for key, label in FIELDS.items()
            }
        )
        print(
            "Saved in secrets/local.env. Store BACKUP_KEY separately and use SITE_TOKEN to open sites."
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(
            f"Setup stopped ({type(exc).__name__}). Check private settings and database access."
        ) from None
