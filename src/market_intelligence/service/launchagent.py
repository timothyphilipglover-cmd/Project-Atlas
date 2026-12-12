"""Opt-in macOS LaunchAgent install/uninstall.

Nothing is enabled automatically: `install` requires explicit approval. The
generated plist runs `python -m market_intelligence ... service run` with the
project's data dir so the service keeps monitoring while the dashboard is closed
and the Mac is awake. It cannot run while asleep or powered off.
"""

from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path

from ..errors import ApprovalRequired

LABEL = "com.marketintelligence.agent"


def default_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def build_plist(python: str, data_dir: Path, project_root: Path, config_path: Path | None) -> dict:
    args = [python, "-m", "market_intelligence", "--data-dir", str(data_dir)]
    if config_path:
        args += ["--config", str(config_path)]
    args += ["service", "run"]
    env = {"PYTHONPATH": str(project_root / "src")}
    return {
        "Label": LABEL,
        "ProgramArguments": args,
        "EnvironmentVariables": env,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Background",
        "StandardOutPath": str(data_dir / "logs" / "agent.out.log"),
        "StandardErrorPath": str(data_dir / "logs" / "agent.err.log"),
    }


def write_plist(path: Path, plist: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        plistlib.dump(plist, fh)
    return path


def install(python: str, data_dir: Path, project_root: Path, config_path: Path | None,
            approve: bool, path: Path | None = None, run_launchctl: bool = True) -> dict:
    if not approve:
        raise ApprovalRequired("installing launch-at-login requires --approve")
    path = path or default_plist_path()
    plist = build_plist(python, data_dir, project_root, config_path)
    write_plist(path, plist)
    if run_launchctl:
        # Replaces any previous instance; failures are reported, never hidden.
        subprocess.run(["launchctl", "bootout", f"gui/{_uid()}", str(path)],
                       capture_output=True, text=True)
        proc = subprocess.run(["launchctl", "bootstrap", f"gui/{_uid()}", str(path)],
                              capture_output=True, text=True)
        return {"installed": proc.returncode == 0, "plist": str(path),
                "error": None if proc.returncode == 0 else proc.stderr.strip()}
    return {"installed": True, "plist": str(path), "dry_run": True}


def uninstall(path: Path | None = None, run_launchctl: bool = True) -> dict:
    path = path or default_plist_path()
    error = None
    if run_launchctl:
        proc = subprocess.run(["launchctl", "bootout", f"gui/{_uid()}", str(path)],
                              capture_output=True, text=True)
        error = proc.stderr.strip() or None
    if path.exists():
        path.unlink()
    return {"removed": True, "plist": str(path), "error": error}


def status(path: Path | None = None) -> dict:
    path = path or default_plist_path()
    return {"installed": path.exists(), "plist": str(path)}


def _uid() -> int:
    import os

    return os.getuid()


del sys  # kept imported for callers that override the interpreter
