"""Build an approved release in a separate container, health-check, and retain the prior image."""

import argparse
import json
import re
import subprocess
import time
from pathlib import Path
from urllib.request import urlopen

from assistant.core.config import get_settings
from assistant.services.maintenance import REPO, atomic


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True, timeout=600).strip()


def run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    root = Path(settings.workspace_root) / "updates"
    ticket = root / "approved.json"
    previous = "always-on-agent:previous"
    current = "always-on-agent:current"
    if args.rollback:
        docker("tag", previous, current)
    else:
        release = json.loads(ticket.read_bytes())
        repo, commit = release["repo"], release["commit"]
        if (
            repo != settings.update_repo
            or not re.fullmatch(REPO, repo)
            or not re.fullmatch("[a-f0-9]{40}", commit)
        ):
            raise ValueError("Unexpected release")
        ticket.rename(root / "consumed.json")
        docker(
            "build", "-t", "always-on-agent:candidate", f"https://github.com/{repo}.git#{commit}"
        )
        docker(
            "run",
            "--rm",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--memory=512m",
            "-e",
            "POSTGRES_PASSWORD=test",
            "always-on-agent:candidate",
            "python",
            "-c",
            "from assistant.api.main import app; assert app.routes",
        )
        docker("tag", current, previous)
        docker("tag", "always-on-agent:candidate", current)

    def restart() -> None:
        docker(
            "compose",
            "-f",
            "compose.yaml",
            "-f",
            "compose.api.yaml",
            "up",
            "--no-deps",
            "--no-build",
            "--force-recreate",
            "-d",
            "api",
        )
        for _ in range(30):
            try:
                with urlopen("http://127.0.0.1:8000/ready", timeout=2) as response:
                    if json.load(response).get("status") == "ready":
                        return
            except OSError:
                pass
            time.sleep(1)
        raise RuntimeError("Readiness check failed")

    try:
        restart()
    except Exception:
        if not args.rollback:
            docker("tag", previous, current)
            restart()
            atomic(root / "result.txt", b"Readiness failed. Previous API image restored.")
        raise
    atomic(root / "result.txt", b"API restarted and ready.")
    print("API restarted and ready.")


if __name__ == "__main__":
    run()
