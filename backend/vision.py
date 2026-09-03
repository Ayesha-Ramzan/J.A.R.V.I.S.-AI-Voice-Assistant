"""
JARVIS SCREEN VISION — "what's on my screen?"

Takes a screenshot and hands it to the same vision model that explains
uploaded images, so both paths give the same quality of description.

Capture backends, in preference order:
  Linux/Wayland : grim (the native Wayland grabber, and what Hyprland uses)
  Linux/X11     : spectacle, scrot, maim, ImageMagick's import
  Windows       : PIL's ImageGrab, falling back to a .NET screen copy through
                  PowerShell so the feature works with no pip install at all.

Screenshots are written to a temporary file that is always removed, including
on failure — a picture of the user's whole desktop is not something to leave
lying around in /tmp.
"""

import base64
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import platform_utils as pu
from platform_utils import IS_WINDOWS

import llm

# The uploaded-image prompt describes a photo. A screenshot is a different
# thing: the useful answer names the app, reads the text, and says what state
# the interface is in, so it gets its own prompt.
SCREEN_PROMPT = (
    "This is a screenshot of the user's computer screen. Describe what is on it so "
    "someone who cannot see it understands the current state. Name the application or "
    "window in focus, read out the important visible text, and describe the layout, "
    "any dialogs, errors, notifications or highlighted items. If it shows code, a "
    "terminal or an error message, read the relevant part out precisely. Lead with the "
    "single most important thing on screen, then fill in detail. Plain prose, no "
    "markdown and no bullet points — this will be read aloud."
)


def _capture_linux(path: Path) -> Tuple[bool, str]:
    """Grab the screen on Linux. Returns (ok, message-if-failed)."""
    # grim is the Wayland-native grabber and the right first choice under
    # Hyprland. The X11 tools below only work on an X session.
    if pu.have("grim"):
        res = pu.run(["grim", str(path)], timeout=20)
        if res.returncode == 0 and path.exists() and path.stat().st_size > 0:
            return True, ""
        detail = (res.stderr or "").strip()
        # Fall through to the X11 tools rather than giving up: grim exists on
        # some X sessions too, where it cannot work.
        if not pu.have("spectacle", "scrot", "maim", "import"):
            return False, f"grim could not capture the screen. {detail[:120]}".strip()

    if pu.have("spectacle"):
        # -b background, -n no notification, -f full screen, -o output file.
        res = pu.run(["spectacle", "-b", "-n", "-f", "-o", str(path)], timeout=25)
        if res.returncode == 0 and path.exists() and path.stat().st_size > 0:
            return True, ""

    if pu.have("scrot"):
        res = pu.run(["scrot", "-o", str(path)], timeout=20)
        if res.returncode == 0 and path.exists() and path.stat().st_size > 0:
            return True, ""

    if pu.have("maim"):
        res = pu.run(["maim", str(path)], timeout=20)
        if res.returncode == 0 and path.exists() and path.stat().st_size > 0:
            return True, ""

    if pu.have("import"):
        res = pu.run(["import", "-window", "root", str(path)], timeout=20)
        if res.returncode == 0 and path.exists() and path.stat().st_size > 0:
            return True, ""

    return False, (
        "I have no screenshot tool available. Install grim for Wayland "
        "(sudo pacman -S grim) and I will be able to see your screen."
    )


_WINDOWS_CAPTURE_SCRIPT = """
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bmp = New-Object System.Drawing.Bitmap($bounds.Width, $bounds.Height)
$graphics = [System.Drawing.Graphics]::FromImage($bmp)
$graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
$bmp.Save('{path}', [System.Drawing.Imaging.ImageFormat]::Png)
$graphics.Dispose()
$bmp.Dispose()
Write-Output 'OK'
"""


def _capture_windows(path: Path) -> Tuple[bool, str]:
    """Grab the screen on Windows, preferring Pillow when it is installed."""
    try:
        from PIL import ImageGrab

        # all_screens captures a multi-monitor desktop, not just the primary.
        image = ImageGrab.grab(all_screens=True)
        image.save(str(path), "PNG")
        if path.exists() and path.stat().st_size > 0:
            return True, ""
    except ImportError:
        pass  # no Pillow — use the .NET path below
    except Exception as e:
        print(f"Pillow screen capture failed: {e}")

    # System.Drawing ships with Windows, so this needs nothing installed.
    script = _WINDOWS_CAPTURE_SCRIPT.format(path=str(path).replace("'", "''"))
    res = pu.powershell(script, timeout=30)

    if "OK" in (res.stdout or "") and path.exists() and path.stat().st_size > 0:
        return True, ""

    return False, "I could not capture the screen: " + ((res.stderr or "").strip()[:140] or "unknown error")


