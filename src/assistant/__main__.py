"""Installed command and python -m assistant entry point."""

import asyncio
import sys
from importlib.metadata import version
from pathlib import Path


def run() -> None:
    args = sys.argv[1:]
    if args in (["--help"], ["-h"]):
        print("Usage: always-on-agent [setup [--web] | migrate | --sites | status | jobs | usage]")
        print("Run without arguments for interactive chat.")
    elif args == ["--version"]:
        print(version("always-on-agent"))
    elif args[:1] == ["setup"]:
        from assistant import setup

        setup.main(args[1:])
    elif args == ["migrate"]:
        from alembic import command
        from alembic.config import Config

        config = Config()
        config.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
        command.upgrade(config, "head")
    else:
        from assistant.cli import main

        try:
            asyncio.run(main())
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    run()
