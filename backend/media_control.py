"""
JARVIS MEDIA CONTROL — play, pause, skip, and report what is playing.

Linux goes through MPRIS, the D-Bus standard that Spotify, VLC, Firefox,
Chrome and most Linux players implement. `playerctl` is the command-line
client for it. Nothing else on Linux gives you one command that works across
every player, so when playerctl is missing the feature says so and names the
package rather than silently doing nothing.

Windows has no MPRIS. It does honour the dedicated media virtual-keys, which
the SystemMediaTransportControls layer routes to whichever app currently owns
playback — the same thing that happens when you tap the play key on a
keyboard. That covers play/pause/next/previous; reading track metadata needs
WinRT and is handled separately.
"""

from typing import Any, Dict, List, Optional

import platform_utils as pu
from platform_utils import IS_WINDOWS

PLAYERCTL_HINT = "sudo pacman -S playerctl"

# Media virtual-key codes. Windows routes these to the active media session.
_VK_MEDIA_NEXT = 0xB0
_VK_MEDIA_PREV = 0xB1
_VK_MEDIA_STOP = 0xB2
_VK_MEDIA_PLAY_PAUSE = 0xB3


# ============================================================================
# LINUX  (MPRIS via playerctl)
# ============================================================================
def _playerctl(args: List[str], player: str = "") -> Optional[str]:
    """
    Run a playerctl command. Returns stdout, or None when it fails.

    `-p` targets one player by name; without it playerctl picks the most
    recently active one, which is what you want for a bare "pause".
    """
    if not pu.have("playerctl"):
        return None

    argv = ["playerctl"]
    if player:
        argv += ["-p", player]
    argv += args

    res = pu.run(argv, timeout=8)
    if res.returncode != 0:
        return None
    return (res.stdout or "").strip()


# ============================================================================
# LINUX FALLBACK  (Caelestia shell MPRIS IPC)
#
# The Caelestia rice already speaks MPRIS through its own shell, so on a
# Caelestia desktop media control works even when playerctl was never
# installed. Same protocol underneath, different client.
# ============================================================================
def _caelestia_mpris(*args: str) -> Optional[str]:
    """Call a Caelestia mpris IPC function. None means it is unavailable."""
    if not pu.have("caelestia"):
        return None

    res = pu.run(["caelestia", "shell", "mpris", *args], timeout=8)
    if res.returncode != 0:
        return None
    return (res.stdout or "").strip()


def _caelestia_available() -> bool:
    """True when the Caelestia shell is running and has a media player."""
    return _caelestia_mpris("list") is not None


def _caelestia_media(command: str) -> Dict[str, Any]:
    functions = {
        "play": ("play", "Playing."),
        "pause": ("pause", "Paused."),
        "toggle": ("playPause", "Toggled playback."),
        "next": ("next", "Skipped to the next track."),
        "previous": ("previous", "Went back to the previous track."),
        "stop": ("stop", "Stopped playback."),
    }

    if command not in functions:
        return pu.err(f"I do not know the media command '{command}'.")

    function, spoken = functions[command]
    if _caelestia_mpris(function) is None:
        return {
            "status": "no_player",
            "message": "I could not find anything playing. Start a track and try again.",
        }

    if command in ("next", "previous", "play", "toggle"):
        title = _caelestia_mpris("getActive", "trackTitle")
        if title:
            spoken = f"{spoken} Now playing {title}."

    return pu.ok(spoken, command=command)


def _caelestia_now_playing() -> Dict[str, Any]:
    players = _caelestia_mpris("list")
    if players is None:
        return {"status": "no_player", "message": "Nothing is playing right now."}

    title = _caelestia_mpris("getActive", "trackTitle") or ""
    artist = _caelestia_mpris("getActive", "trackArtist") or ""
    album = _caelestia_mpris("getActive", "trackAlbum") or ""
    source = _caelestia_mpris("getActive", "identity") or ""
    playing = (_caelestia_mpris("getActive", "isPlaying") or "").lower() == "true"

    if not title:
        return {"status": "no_player", "message": "Nothing is playing right now."}

    verb = "Playing" if playing else "Paused"
    sentence = f"{verb} {title} by {artist}." if artist else f"{verb} {title}."
    if source and not artist:
        sentence = f"{verb} {title} in {source}."

    return {
        "status": "success",
        "playing": playing,
        "title": title,
        "artist": artist,
        "album": album,
        "player": source,
        "message": sentence,
    }


def _linux_media(command: str, player: str = "") -> Dict[str, Any]:
    if not pu.have("playerctl"):
        # No playerctl, but a Caelestia desktop can still do this.
        if _caelestia_available():
            return _caelestia_media(command)
        return pu.missing_tool("playerctl", PLAYERCTL_HINT)

    verbs = {
        "play": (["play"], "Playing."),
        "pause": (["pause"], "Paused."),
        "toggle": (["play-pause"], "Toggled playback."),
        "next": (["next"], "Skipped to the next track."),
        "previous": (["previous"], "Went back to the previous track."),
        "stop": (["stop"], "Stopped playback."),
    }

    if command not in verbs:
        return pu.err(f"I do not know the media command '{command}'.")

    args, spoken = verbs[command]
    result = _playerctl(args, player)

    if result is None:
        # playerctl exists but the command failed — almost always because
        # nothing is playing, which deserves a clearer sentence than "error".
        return {
            "status": "no_player",
            "message": "I could not find anything playing. Start a track and try again.",
        }

    # Name the track when moving between them, so the reply is useful aloud.
    if command in ("next", "previous", "play", "toggle"):
        now = _linux_now_playing(player)
        if now.get("status") == "success" and now.get("title"):
            spoken = f"{spoken} Now playing {now['title']}."

    return pu.ok(spoken, command=command)


