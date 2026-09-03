"""
JARVIS CAPABILITIES REGISTRY.

Single source of truth for the "What I can do" panel. The frontend renders
whatever this file returns, so adding a feature here is what makes it appear in
the UI — there is no second list to keep in sync.

Two fields drive how an entry is presented:

  * platforms — which operating systems the feature exists on. An entry the
    current machine cannot run is still listed, but marked, so the panel tells
    you what is unavailable rather than silently hiding it.
  * requires  — external tools the feature needs. Checked live against the
    system, so a capability that will fail is flagged in the panel instead of
    only when spoken.
"""

from typing import List, Dict, Any

import platform_utils as pu

ALL = ["linux", "windows"]

CAPABILITIES: List[Dict[str, Any]] = [
    # ---------------------------------------------------------------- chat
    {
        "id": "general_chat",
        "category": "Conversation",
        "icon": "message-circle",
        "title": "Answer questions",
        "description": "General knowledge, explanations, and conversation with memory of what we discussed.",
        "examples": ["What is Hyprland?", "Explain systemd timers"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "multilingual",
        "category": "Conversation",
        "icon": "languages",
        "title": "Urdu, Hindi & English",
        "description": (
            "Speak or type in any mix of Urdu, Hindi and English — including Roman script. "
            "Commands work in all of them, and I reply in whichever mix you used."
        ),
        "examples": ["awaz thora kam karo", "mausam kaisa hai"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "wake_word",
        "category": "Conversation",
        "icon": "ear",
        "title": "Wake word listening",
        "description": (
            "Say \"wake up Jarvis\" and the mic opens and stays open; say \"stop\" and it "
            "closes. Clicking the mic still works exactly as before."
        ),
        "examples": ["Wake up Jarvis", "Jarvis, what's the battery?"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "dnd",
        "category": "Conversation",
        "icon": "bell-off",
        "title": "Do not disturb",
        "description": (
            "Pause wake-word listening for a set time. Survives a restart, and the mic "
            "button still works if you need me sooner."
        ),
        "examples": ["Don't wake up for the next hour", "mujhe mat jagana"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "chat_history",
        "category": "Conversation",
        "icon": "history",
        "title": "Persistent history",
        "description": "Every conversation is saved locally, searchable, and survives a restart.",
        "examples": ["Search history for 'reminder'"],
        "platforms": ALL,
        "owner_only": False,
    },
    # -------------------------------------------------------------- vision
    {
        "id": "image_explain",
        "category": "Vision",
        "icon": "image",
        "title": "Explain an image",
        "description": "Upload, drag in, or paste an image and I'll describe what it shows in detail.",
        "examples": ["What is in this picture?"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "screen_describe",
        "category": "Vision",
        "icon": "monitor",
        "title": "Read my screen",
        "description": (
            "I take a screenshot and tell you what is on it — the app in focus, any error "
            "message, the text you are looking at."
        ),
        "examples": ["What's on my screen?", "meri screen pe kya hai"],
        "platforms": ALL,
        "requires": {"linux": ["grim"]},
        "owner_only": False,
    },
    # -------------------------------------------------------------- system
    {
        "id": "power",
        "category": "System Control",
        "icon": "power",
        "title": "Shut down / restart",
        "description": "Power off or reboot the machine. Always asks for confirmation first.",
        "examples": ["Shut down the PC", "computer band karo"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "volume",
        "category": "System Control",
        "icon": "volume-2",
        "title": "Volume",
        "description": "Turn the volume up or down, mute it, or set an exact level.",
        "examples": ["Volume up", "awaz kam karo"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "brightness",
        "category": "System Control",
        "icon": "sun",
        "title": "Brightness",
        "description": "Raise or lower screen brightness.",
        "examples": ["Brightness down", "roshni tez karo"],
        "platforms": ALL,
        "requires": {"linux": ["brightnessctl"]},
        "owner_only": False,
    },
    {
        "id": "wifi",
        "category": "System Control",
        "icon": "wifi",
        "title": "Wi-Fi",
        "description": "Check Wi-Fi status, turn the radio on or off, or connect to the strongest nearby network.",
        "examples": ["Is wifi on?", "connect to wifi", "wifi band karo"],
        "platforms": ALL,
        "requires": {"linux": ["nmcli"]},
        "owner_only": False,
    },
    {
        "id": "bluetooth",
        "category": "System Control",
        "icon": "bluetooth",
        "title": "Bluetooth",
        "description": "Check status, power on/off, and connect the nearest device on command.",
        "examples": ["Connect nearest bluetooth device"],
        "platforms": ALL,
        "requires": {"linux": ["bluetoothctl"]},
        "owner_only": False,
    },
    {
        "id": "battery",
        "category": "System Control",
        "icon": "battery-charging",
        "title": "Battery",
        "description": "Report charge percentage and whether you're plugged in.",
        "examples": ["Battery percentage", "battery kitni hai"],
        "platforms": ALL,
        "owner_only": False,
    },
    # --------------------------------------------------------------- media
    {
        "id": "media_control",
        "category": "Media",
        "icon": "play",
        "title": "Play / pause / skip",
        "description": (
            "Control Spotify, VLC, YouTube or any other player — play, pause, skip, and go back."
        ),
        "examples": ["Pause the music", "agla gaana"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "now_playing",
        "category": "Media",
        "icon": "music",
        "title": "What's playing",
        "description": "Name the track and artist currently playing.",
        "examples": ["What's playing?", "kya baj raha hai"],
        "platforms": ALL,
        "owner_only": False,
    },
    # ---------------------------------------------------------------- apps
    {
        "id": "app_open",
        "category": "Apps & Web",
        "icon": "app-window",
        "title": "Open / close apps",
        "description": "Launch or quit any installed application by name.",
        "examples": ["Open Firefox", "chrome kholo"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "google_search",
        "category": "Apps & Web",
        "icon": "search",
        "title": "Search the web",
        "description": (
            "I search the web, read the results, and tell you the answer with the sources "
            "named. Say \"open Google\" instead if you want the browser."
        ),
        "examples": ["Search for who invented the telephone", "Google best arch linux wallpapers"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "youtube",
        "category": "Apps & Web",
        # Lucide has no "youtube" glyph — using it left the card iconless and
        # logged a warning on every render.
        "icon": "video",
        "title": "YouTube search & close",
        "description": (
            "Open YouTube and search it by voice, then close just that tab when you're done — "
            "your other browser tabs stay open."
        ),
        "examples": ["Open YouTube and search lofi beats", "Close YouTube"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "weather",
        "category": "Apps & Web",
        "icon": "cloud-sun",
        "title": "Weather & forecast",
        "description": (
            "Current conditions or a multi-day forecast, for your location or any city you name."
        ),
        "examples": ["What's the weather today?", "Forecast for Lahore"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "whatsapp",
        "category": "Apps & Web",
        "icon": "message-square",
        "title": "WhatsApp — text & call",
        "description": (
            "Text a number (I always ask before sending), or open a voice or video call ready "
            "to connect. WhatsApp has no calling API, so the final tap is yours."
        ),
        "examples": ["Text +923001234567 saying I'm on my way", "WhatsApp video call +923001234567"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "news",
        "category": "Apps & Web",
        "icon": "newspaper",
        "title": "Latest news",
        "description": "Fetch current headlines on any topic you name.",
        "examples": ["News about AI", "khabrein sunao"],
        "platforms": ALL,
        "owner_only": False,
    },
    # ----------------------------------------------------------- clipboard
    {
        "id": "clipboard",
        "category": "Clipboard",
        "icon": "clipboard",
        "title": "Copy & paste by voice",
        "description": (
            "\"Copy that\" grabs whatever is selected on screen. \"Paste last thing\" replays "
            "from the clipboard history I keep, so you can go back more than one item."
        ),
        "examples": ["Copy that", "Paste last thing"],
        "platforms": ALL,
        "requires": {"linux": ["wl-copy"]},
        "owner_only": False,
    },
    # --------------------------------------------------------- files/tasks
    {
        "id": "folder_ops",
        "category": "Files & Tasks",
        "icon": "folder-plus",
        "title": "Create / delete folders",
        "description": "Make or remove directories in your home folder. Deletes always ask first.",
        "examples": ["Create folder projects/demo"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "folder_open",
        "category": "Files & Tasks",
        "icon": "folder-open",
        "title": "Open any folder",
        "description": (
            "Open a folder by name. I know the standard ones, and I search your home "
            "directory for anything else."
        ),
        "examples": ["Open Downloads", "Open my Projects folder"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "file_find",
        "category": "Files & Tasks",
        "icon": "file-search",
        "title": "Find & open files",
        "description": "Search your home directory by filename and open a match.",
        "examples": ["Find file resume.pdf"],
        "platforms": ALL,
        "owner_only": False,
    },
    {
        "id": "reminders",
        "category": "Files & Tasks",
        "icon": "alarm-clock",
        "title": "Reminders & alarms",
        "description": (
            "Natural-language reminders that alert you by voice and desktop notification. "
            "Stored in the database, so they survive a restart."
        ),
        "examples": ["Remind me in 20 minutes to check the oven"],
        "platforms": ALL,
        "owner_only": False,
    },
]


def _current_platform() -> str:
    if pu.IS_WINDOWS:
        return "windows"
    if pu.IS_LINUX:
        return "linux"
    return "other"


def _annotate(cap: Dict[str, Any]) -> Dict[str, Any]:
    """
    Add live availability to a capability entry.

    Copied rather than mutated so the registry itself stays pristine across
    requests — otherwise the first call would bake one machine's answers in.
    """
    entry = dict(cap)
    platform = _current_platform()
    platforms = cap.get("platforms", ALL)

    supported = platform in platforms
    missing: List[str] = []

    if supported:
        needed = (cap.get("requires") or {}).get(platform, [])
        missing = [tool for tool in needed if not pu.have(tool)]

    entry["available"] = supported and not missing
    entry["missing_tools"] = missing

    if not supported:
        entry["unavailable_reason"] = f"Not available on {pu.platform_name()}."
    elif missing:
        entry["unavailable_reason"] = (
            f"Needs {', '.join(missing)} — install it and this will work."
        )

    return entry


def get_capabilities(mode: str = "guest") -> List[Dict[str, Any]]:
    """Return the capability list visible to this mode, annotated for this machine."""
    visible = CAPABILITIES if mode == "owner" else [
        c for c in CAPABILITIES if not c.get("owner_only")
    ]
    return [_annotate(c) for c in visible]


def get_grouped_capabilities(mode: str = "guest") -> List[Dict[str, Any]]:
    """Same list, grouped by category, in registry order — ready to render as a menu."""
    grouped: List[Dict[str, Any]] = []
    index = {}
    for cap in get_capabilities(mode):
        category = cap["category"]
        if category not in index:
            index[category] = {"category": category, "items": []}
            grouped.append(index[category])
        index[category]["items"].append(cap)
    return grouped


def summary() -> Dict[str, Any]:
    """Counts for the panel header, and what is currently unavailable."""
    caps = get_capabilities("owner")
    unavailable = [
        {"title": c["title"], "reason": c.get("unavailable_reason", "")}
        for c in caps
        if not c["available"]
    ]
    return {
        "total": len(caps),
        "available": len(caps) - len(unavailable),
        "unavailable": unavailable,
        "platform": pu.platform_name(),
    }
