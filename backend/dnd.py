"""
JARVIS DO NOT DISTURB.

"Jarvis, don't wake up for the next hour" has to survive a page refresh and a
backend restart, otherwise reloading the tab silently un-mutes the assistant.
So the state lives in a small JSON file next to the backend rather than in
memory, and it stores an absolute expiry timestamp rather than a countdown —
a duration would quietly restart every time the process did.

The frontend polls is_active() and stops reacting to the wake word while it
is true. The mic itself keeps working when clicked: DND silences the *wake
word*, not the assistant, so a deliberate click is still honoured. That is the
distinction the feature is for — you are asking not to be listened to
passively, not asking to lose the ability to talk.
"""

import datetime
import json
import re
from pathlib import Path
from typing import Any, Dict, Optional

import platform_utils as pu

STATE_FILE = Path(__file__).parent / ".jarvis_dnd.json"

# Spoken durations, mapped to minutes. Anything longer than a working day is
# almost certainly a misheard number rather than a real request.
MAX_MINUTES = 12 * 60

_UNIT_MINUTES = {
    "second": 1 / 60,
    "seconds": 1 / 60,
    "sec": 1 / 60,
    "minute": 1,
    "minutes": 1,
    "min": 1,
    "mins": 1,
    "hour": 60,
    "hours": 60,
    "hr": 60,
    "hrs": 60,
}

# Spelled-out numbers, because speech recognition writes "half an hour" and
# "twenty minutes" rather than digits.
_WORD_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15,
    "twenty": 20, "thirty": 30, "forty": 40, "forty five": 45, "fortyfive": 45,
    "forty-five": 45, "fifty": 50, "sixty": 60, "half": 0.5,
}


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _read_state() -> Dict[str, Any]:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text())
    except (json.JSONDecodeError, OSError):
        # A corrupt state file must not mean a permanently deaf assistant.
        return {}


def _write_state(state: Dict[str, Any]) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state))
    except OSError as e:
        print(f"Could not persist do-not-disturb state: {e}")


def parse_duration(text: str) -> Optional[int]:
    """
    Pull a duration in minutes out of a spoken phrase.

    Handles "for the next hour", "for 20 minutes", "half an hour", "an hour
    and a half". Returns None when no duration is present, which the caller
    turns into a sensible default rather than an error.
    """
    if not text:
        return None

    lowered = text.lower()

    # "an hour and a half" / "one and a half hours"
    if re.search(r"\b(an?|one)\s+hour\s+and\s+a\s+half\b", lowered) or re.search(
        r"\bone\s+and\s+a\s+half\s+hours?\b", lowered
    ):
        return 90

    # "half an hour"
    if re.search(r"\bhalf\s+an?\s+hour\b", lowered):
        return 30

    # Digits: "for 20 minutes", "2 hours"
    match = re.search(r"(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b", lowered)
    if match:
        amount = float(match.group(1))
        unit = match.group(2).rstrip(".")
        minutes = amount * _UNIT_MINUTES.get(unit, 1)
        return max(1, min(round(minutes), MAX_MINUTES))

    # Words: "for twenty minutes", "for the next hour"
    word_pattern = "|".join(sorted(_WORD_NUMBERS, key=len, reverse=True))
    match = re.search(
        rf"\b({word_pattern})\s+(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b", lowered
    )
    if match:
        amount = _WORD_NUMBERS[match.group(1)]
        unit = match.group(2).rstrip(".")
        minutes = amount * _UNIT_MINUTES.get(unit, 1)
        return max(1, min(round(minutes), MAX_MINUTES))

    # "for the next hour" with no number attached.
    if re.search(r"\bnext\s+hour\b", lowered):
        return 60
    if re.search(r"\bhour\b", lowered):
        return 60
    if re.search(r"\bminutes?\b", lowered):
        return 15

    return None


def is_active() -> bool:
    """True while wake-word detection should stay paused."""
    state = _read_state()
    expiry = state.get("until")
    if not expiry:
        return False

    try:
        until = datetime.datetime.fromisoformat(expiry)
    except (ValueError, TypeError):
        return False

    if until <= _now():
        # Expired: clear it so the file does not accumulate stale state.
        _write_state({})
        return False

    return True


def status() -> Dict[str, Any]:
    """Current DND state, with the remaining time for the UI to display."""
    if not is_active():
        return {
            "status": "success",
            "active": False,
            "remaining_minutes": 0,
            "message": "Do not disturb is off — I am listening for the wake word.",
        }

    state = _read_state()
    until = datetime.datetime.fromisoformat(state["until"])
    remaining = max(0, round((until - _now()).total_seconds() / 60))

    return {
        "status": "success",
        "active": True,
        "until": state["until"],
        "remaining_minutes": remaining,
        "message": (
            f"Do not disturb is on for another {remaining} "
            f"minute{'s' if remaining != 1 else ''}."
        ),
    }


def enable(minutes: int = 60, reason: str = "") -> Dict[str, Any]:
    """
    Pause wake-word detection for a while.

    The reply deliberately does not contain the wake word, because it is
    spoken aloud through speakers the mic can hear — saying "Jarvis" here
    would risk waking the very session that was just asked to go quiet.
    """
    minutes = max(1, min(int(minutes or 60), MAX_MINUTES))
    until = _now() + datetime.timedelta(minutes=minutes)

    _write_state({
        "until": until.isoformat(),
        "minutes": minutes,
        "reason": reason,
        "set_at": _now().isoformat(),
    })

    if minutes >= 120 and minutes % 60 == 0:
        spoken = f"{minutes // 60} hours"
    elif minutes == 60:
        spoken = "an hour"
    elif minutes > 60:
        hours, rest = divmod(minutes, 60)
        spoken = f"{hours} hour{'s' if hours != 1 else ''} and {rest} minutes"
    else:
        spoken = f"{minutes} minute{'s' if minutes != 1 else ''}"

    return {
        "status": "success",
        "active": True,
        "until": until.isoformat(),
        "remaining_minutes": minutes,
        "message": (
            f"Going quiet for {spoken}. I will not respond to the wake word until then — "
            "click the mic if you need me sooner."
        ),
    }


def disable() -> Dict[str, Any]:
    """Resume wake-word detection immediately."""
    was_active = is_active()
    _write_state({})

    return {
        "status": "success",
        "active": False,
        "remaining_minutes": 0,
        "message": (
            "I am listening again." if was_active else "I was already listening."
        ),
    }


def sync_desktop_dnd(enabled: bool) -> Dict[str, Any]:
    """
    Mirror the state into the desktop's own notification DND, when there is one.

    Best-effort and non-fatal: JARVIS going quiet is the actual feature, and
    silencing desktop notifications too is a bonus on a rice that supports it.
    """
    if not pu.IS_LINUX or not pu.have("caelestia"):
        return {"status": "skipped", "message": "No desktop DND integration available."}

    function = "enableDnd" if enabled else "disableDnd"
    res = pu.run(["caelestia", "shell", "notifs", function], timeout=8)

    if res.returncode != 0:
        return {"status": "skipped", "message": "The desktop shell did not accept the DND change."}
    return {"status": "success", "message": f"Desktop notifications {'silenced' if enabled else 'restored'}."}