def _linux_now_playing(player: str = "") -> Dict[str, Any]:
    if not pu.have("playerctl"):
        if _caelestia_available():
            return _caelestia_now_playing()
        return pu.missing_tool("playerctl", PLAYERCTL_HINT)

    status = _playerctl(["status"], player)
    if status is None:
        return {
            "status": "no_player",
            "message": "Nothing is playing right now.",
        }

    title = _playerctl(["metadata", "xesam:title"], player) or ""
    artist = _playerctl(["metadata", "xesam:artist"], player) or ""
    album = _playerctl(["metadata", "xesam:album"], player) or ""
    source = _playerctl(["-l"], "") or ""
    source = source.splitlines()[0] if source else ""

    if not title:
        return {
            "status": "success",
            "playing": status.lower() == "playing",
            "message": f"Playback is {status.lower()}, but the player is not reporting a track name.",
        }

    if artist:
        sentence = f"{status} {title} by {artist}."
    else:
        sentence = f"{status} {title}."

    return {
        "status": "success",
        "playing": status.lower() == "playing",
        "title": title,
        "artist": artist,
        "album": album,
        "player": source,
        "message": sentence,
    }


# ============================================================================
# WINDOWS  (media virtual-keys + WinRT session metadata)
# ============================================================================
def _press_media_key(vk: int) -> bool:
    try:
        import ctypes

        user32 = ctypes.windll.user32
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 0x0002, 0)  # KEYEVENTF_KEYUP
        return True
    except Exception as e:
        print(f"Media key injection failed: {e}")
        return False


def _windows_media(command: str, player: str = "") -> Dict[str, Any]:
    keys = {
        # Windows exposes one play/pause toggle rather than separate keys, so
        # "play" and "pause" both map to it. The spoken reply still matches
        # what was asked for.
        "play": (_VK_MEDIA_PLAY_PAUSE, "Playing."),
        "pause": (_VK_MEDIA_PLAY_PAUSE, "Paused."),
        "toggle": (_VK_MEDIA_PLAY_PAUSE, "Toggled playback."),
        "next": (_VK_MEDIA_NEXT, "Skipped to the next track."),
        "previous": (_VK_MEDIA_PREV, "Went back to the previous track."),
        "stop": (_VK_MEDIA_STOP, "Stopped playback."),
    }

    if command not in keys:
        return pu.err(f"I do not know the media command '{command}'.")

    vk, spoken = keys[command]
    if not _press_media_key(vk):
        return pu.err("I could not reach the Windows media controls.")

    return pu.ok(spoken, command=command)


def _windows_now_playing(player: str = "") -> Dict[str, Any]:
    """Read the current track from the Windows media session (WinRT)."""
    script = """
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media,ContentType=WindowsRuntime] | Out-Null
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$session = $mgr.GetCurrentSession()
if (-not $session) { Write-Output 'NOSESSION'; exit }
$props = Await ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
$status = $session.GetPlaybackInfo().PlaybackStatus
Write-Output "TITLE=$($props.Title)"
Write-Output "ARTIST=$($props.Artist)"
Write-Output "ALBUM=$($props.AlbumTitle)"
Write-Output "STATUS=$status"
"""
    res = pu.powershell(script, timeout=20)
    output = res.stdout or ""

    if "NOSESSION" in output or res.returncode != 0:
        return {"status": "no_player", "message": "Nothing is playing right now."}

    fields = {}
    for line in output.splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            fields[key.strip()] = value.strip()

    title = fields.get("TITLE", "")
    artist = fields.get("ARTIST", "")
    state = fields.get("STATUS", "")
    playing = state.lower() == "playing"

    if not title:
        return {"status": "no_player", "message": "Nothing is playing right now."}

    verb = "Playing" if playing else "Paused"
    sentence = f"{verb} {title} by {artist}." if artist else f"{verb} {title}."

    return {
        "status": "success",
        "playing": playing,
        "title": title,
        "artist": artist,
        "album": fields.get("ALBUM", ""),
        "message": sentence,
    }


# ============================================================================
# PUBLIC API
# ============================================================================
def media_command(command: str, player: str = "") -> Dict[str, Any]:
    """
    Run one transport command: play, pause, toggle, next, previous, stop.

    `player` optionally targets a named player on Linux ("spotify", "vlc");
    Windows always addresses whichever app owns the media session.
    """
    command = (command or "").strip().lower()
    if IS_WINDOWS:
        return _windows_media(command, player)
    return _linux_media(command, player)


def now_playing(player: str = "") -> Dict[str, Any]:
    """What is playing right now, as a spoken sentence plus structured fields."""
    if IS_WINDOWS:
        return _windows_now_playing(player)
    return _linux_now_playing(player)


def list_players() -> Dict[str, Any]:
    """Which media players are currently available to control (Linux only)."""
    if IS_WINDOWS:
        return pu.ok(
            "On Windows I control whichever app currently owns playback.",
            players=[],
        )

    if not pu.have("playerctl"):
        listing = _caelestia_mpris("list")
        if listing is not None:
            # The shell reports one line per player, with duplicates when an
            # app registers more than one MPRIS name (Chrome does this).
            names = list(dict.fromkeys(p.strip() for p in listing.splitlines() if p.strip()))
            if not names:
                return {"status": "no_player", "players": [], "message": "No media players are running."}
            return pu.ok("I can control " + ", ".join(names) + ".", players=names)
        return pu.missing_tool("playerctl", PLAYERCTL_HINT)

    output = _playerctl(["-l"])
    players = [p for p in (output or "").splitlines() if p.strip()]

    if not players:
        return {"status": "no_player", "players": [], "message": "No media players are running."}

    return pu.ok(
        "I can control " + ", ".join(players) + ".",
        players=players,
    )
