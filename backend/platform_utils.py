"""
JARVIS CROSS-PLATFORM FOUNDATION.

Every OS-specific command in this project goes through here, so a feature is
written once and the per-platform branch lives in exactly one place.

Two rules hold everywhere:

  * Commands are argv lists, never shell strings. A spoken app name or file
    path can therefore never turn into shell injection, on either OS.
  * A missing tool is a clean, spoken-English error — never a traceback. The
    assistant is voice-driven, so "brightnessctl is not installed" has to reach
    the user as a sentence, not a stack trace.

Windows support is deliberately dependency-free: it leans on PowerShell and
the built-in console tools (netsh, taskkill, wmic) that ship with the OS, so
nothing extra needs installing for the core features to work.
"""

import os
import platform
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence

# ============================================================================
# PLATFORM IDENTITY
# ============================================================================
SYSTEM = platform.system()          # 'Linux', 'Windows', 'Darwin'
IS_WINDOWS = SYSTEM == "Windows"
IS_LINUX = SYSTEM == "Linux"
IS_MAC = SYSTEM == "Darwin"

# Hyprland-specific features check this rather than "is it Linux", because a
# Linux box running GNOME cannot answer hyprctl either.
HYPRLAND_SIGNATURE = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")


def is_hyprland() -> bool:
    """True only inside a live Hyprland session."""
    if not IS_LINUX:
        return False
    if HYPRLAND_SIGNATURE:
        return True
    # The signature is absent when the backend was started outside the session
    # (e.g. from a TTY or a systemd unit), so fall back to the desktop hint.
    return "hyprland" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()


def platform_name() -> str:
    """Human-readable platform label for spoken replies and the UI."""
    if IS_WINDOWS:
        return "Windows"
    if IS_MAC:
        return "macOS"
    if is_hyprland():
        return "Linux (Hyprland)"
    return "Linux"


# ============================================================================
# PROCESS EXECUTION
# ============================================================================
# On Windows, hide the console window that would otherwise flash on every call.
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0


def which(binary: str) -> Optional[str]:
    """Locate an executable, or None. Thin wrapper so callers stay readable."""
    return shutil.which(binary)


def have(*binaries: str) -> Optional[str]:
    """Return the first of these binaries that exists on this system."""
    for binary in binaries:
        if binary and shutil.which(binary):
            return binary
    return None


def run(
    argv: Sequence[str],
    timeout: int = 10,
    check: bool = False,
) -> subprocess.CompletedProcess:
    """
    Run a command and capture its output.

    Never raises for a non-zero exit — callers inspect returncode and turn it
    into a spoken message. A missing binary or a timeout comes back as a
    synthetic CompletedProcess with returncode 127 / 124, matching shell
    convention, so one code path handles every failure mode.
    """
    try:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=check,
            creationflags=_NO_WINDOW,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]} not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"{argv[0]} timed out")
    except Exception as e:  # permissions, OSError, anything else
        return subprocess.CompletedProcess(argv, 1, "", str(e))


def launch(argv: Sequence[str]) -> None:
    """
    Start a detached process that outlives the request which spawned it.

    Launching an app must not tie its lifetime to the HTTP request, so the
    child gets its own session (Linux) or process group (Windows).
    """
    kwargs: Dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if IS_WINDOWS:
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        )
    else:
        kwargs["start_new_session"] = True

    subprocess.Popen(list(argv), **kwargs)


