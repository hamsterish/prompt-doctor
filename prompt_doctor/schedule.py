from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from prompt_doctor.config import Settings

LABEL = "com.prompt-doctor.weekly"
PLIST_NAME = f"{LABEL}.plist"


def plist_body(*, python: str, project_root: Path, data_dir: Path, home: Path, local_bin: Path) -> str:
    log = data_dir / "weekly.log"
    path = f"{local_bin}:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LABEL}</string>
  <key>WorkingDirectory</key>
  <string>{project_root}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{python}</string>
    <string>-m</string>
    <string>prompt_doctor.weekly</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Weekday</key>
    <integer>0</integer>
    <key>Hour</key>
    <integer>9</integer>
    <key>Minute</key>
    <integer>0</integer>
  </dict>
  <key>StandardOutPath</key>
  <string>{log}</string>
  <key>StandardErrorPath</key>
  <string>{log}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>{home}</string>
    <key>PATH</key>
    <string>{path}</string>
  </dict>
</dict>
</plist>
"""


def install_launchd(settings: Settings) -> Path:
    dest = Path.home() / "Library" / "LaunchAgents" / PLIST_NAME
    dest.parent.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    project_root = Path(__file__).resolve().parent.parent
    dest.write_text(
        plist_body(
            python=python,
            project_root=project_root,
            data_dir=settings.data_path(),
            home=Path.home(),
            local_bin=Path.home() / ".local" / "bin",
        )
    )
    subprocess.run(["launchctl", "unload", str(dest)], check=False, capture_output=True)
    subprocess.run(["launchctl", "load", str(dest)], check=True)
    return dest
