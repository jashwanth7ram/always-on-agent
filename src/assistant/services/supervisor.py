"""Run private sites separately from the terminal and restart after a crash."""

import asyncio
import os
import sys
from tempfile import TemporaryDirectory

from assistant.core.config import Settings


async def supervise(stop: asyncio.Event, settings: Settings) -> None:
    if not settings.site_token or len(settings.site_token.get_secret_value()) < 24:
        print("Sites need a local site key. Run setup first.", file=sys.stderr)
        return
    env = {name: os.environ[name] for name in ("PATH", "LANG") if name in os.environ}
    env.update(
        POSTGRES_HOST=settings.postgres_host,
        POSTGRES_PORT=str(settings.postgres_port),
        POSTGRES_USER=settings.postgres_user,
        POSTGRES_DB=settings.postgres_db,
        POSTGRES_PASSWORD=settings.postgres_password.get_secret_value(),
        SITE_TOKEN=settings.site_token.get_secret_value(),
        CHAT_MODE=settings.chat_mode,
    )
    from pathlib import Path

    env["PYTHONPATH"] = str(Path(__file__).parents[2])
    with TemporaryDirectory() as scratch:
        for attempt in range(4):
            if stop.is_set():
                return
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "uvicorn",
                "assistant.api.private:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
                "--no-access-log",
                env=env,
                cwd=scratch,
            )
            end = asyncio.create_task(stop.wait())
            done = asyncio.create_task(proc.wait())
            try:
                await asyncio.wait({end, done}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                end.cancel()
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 4)
                    except TimeoutError:
                        proc.kill()
                await asyncio.gather(done, end, return_exceptions=True)
            if stop.is_set():
                return
            print("Private site process stopped.", file=sys.stderr)
            await asyncio.sleep(2**attempt)
