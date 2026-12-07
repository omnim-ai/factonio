"""Supported-platform policy: Factonio needs POSIX (`fcntl.flock` locks, process-group timeouts)."""

from __future__ import annotations

from typing import Optional


def posix_support_error(os_name: str, sys_platform: str) -> Optional[str]:
    """Return None on a supported POSIX host, else a single-line actionable error message."""
    if os_name == "posix" and sys_platform != "win32":
        return None
    return (
        "Factonio requires a POSIX operating system (Linux, macOS, or Windows via WSL2 with Hermes home and "
        "Repositories on the Linux filesystem, e.g. under ~/, not /mnt/c/). Native Windows is not supported "
        f"(detected os.name={os_name!r}, sys.platform={sys_platform!r})."
    )