# ============================================================================
# POWERSHELL  (Windows)
#
# The Windows implementations of volume, brightness, Bluetooth and clipboard
# all need capabilities that have no console tool, so they go through
# PowerShell. -NoProfile keeps a user's profile script from slowing every call
# or printing noise into the output we parse.
# ============================================================================
def powershell(script: str, timeout: int = 15) -> subprocess.CompletedProcess:
    """Run a PowerShell script block and capture stdout."""
    if not IS_WINDOWS:
        return subprocess.CompletedProcess([], 127, "", "PowerShell is Windows-only")

    exe = have("powershell", "pwsh") or "powershell"
    return run(
        [
            exe,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        timeout=timeout,
    )


# ============================================================================
# STANDARD RESULT SHAPES
#
# Every control function in this project returns one of these dicts. The
# router reads "message" to speak, and the frontend reads "status" to decide
# whether to show an error. Keeping the shape identical everywhere is what
# lets router.py stay a flat dispatch table.
# ============================================================================
def ok(message: str, **extra: Any) -> Dict[str, Any]:
    result: Dict[str, Any] = {"status": "success", "message": message}
    result.update(extra)
    return result


def err(message: str, **extra: Any) -> Dict[str, Any]:
    result: Dict[str, Any] = {"status": "error", "message": message}
    result.update(extra)
    return result


def unsupported(feature: str, needed: str = "") -> Dict[str, Any]:
    """
    A feature that cannot exist on this platform — not a failure, just a fact.

    Kept distinct from err() so the UI can grey a capability out instead of
    showing it as broken.
    """
    detail = f" {needed}" if needed else ""
    return {
        "status": "unsupported",
        "platform": platform_name(),
        "message": f"{feature} is not available on {platform_name()}.{detail}",
    }


def missing_tool(binary: str, install_hint: str = "") -> Dict[str, Any]:
    """A required helper program is not installed."""
    hint = f" Install it with {install_hint}." if install_hint else ""
    return {
        "status": "error",
        "missing": binary,
        "message": f"{binary} is not installed, so I cannot do that.{hint}",
    }


# ============================================================================
# CONNECTIVITY  (offline fallback mode)
#
# Cached because several handlers ask on the same request and a DNS round trip
# per question would be wasteful. The cache is short enough that unplugging
# the network is noticed within a few seconds.
# ============================================================================
import socket
import time

_CONNECTIVITY_CACHE: Dict[str, Any] = {"online": None, "checked_at": 0.0}
_CONNECTIVITY_TTL = 15.0  # seconds

# Two different networks, so one provider being down is not read as "offline".
_PROBES = [("1.1.1.1", 53), ("8.8.8.8", 53)]


def is_online(force: bool = False) -> bool:
    """
    True when the machine can reach the internet.

    A raw TCP connect to a DNS resolver is used rather than an HTTP request:
    it is fast, needs no library, and is not confused by a captive portal
    returning a 200 for every URL.
    """
    now = time.time()
    if (
        not force
        and _CONNECTIVITY_CACHE["online"] is not None
        and now - _CONNECTIVITY_CACHE["checked_at"] < _CONNECTIVITY_TTL
    ):
        return bool(_CONNECTIVITY_CACHE["online"])

    online = False
    for host, port in _PROBES:
        try:
            with socket.create_connection((host, port), timeout=2):
                online = True
                break
        except OSError:
            continue

    _CONNECTIVITY_CACHE["online"] = online
    _CONNECTIVITY_CACHE["checked_at"] = now
    return online


def offline_message(feature: str) -> Dict[str, Any]:
    """The standard reply when a network feature is asked for with no network."""
    return {
        "status": "offline",
        "message": (
            f"I cannot {feature} right now — this machine has no internet connection. "
            "System controls like volume, brightness, apps, Wi-Fi and Bluetooth still work."
        ),
    }


def capability_report() -> Dict[str, Any]:
    """
    What this machine can actually do, for the status endpoint and the UI.

    The capabilities panel uses this to mark entries that need a tool the user
    has not installed, rather than letting them fail only when spoken.
    """
    tools = {
        "pactl": bool(have("pactl")),
        "amixer": bool(have("amixer")),
        "brightnessctl": bool(have("brightnessctl")),
        "nmcli": bool(have("nmcli")),
        "bluetoothctl": bool(have("bluetoothctl")),
        "playerctl": bool(have("playerctl")),
        "hyprctl": bool(have("hyprctl")),
        "wl-copy": bool(have("wl-copy")),
        "xclip": bool(have("xclip")),
        "grim": bool(have("grim", "hyprshot", "spectacle", "scrot", "import")),
    }

    return {
        "platform": platform_name(),
        "system": SYSTEM,
        "is_windows": IS_WINDOWS,
        "is_linux": IS_LINUX,
        "is_hyprland": is_hyprland(),
        "online": is_online(),
        "python": sys.version.split()[0],
        "tools": tools,
    }
