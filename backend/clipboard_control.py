"""
JARVIS CLIPBOARD CONTROL.

Two different things are called "copy" by voice, and conflating them is the
usual bug here:

  * "copy that" means take whatever is selected on screen right now and put it
    on the clipboard — a keystroke sent to the focused window (Ctrl+C).
  * "paste last thing" means put a remembered value back — which needs JARVIS
    to have kept a history, because the system clipboard only holds one item.

So this module keeps its own short clipboard history. Every read is recorded,
which is what makes "paste the thing before last" answerable at all.

Backends: wl-clipboard under Wayland (which Hyprland is), xclip/xsel under X11,
and PowerShell's Get/Set-Clipboard on Windows.
"""

from collections import deque
from typing import Any, Deque, Dict, List, Optional

import platform_utils as pu
from platform_utils import IS_WINDOWS

# How many past clipboard values to remember. Small on purpose: this is a
# convenience for "the thing I copied a minute ago", not a clipboard manager,
# and clipboard contents are often sensitive enough not to hoard.
HISTORY_LIMIT = 20

_history: Deque[str] = deque(maxlen=HISTORY_LIMIT)

# Sending a keystroke to another window under Wayland needs a helper, because
# a Wayland client cannot inject input into a window it does not own. wtype
# works standalone; ydotool additionally needs its daemon running, which is a
# distinct failure worth naming rather than reporting as a generic error.
_KEYSTROKE_HINT = (
    "Install wtype (sudo pacman -S wtype) so I can press keys for you. "
    "If you prefer ydotool, its daemon also has to be running: "
    "sudo systemctl enable --now ydotool"
)


def _send_keystroke(letter: str, keycode: int) -> Dict[str, Any]:
    """
    Press Ctrl plus one letter in the focused window.

    `keycode` is the raw Linux input code for that letter, which ydotool needs;
    wtype takes the character itself.
    """
    if IS_WINDOWS:
        res = pu.powershell(
            f"$s = New-Object -ComObject WScript.Shell; $s.SendKeys('^{letter}')", timeout=10
        )
        if res.returncode != 0:
            return pu.err(f"I could not send Control {letter.upper()}.")
        return {"status": "success"}

    sender = pu.have("wtype", "ydotool")
    if not sender:
        return pu.missing_tool("wtype", _KEYSTROKE_HINT)

    if sender == "wtype":
        res = pu.run(["wtype", "-M", "ctrl", letter, "-m", "ctrl"], timeout=8)
    else:
        # ydotool speaks raw keycodes; 29 is left ctrl.
        res = pu.run(
            ["ydotool", "key", "29:1", f"{keycode}:1", f"{keycode}:0", "29:0"], timeout=8
        )

    if res.returncode != 0:
        detail = ((res.stderr or "") + (res.stdout or "")).strip()
        # The daemon being down is the overwhelmingly common cause here.
        if sender == "ydotool" and ("socket" in detail.lower() or not detail):
            return pu.err(
                "ydotool is installed but its background daemon is not running, so I "
                "cannot press keys. Start it with: sudo systemctl enable --now ydotool "
                "— or install wtype instead, which needs no daemon."
            )
        return pu.err(
            f"I could not send Control {letter.upper()}"
            f"{': ' + detail[:120] if detail else '.'}"
        )

    return {"status": "success"}


def _remember(text: str) -> None:
    """Record a clipboard value, ignoring blanks and consecutive duplicates."""
    text = (text or "").strip()
    if not text:
        return
    if _history and _history[-1] == text:
        return
    _history.append(text)


# ============================================================================
# READING AND WRITING THE SYSTEM CLIPBOARD
# ============================================================================
def read_clipboard() -> Dict[str, Any]:
    """Return the current clipboard text."""
    if IS_WINDOWS:
        res = pu.powershell("Get-Clipboard -Raw", timeout=10)
        if res.returncode != 0:
            return pu.err("I could not read the Windows clipboard.")
        text = (res.stdout or "").rstrip("\r\n")
    else:
        tool = pu.have("wl-paste", "xclip", "xsel")
        if not tool:
            return pu.missing_tool(
                "wl-clipboard", "sudo pacman -S wl-clipboard"
            )

        if tool == "wl-paste":
            # --no-newline stops wl-paste appending one that was never copied.
            res = pu.run(["wl-paste", "--no-newline"], timeout=8)
        elif tool == "xclip":
            res = pu.run(["xclip", "-selection", "clipboard", "-o"], timeout=8)
        else:
            res = pu.run(["xsel", "--clipboard", "--output"], timeout=8)

        if res.returncode != 0:
            # An empty clipboard is an error exit for wl-paste, not a failure.
            return {"status": "empty", "text": "", "message": "The clipboard is empty."}
        text = res.stdout or ""

    if not text.strip():
        return {"status": "empty", "text": "", "message": "The clipboard is empty."}

    _remember(text)
    preview = text if len(text) <= 200 else text[:200] + "…"
    return {
        "status": "success",
        "text": text,
        "preview": preview,
        "message": f"The clipboard has: {preview}",
    }


