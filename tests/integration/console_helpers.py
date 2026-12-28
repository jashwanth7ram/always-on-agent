import asyncio
import sys


async def launch(env, *args):
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        *args,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


async def close_process(proc):
    if proc.returncode is None:
        proc.kill()
        await proc.wait()
