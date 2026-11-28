"""Local folder picker. Native dialog when we can, directory listing otherwise."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from prompt_doctor.config import expand


def list_dir(path: str | None = None) -> dict:
    home = Path.home().resolve()
    code = home / "Code"
    if path:
        current = expand(path)
    elif code.is_dir():
        current = code
    else:
        current = home
    if not current.exists() or not current.is_dir():
        raise ValueError(f"not a directory: {path or current}")
    entries = []
    try:
        children = sorted(current.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise ValueError(str(exc)) from exc
    for child in children:
        if not child.is_dir():
            continue
        if child.name.startswith(".") and child.name not in {".claude", ".cursor", ".prompt-doctor"}:
            continue
        entries.append({"name": child.name, "path": str(child)})
    parent = current.parent
    return {
        "path": str(current),
        "parent": str(parent) if parent != current else None,
        "home": str(home),
        "entries": entries,
    }


def native_pick_folder() -> str | None:
    """Open the OS folder dialog. None if the user cancels or the platform cannot."""
    if sys.platform != "darwin":
        return None
    script = 'POSIX path of (choose folder with prompt "Scope Prompt Doctor to this folder")'
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    chosen = result.stdout.strip().rstrip("/")
    return chosen or None