# A full-resolution desktop screenshot is expensive in vision tokens — a
# 1920x1080 PNG costs roughly 4,500, which alone nearly exhausts a Groq free
# tier's 8,000-per-minute budget and makes two questions in a row fail.1600px
# on the long edge keeps on-screen text comfortably legible while cutting the
# cost substantially.
MAX_EDGE_PX = 1600


def _downscale(data: bytes) -> bytes:
    """
    Shrink a screenshot before sending it to a vision model.

    Shares llm.shrink_image with the upload path so both behave identically —
    there is no reason a pasted screenshot and a captured one should be
    resized differently.
    """
    shrunk, _ = llm.shrink_image(data, MAX_EDGE_PX)
    return shrunk


def capture_screen() -> Dict[str, Any]:
    """
    Take a screenshot and return its bytes.

    The caller is responsible for nothing — the temporary file is cleaned up
    here regardless of outcome.
    """
    handle, temp_name = tempfile.mkstemp(prefix="jarvis_screen_", suffix=".png")
    os.close(handle)  # the capture tools want to open the path themselves
    path = Path(temp_name)

    try:
        if IS_WINDOWS:
            captured, message = _capture_windows(path)
        elif pu.IS_LINUX:
            captured, message = _capture_linux(path)
        else:
            return pu.unsupported("Screen capture")

        if not captured:
            return pu.err(message)

        data = path.read_bytes()
        if not data:
            return pu.err("The screenshot came out empty.")

        data = _downscale(data)

        return {
            "status": "success",
            "bytes": data,
            # Downscaling re-encodes as JPEG, so the type is whatever came
            # back rather than the PNG the capture tool originally wrote.
            "media_type": "image/jpeg" if data[:2] == b"\xff\xd8" else "image/png",
            "size_kb": round(len(data) / 1024, 1),
            "message": f"Captured the screen ({round(len(data) / 1024)} KB).",
        }
    except Exception as e:
        return pu.err(f"Screen capture failed: {e}")
    finally:
        # A picture of the whole desktop should not outlive the request.
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass


def describe_screen(question: str = "") -> Dict[str, Any]:
    """
    Capture the screen and explain what is on it.

    `question` lets "what does this error say?" ask something specific rather
    than getting the generic description.
    """
    shot = capture_screen()
    if shot.get("status") != "success":
        return shot

    if not pu.is_online():
        return pu.offline_message("look at your screen — the vision model needs the internet")

    prompt = SCREEN_PROMPT
    if question.strip():
        prompt = (
            f"{SCREEN_PROMPT}\n\nThe user specifically asked: \"{question.strip()}\" "
            "Answer that directly first, then add any context that helps."
        )

    description = _describe_bytes(shot["bytes"], prompt, shot.get("media_type", "image/png"))

    return {
        "status": "success",
        "description": description,
        "message": description,
        "size_kb": shot["size_kb"],
    }


def _describe_bytes(image_bytes: bytes, prompt: str, media_type: str = "image/png") -> str:
    """
    Send image bytes to the configured vision model.

    Reuses llm.describe_image so screenshots go through exactly the same
    provider chain, keys and fallback order as uploaded images — only the
    prompt differs.
    """
    size_mb = len(image_bytes) / (1024 * 1024)
    if size_mb > 5:
        return (
            f"The screenshot is {size_mb:.1f} megabytes, which is larger than the vision "
            "model accepts. Try again on a smaller display or a single monitor."
        )

    encoded = base64.standard_b64encode(image_bytes).decode("utf-8")
    result = llm.describe_image(encoded, media_type, prompt)

    if result:
        return result

    return (
        "I captured your screen, but I have no vision-capable model connected. "
        "Add ANTHROPIC_API_KEY to backend/.env, or set GROQ_API_KEY with a vision "
        "model, and I will be able to describe it."
    )
