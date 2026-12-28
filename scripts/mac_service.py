"""Opt-in per-user Mac login service. No credentials are embedded in the plist."""

import argparse
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

LABEL = "local.always-on-assistant"
ROOT = Path(__file__).resolve().parents[1]
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["install", "stop", "status"])
    command = parser.parse_args().command
    domain = f"gui/{os.getuid()}"
    if command == "install":
        uv = shutil.which("uv")
        if not uv:
            raise SystemExit("Install uv first.")
        if PLIST.exists():
            raise SystemExit("Service already present. Check its status before replacing it.")
        logs = ROOT / "logs"
        logs.mkdir(exist_ok=True, mode=0o700)
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        settings = {
            "Label": LABEL,
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 30,
            "ProgramArguments": ["/bin/bash", str(ROOT / "scripts/assistant.sh"), "serve"],
            "WorkingDirectory": str(ROOT),
            "EnvironmentVariables": {
                "PATH": str(Path(uv).parent) + ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
            },
            "StandardOutPath": "/dev/null",
            "StandardErrorPath": str(logs / "assistant.log"),
        }
        with PLIST.open("xb") as target:
            plistlib.dump(settings, target)
        subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], check=True)
    elif command == "stop":
        if not PLIST.exists() or plistlib.loads(PLIST.read_bytes()).get("WorkingDirectory") != str(
            ROOT
        ):
            raise SystemExit("No matching service found.")
        subprocess.run(["launchctl", "bootout", domain, str(PLIST)], check=True)
        PLIST.unlink()
    else:
        subprocess.run(["launchctl", "print", domain + "/" + LABEL], check=True)


if __name__ == "__main__":
    main()