def write_clipboard(text: str) -> Dict[str, Any]:
    """Put text on the system clipboard."""
    if text is None:
        return pu.err("There was nothing to put on the clipboard.")

    if IS_WINDOWS:
        # Text goes in on stdin rather than being interpolated into the
        # script, so quotes and newlines in it cannot break out of the command.
        written = _windows_set_clipboard(text)
        if written.get("status") != "success":
            return written
    else:
        tool = pu.have("wl-copy", "xclip", "xsel")
        if not tool:
            return pu.missing_tool("wl-clipboard", "sudo pacman -S wl-clipboard")

        argv = {
            "wl-copy": ["wl-copy"],
            "xclip": ["xclip", "-selection", "clipboard"],
            "xsel": ["xsel", "--clipboard", "--input"],
        }[tool]

        result = _pipe_to(argv, text)
        if result.get("status") != "success":
            return result

    _remember(text)
    preview = text if len(text) <= 80 else text[:80] + "…"
    return pu.ok(f"Copied to the clipboard: {preview}", text=text)


def _pipe_to(argv: List[str], text: str) -> Dict[str, Any]:
    """
    Feed text to a command's stdin. Used for every clipboard writer.

    stderr is discarded rather than captured, which is load-bearing for
    wl-copy: it forks a background process to serve the clipboard until
    another client claims it, and that child inherits any pipe we open.
    Capturing stderr would mean waiting for a daemon that never exits, so the
    call would time out even though the copy had already succeeded.
    """
    import subprocess

    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        proc.communicate(text, timeout=8)
        if proc.returncode != 0:
            return pu.err(f"Could not write to the clipboard (exit {proc.returncode}).")
        return {"status": "success"}
    except subprocess.TimeoutExpired:
        proc.kill()
        return pu.err("The clipboard tool did not respond.")
    except Exception as e:
        return pu.err(f"Could not write to the clipboard: {e}")


def _windows_set_clipboard(text: str) -> Dict[str, Any]:
    return _pipe_to(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", "$input | Set-Clipboard"],
        text,
    )


# ============================================================================
# "COPY THAT" — act on the current on-screen selection
# ============================================================================
def copy_selection() -> Dict[str, Any]:
    """
    Send Ctrl+C to the focused window, then read what landed on the clipboard.

    This is what "copy that" means: the user is looking at something selected
    and wants it captured. It needs a tool that can synthesise keystrokes,
    which is the one part of clipboard control that is not universally
    available — so a missing tool is reported clearly.
    """
    # 46 is the Linux input keycode for 'c'.
    sent = _send_keystroke("c", 46)
    if sent.get("status") != "success":
        return sent

    # The target application needs a moment to service the copy.
    import time

    time.sleep(0.25)

    current = read_clipboard()
    if current.get("status") == "success":
        return pu.ok(f"Copied: {current['preview']}", text=current["text"])
    return {
        "status": "empty",
        "message": "I sent the copy command but nothing landed on the clipboard. Was anything selected?",
    }


def paste_selection() -> Dict[str, Any]:
    """Send Ctrl+V to the focused window. 47 is the keycode for 'v'."""
    sent = _send_keystroke("v", 47)
    if sent.get("status") != "success":
        return sent
    return pu.ok("Pasted.")


# ============================================================================
# "PASTE LAST THING" — replay from JARVIS's own history
# ============================================================================
def paste_last(offset: int = 1, auto_paste: bool = True) -> Dict[str, Any]:
    """
    Put a remembered value back on the clipboard and paste it.

    offset 1 is the most recent remembered item, 2 the one before it, and so
    on. Reading the live clipboard first means something copied outside JARVIS
    is still "the last thing" from the user's point of view.
    """
    read_clipboard()  # fold anything copied elsewhere into the history

    if not _history:
        return {
            "status": "empty",
            "message": "I have not seen anything on the clipboard yet, so there is nothing to paste.",
        }

    offset = max(1, offset)
    if offset > len(_history):
        return {
            "status": "error",
            "message": (
                f"I only remember the last {len(_history)} clipboard "
                f"item{'s' if len(_history) != 1 else ''}."
            ),
        }

    value = list(_history)[-offset]

    written = write_clipboard(value)
    if written.get("status") != "success":
        return written

    if auto_paste:
        pasted = paste_selection()
        preview = value if len(value) <= 80 else value[:80] + "…"
        if pasted.get("status") == "success":
            return pu.ok(f"Pasted: {preview}", text=value)
        # The clipboard is loaded even if the keystroke could not be sent, so
        # say that rather than reporting a flat failure.
        return {
            "status": "partial",
            "text": value,
            "message": f"It is on the clipboard — press Control V to paste it: {preview}",
        }

    preview = value if len(value) <= 80 else value[:80] + "…"
    return pu.ok(f"Ready to paste: {preview}", text=value)


def get_history() -> Dict[str, Any]:
    """The remembered clipboard values, most recent last."""
    items = list(_history)
    return {
        "status": "success",
        "count": len(items),
        "items": [i if len(i) <= 120 else i[:120] + "…" for i in items],
        "message": (
            f"I remember {len(items)} clipboard item{'s' if len(items) != 1 else ''}."
            if items
            else "I have not seen anything on the clipboard yet."
        ),
    }


def clear_history() -> Dict[str, Any]:
    _history.clear()
    return pu.ok("Cleared my clipboard history.")
