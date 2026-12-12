"""Read-only access to credentials in the macOS Keychain.

Atlas never stores secrets in config, the database, logs or git. The owner adds a key
once with Apple's own tool, which prompts for the value so it never appears in shell
history or the process list:

    security add-generic-password -U -s atlas.tiingo -a api -w

Atlas only reads it (``security find-generic-password -w``). On other platforms, or
when the item is absent, lookups return None and the integration stays inactive.
Only data-provider keys belong here: there are no trading or brokerage credentials.
"""

from __future__ import annotations

import shutil
import subprocess
import sys

SERVICE_PREFIX = "atlas."
ALLOWED = {"tiingo"}  # data-only providers; anything else is refused


def keychain_available() -> bool:
    return sys.platform == "darwin" and shutil.which("security") is not None


def add_command(provider: str) -> str:
    return f"security add-generic-password -U -s {SERVICE_PREFIX}{provider} -a api -w"


def get_secret(provider: str, runner=subprocess.run) -> str | None:
    if provider not in ALLOWED:
        raise ValueError(f"no credential is defined for {provider!r}")
    if runner is subprocess.run and not keychain_available():
        return None
    try:
        out = runner(["security", "find-generic-password", "-s", f"{SERVICE_PREFIX}{provider}", "-a", "api", "-w"],
                     capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    value = (out.stdout or "").strip()
    return value or None
