"""
JARVIS SYSTEM CONTROL — volume, brightness, Wi-Fi, Bluetooth, battery, power.

Every capability here exists twice: once for Linux and once for Windows. The
public function at the bottom of each section picks the right one, so callers
(router.py, main.py) never branch on the operating system themselves.

The Linux implementations are the originals, unchanged. The Windows ones are
written to need nothing installed beyond what ships with the OS — media-key
injection through the Win32 API for volume, WMI for brightness and battery,
netsh and the WinRT radio API for Wi-Fi and Bluetooth.
"""

import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Dict, Any, List, Optional

import platform_utils as pu
from platform_utils import IS_WINDOWS, IS_LINUX


def _linux_volume_level() -> Dict[str, Any]:
    """Current sink volume as a 0-100 percentage, plus mute state, for the HUD."""
    try:
        vol = subprocess.run(
            ["pactl", "get-sink-volume", "@DEFAULT_SINK@"], capture_output=True, text=True, timeout=5
        )
        match = re.search(r"(\d+)%", vol.stdout)
        level = int(match.group(1)) if match else None

        mute = subprocess.run(
            ["pactl", "get-sink-mute", "@DEFAULT_SINK@"], capture_output=True, text=True, timeout=5
        )
        muted = "yes" in mute.stdout.lower()

        return {"level": level, "muted": muted}
    except Exception:
        return {"level": None, "muted": None}


def _linux_volume_control(action: str, value: str = "10%") -> Dict[str, Any]:
    """
    Adjust system volume on Arch Linux using pactl or amixer.
    """
    try:
        if action == "up":
            cmd = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"+{value}"]
        elif action == "down":
            cmd = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"-{value}"]
        elif action == "mute":
            cmd = ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"]
        else:
            return {"status": "error", "message": f"Unknown volume action: {action}"}

        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            # Fallback to amixer
            if action == "up":
                cmd = ["amixer", "set", "Master", f"{value}+"]
            elif action == "down":
                cmd = ["amixer", "set", "Master", f"{value}-"]
            elif action == "mute":
                cmd = ["amixer", "set", "Master", "toggle"]
            res = subprocess.run(cmd, capture_output=True, text=True)

        result = {"status": "success", "action": action, "output": res.stdout.strip() or "Volume adjusted."}
        result.update(_linux_volume_level())
        return result
    except Exception as e:
        return {"status": "error", "message": str(e)}


def _linux_brightness_level() -> Dict[str, Any]:
    """Current display brightness as a 0-100 percentage, for the HUD."""
    try:
        current = subprocess.run(["brightnessctl", "get"], capture_output=True, text=True, timeout=5)
        maximum = subprocess.run(["brightnessctl", "max"], capture_output=True, text=True, timeout=5)
        cur_val = int(current.stdout.strip())
        max_val = int(maximum.stdout.strip())
        level = round(cur_val / max_val * 100) if max_val else None
        return {"level": level}
    except Exception:
        return {"level": None}


def _linux_brightness_control(action: str, value: str = "10%") -> Dict[str, Any]:
    """
    Adjust display brightness on Arch Linux (Hyprland friendly) using brightnessctl.
    """
    try:
        if action == "up":
            cmd = ["brightnessctl", "set", f"+{value}"]
        elif action == "down":
            cmd = ["brightnessctl", "set", f"{value}-"]
        else:
            cmd = ["brightnessctl", "set", value]

        res = subprocess.run(cmd, capture_output=True, text=True)
        result = {"status": "success", "action": action, "output": res.stdout.strip() or "Brightness adjusted."}
        result.update(_linux_brightness_level())
        return result
    except Exception as e:
        return {"status": "error", "message": str(e)}


def _linux_shutdown(confirm: bool = False) -> Dict[str, Any]:
    """
    Triggers Arch Linux system shutdown ('systemctl poweroff') ONLY if confirm is True.
    """
    if not confirm:
        return {
            "status": "confirmation_required",
            "message": "Are you sure you want to shut down your system? Please confirm to proceed.",
            "confirm_needed": True
        }

    try:
        # Execute Arch Linux systemctl poweroff
        cmd = ["systemctl", "poweroff"]
        subprocess.Popen(cmd)
        return {"status": "success", "message": "System shutdown initiated via systemctl poweroff."}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def _linux_restart(confirm: bool = False) -> Dict[str, Any]:
    """
    Reboots the machine ('systemctl reboot') ONLY if confirm is True.
    """
    if not confirm:
        return {
            "status": "confirmation_required",
            "message": "Are you sure you want to restart your system? Please confirm to proceed.",
            "confirm_needed": True,
        }

    try:
        subprocess.Popen(["systemctl", "reboot"])
        return {"status": "success", "message": "System restart initiated via systemctl reboot."}
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ============================================================================
# BATTERY
# ============================================================================
def _linux_battery_status() -> Dict[str, Any]:
    """
    Reads charge and charging state straight from sysfs — no extra dependency,
    and it works the same under Hyprland as under any other session.
    """
    power_supply = Path("/sys/class/power_supply")
    if not power_supply.exists():
        return {"status": "error", "message": "No power supply information is available."}

    batteries = sorted(
        p for p in power_supply.iterdir() if p.name.upper().startswith("BAT")
    )
    if not batteries:
        return {
            "status": "no_battery",
            "message": "This machine has no battery — it runs on AC power.",
        }

    battery = batteries[0]
    try:
        capacity = int((battery / "capacity").read_text().strip())
    except Exception:
        return {"status": "error", "message": "Could not read the battery level."}

    try:
        state = (battery / "status").read_text().strip()
    except Exception:
        state = "Unknown"

    charging = state.lower() in ("charging", "full")
    if state.lower() == "full":
        phrase = f"Battery is at {capacity} percent and fully charged."
    elif charging:
        phrase = f"Battery is at {capacity} percent and charging."
    else:
        phrase = f"Battery is at {capacity} percent and discharging."
        if capacity <= 15:
            phrase += " You may want to plug in."

    return {
        "status": "success",
        "percentage": capacity,
        "charging": charging,
        "state": state,
        "message": phrase,
    }


# ============================================================================
# WI-FI  (nmcli)
# ============================================================================
def _require(binary: str) -> Optional[Dict[str, Any]]:
    if not shutil.which(binary):
        return {
            "status": "error",
            "message": f"{binary} is not installed, so I cannot control that.",
        }
    return None


def _linux_wifi_status() -> Dict[str, Any]:
    missing = _require("nmcli")
    if missing:
        return missing

    try:
        radio = subprocess.run(
            ["nmcli", "radio", "wifi"], capture_output=True, text=True, timeout=8
        )
        enabled = radio.stdout.strip().lower() == "enabled"

        if not enabled:
            return {
                "status": "success",
                "enabled": False,
                "connected": False,
                "message": "Wi-Fi is currently turned off.",
            }

        active = subprocess.run(
            ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "device", "wifi"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        for line in active.stdout.splitlines():
            parts = line.split(":")
            if len(parts) >= 3 and parts[0] == "yes":
                ssid, signal = parts[1], parts[2]
                return {
                    "status": "success",
                    "enabled": True,
                    "connected": True,
                    "ssid": ssid,
                    "signal": signal,
                    "message": f"Wi-Fi is on and connected to {ssid} at {signal} percent signal.",
                }

        return {
            "status": "success",
            "enabled": True,
            "connected": False,
            "message": "Wi-Fi is on but not connected to any network.",
        }
    except subprocess.TimeoutExpired:
        return {"status": "error", "message": "The Wi-Fi check timed out."}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def _linux_set_wifi(enabled: bool) -> Dict[str, Any]:
    missing = _require("nmcli")
    if missing:
        return missing

    action = "on" if enabled else "off"
    try:
        res = subprocess.run(
            ["nmcli", "radio", "wifi", action], capture_output=True, text=True, timeout=10
        )
        if res.returncode != 0:
            detail = (res.stderr or "").strip()
            return {
                "status": "error",
                "message": f"Could not turn Wi-Fi {action}: {detail or 'permission denied'}.",
            }
        return {
            "status": "success",
            "enabled": enabled,
            "message": f"Wi-Fi turned {action}.",
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ============================================================================
# BLUETOOTH  (bluetoothctl)
# ============================================================================
def _bluetoothctl(args: List[str], timeout: int = 12) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bluetoothctl"] + args, capture_output=True, text=True, timeout=timeout
    )


def _linux_bluetooth_status() -> Dict[str, Any]:
    missing = _require("bluetoothctl")
    if missing:
        return missing

    try:
        res = _bluetoothctl(["show"])
        powered = bool(re.search(r"Powered:\s*yes", res.stdout, re.IGNORECASE))

        if not powered:
            return {
                "status": "success",
                "powered": False,
                "connected_devices": [],
                "message": "Bluetooth is currently turned off.",
            }

        connected: List[str] = []
        devices = _bluetoothctl(["devices"])
        for line in devices.stdout.splitlines():
            match = re.match(r"Device\s+([0-9A-F:]{17})\s+(.*)", line.strip(), re.IGNORECASE)
            if not match:
                continue
            mac, name = match.group(1), match.group(2)
            info = _bluetoothctl(["info", mac])
            if re.search(r"Connected:\s*yes", info.stdout, re.IGNORECASE):
                connected.append(name)

        if connected:
            message = "Bluetooth is on and connected to " + ", ".join(connected) + "."
        else:
            message = "Bluetooth is on but no devices are connected."

        return {
            "status": "success",
            "powered": True,
            "connected_devices": connected,
            "message": message,
        }
    except subprocess.TimeoutExpired:
        return {"status": "error", "message": "The Bluetooth check timed out."}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def _linux_set_bluetooth(enabled: bool) -> Dict[str, Any]:
    missing = _require("bluetoothctl")
    if missing:
        return missing

    action = "on" if enabled else "off"
    try:
        res = _bluetoothctl(["power", action])
        if res.returncode != 0:
            return {
                "status": "error",
                "message": f"Could not turn Bluetooth {action}: {(res.stderr or '').strip()}",
            }
        return {
            "status": "success",
            "powered": enabled,
            "message": f"Bluetooth turned {action}.",
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}


def _linux_connect_nearest_bluetooth(scan_seconds: int = 8) -> Dict[str, Any]:
    """
    Scan, then connect to the strongest nearby device.

    Paired devices are preferred (they connect without re-pairing); among the
    rest, the highest RSSI wins. RSSI is negative dBm, so 'strongest' is the
    value closest to zero.
    """
    missing = _require("bluetoothctl")
    if missing:
        return missing

    try:
        power = _bluetoothctl(["power", "on"])
        if power.returncode != 0:
            return {"status": "error", "message": "Could not power on the Bluetooth adapter."}

        # A timed scan populates the device cache with fresh RSSI values.
        scan_seconds = max(3, min(scan_seconds, 20))
        subprocess.run(
            ["bluetoothctl", "--timeout", str(scan_seconds), "scan", "on"],
            capture_output=True,
            text=True,
            timeout=scan_seconds + 8,
        )

        paired_macs = set()
        paired = _bluetoothctl(["paired-devices"])
        for line in paired.stdout.splitlines():
            match = re.match(r"Device\s+([0-9A-F:]{17})", line.strip(), re.IGNORECASE)
            if match:
                paired_macs.add(match.group(1).upper())

        candidates = []
        devices = _bluetoothctl(["devices"])
        for line in devices.stdout.splitlines():
            match = re.match(r"Device\s+([0-9A-F:]{17})\s+(.*)", line.strip(), re.IGNORECASE)
            if not match:
                continue
            mac, name = match.group(1).upper(), match.group(2).strip()

            info = _bluetoothctl(["info", mac])
            if re.search(r"Connected:\s*yes", info.stdout, re.IGNORECASE):
                return {
                    "status": "success",
                    "device": name,
                    "mac": mac,
                    "message": f"{name} is already connected.",
                }

            rssi_match = re.search(r"RSSI:\s*(-?\d+)", info.stdout)
            rssi = int(rssi_match.group(1)) if rssi_match else -999
            candidates.append(
                {"mac": mac, "name": name, "rssi": rssi, "paired": mac in paired_macs}
            )

        if not candidates:
            return {
                "status": "error",
                "message": "I did not find any nearby Bluetooth devices. Make sure the device is in pairing mode.",
            }

        # Paired first, then strongest signal.
        candidates.sort(key=lambda d: (not d["paired"], -d["rssi"]))
        target = candidates[0]

        connect = _bluetoothctl(["connect", target["mac"]], timeout=25)
        if re.search(r"Connection successful", connect.stdout, re.IGNORECASE):
            return {
                "status": "success",
                "device": target["name"],
                "mac": target["mac"],
                "message": f"Connected to {target['name']}.",
            }

        return {
            "status": "error",
            "device": target["name"],
            "message": (
                f"I found {target['name']} but could not connect. "
                "If it has never been paired, put it in pairing mode and try again."
            ),
        }
    except subprocess.TimeoutExpired:
        return {"status": "error", "message": "The Bluetooth scan timed out."}
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ============================================================================
# ============================================================================
# WINDOWS IMPLEMENTATIONS
# ============================================================================
# ============================================================================

# Virtual-key codes for the media keys every Windows keyboard driver honours.
# Injecting these is how Windows itself changes volume, so it works with any
# audio device and needs no third-party package.
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_KEYEVENTF_KEYUP = 0x0002

# One media-key press moves the Windows master volume by two percent.
_WIN_VOLUME_STEP_PERCENT = 2


def _press_vk(vk: int, times: int = 1) -> bool:
    """Tap a virtual key `times` times. Returns False if the API is unreachable."""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        for _ in range(max(1, times)):
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
        return True
    except Exception as e:
        print(f"Windows key injection failed: {e}")
        return False


def _percent_to_presses(value: str) -> int:
    """'10%' -> 5 presses, because each press is worth two percent."""
    match = re.search(r"(\d+)", str(value or ""))
    percent = int(match.group(1)) if match else 10
    return max(1, round(percent / _WIN_VOLUME_STEP_PERCENT))


def _windows_volume_level() -> Dict[str, Any]:
    """
    Read the master volume.

    Windows exposes no console tool for this, so it needs the Core Audio COM
    API via pycaw. That is an optional dependency: without it volume still
    changes, the on-screen level indicator simply has no number to show.
    """
    try:
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        volume = cast(interface, POINTER(IAudioEndpointVolume))
        level = round(volume.GetMasterVolumeLevelScalar() * 100)
        return {"level": level, "muted": bool(volume.GetMute())}
    except Exception:
        return {"level": None, "muted": None}


def _windows_volume_control(action: str, value: str = "10%") -> Dict[str, Any]:
    if action == "up":
        sent = _press_vk(_VK_VOLUME_UP, _percent_to_presses(value))
    elif action == "down":
        sent = _press_vk(_VK_VOLUME_DOWN, _percent_to_presses(value))
    elif action == "mute":
        sent = _press_vk(_VK_VOLUME_MUTE, 1)
    elif action == "set":
        return _windows_volume_set(value)
    else:
        return {"status": "error", "message": f"Unknown volume action: {action}"}

    if not sent:
        return {"status": "error", "message": "I could not reach the Windows volume control."}

    result = {"status": "success", "action": action, "output": "Volume adjusted."}
    result.update(_windows_volume_level())
    return result


def _windows_volume_set(value: str) -> Dict[str, Any]:
    """Absolute volume needs the COM API; there is no key to press for '40%'."""
    match = re.search(r"(\d+)", str(value or ""))
    if not match:
        return {"status": "error", "message": "Tell me a percentage to set the volume to."}
    target = max(0, min(100, int(match.group(1))))

    try:
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        volume = cast(interface, POINTER(IAudioEndpointVolume))
        volume.SetMasterVolumeLevelScalar(target / 100.0, None)
        return {
            "status": "success",
            "action": "set",
            "level": target,
            "muted": bool(volume.GetMute()),
            "message": f"Volume set to {target} percent.",
        }
    except Exception:
        return {
            "status": "error",
            "message": (
                "Setting an exact volume on Windows needs the pycaw package. "
                "Install it with: pip install pycaw comtypes. "
                "Volume up, down and mute work without it."
            ),
        }


# WMI is the only interface to laptop panel brightness on Windows. It is
# unavailable on desktops with external monitors, which report through DDC/CI
# instead — hence the explicit message rather than a silent failure.
_WIN_BRIGHTNESS_GET = (
    "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness "
    "-ErrorAction Stop).CurrentBrightness"
)


def _windows_brightness_level() -> Dict[str, Any]:
    res = pu.powershell(_WIN_BRIGHTNESS_GET, timeout=10)
    match = re.search(r"(\d+)", res.stdout or "")
    if res.returncode != 0 or not match:
        return {"level": None}
    return {"level": max(0, min(100, int(match.group(1))))}


def _windows_brightness_control(action: str, value: str = "10%") -> Dict[str, Any]:
    current = _windows_brightness_level().get("level")
    if current is None:
        return {
            "status": "error",
            "message": (
                "Windows reports no software-controllable display. Laptop panels support "
                "this; most external monitors have to be adjusted on the monitor itself."
            ),
        }

    match = re.search(r"(\d+)", str(value or ""))
    step = int(match.group(1)) if match else 10

    if action == "up":
        target = min(100, current + step)
    elif action == "down":
        target = max(0, current - step)
    else:
        target = max(0, min(100, step))

    res = pu.powershell(
        "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods "
        f"-ErrorAction Stop).WmiSetBrightness(1,{target})",
        timeout=10,
    )
    if res.returncode != 0:
        return {
            "status": "error",
            "message": f"Could not change brightness: {(res.stderr or '').strip()[:160]}",
        }

    return {
        "status": "success",
        "action": action,
        "level": target,
        "output": f"Brightness set to {target} percent.",
    }


def _windows_shutdown(confirm: bool = False) -> Dict[str, Any]:
    if not confirm:
        return {
            "status": "confirmation_required",
            "message": "Are you sure you want to shut down your system? Please confirm to proceed.",
            "confirm_needed": True,
        }
    res = pu.run(["shutdown", "/s", "/t", "0"], timeout=10)
    if res.returncode != 0:
        return {"status": "error", "message": f"Shutdown failed: {(res.stderr or '').strip()[:160]}"}
    return {"status": "success", "message": "System shutdown initiated."}


def _windows_restart(confirm: bool = False) -> Dict[str, Any]:
    if not confirm:
        return {
            "status": "confirmation_required",
            "message": "Are you sure you want to restart your system? Please confirm to proceed.",
            "confirm_needed": True,
        }
    res = pu.run(["shutdown", "/r", "/t", "0"], timeout=10)
    if res.returncode != 0:
        return {"status": "error", "message": f"Restart failed: {(res.stderr or '').strip()[:160]}"}
    return {"status": "success", "message": "System restart initiated."}


# Win32_Battery.BatteryStatus: 1 = on battery, 2 = on AC. Every other value is
# a charging or maintenance state, so anything but 1 counts as "plugged in".
def _windows_battery_status() -> Dict[str, Any]:
    res = pu.powershell(
        "$b = Get-CimInstance Win32_Battery | Select-Object -First 1; "
        "if ($b) { \"$($b.EstimatedChargeRemaining)|$($b.BatteryStatus)\" } else { 'none' }",
        timeout=12,
    )
    output = (res.stdout or "").strip()

    if res.returncode != 0:
        return {"status": "error", "message": "Could not read the battery level."}

    if output == "none" or not output:
        return {
            "status": "no_battery",
            "message": "This machine has no battery — it runs on AC power.",
        }

    try:
        percent_str, status_str = output.split("|")
        capacity = int(percent_str)
        battery_status = int(status_str)
    except (ValueError, IndexError):
        return {"status": "error", "message": "Could not read the battery level."}

    charging = battery_status != 1
    if charging and capacity >= 99:
        phrase = f"Battery is at {capacity} percent and fully charged."
    elif charging:
        phrase = f"Battery is at {capacity} percent and charging."
    else:
        phrase = f"Battery is at {capacity} percent and discharging."
        if capacity <= 15:
            phrase += " You may want to plug in."

    return {
        "status": "success",
        "percentage": capacity,
        "charging": charging,
        "state": "Charging" if charging else "Discharging",
        "message": phrase,
    }


def _windows_wifi_status() -> Dict[str, Any]:
    res = pu.run(["netsh", "wlan", "show", "interfaces"], timeout=12)
    if res.returncode != 0:
        return {
            "status": "error",
            "message": "No wireless interface is available on this machine.",
        }

    output = res.stdout or ""
    # "Software Off" / "Hardware Off" are how netsh reports a disabled radio.
    if re.search(r"State\s*:\s*(Software|Hardware) Off", output, re.IGNORECASE):
        return {
            "status": "success",
            "enabled": False,
            "connected": False,
            "message": "Wi-Fi is currently turned off.",
        }

    connected = bool(re.search(r"State\s*:\s*connected", output, re.IGNORECASE))
    if not connected:
        return {
            "status": "success",
            "enabled": True,
            "connected": False,
            "message": "Wi-Fi is on but not connected to any network.",
        }

    ssid_match = re.search(r"^\s*SSID\s*:\s*(.+)$", output, re.IGNORECASE | re.MULTILINE)
    signal_match = re.search(r"Signal\s*:\s*(\d+)%", output, re.IGNORECASE)
    ssid = ssid_match.group(1).strip() if ssid_match else "a network"
    signal = signal_match.group(1) if signal_match else None

    message = f"Wi-Fi is on and connected to {ssid}"
    message += f" at {signal} percent signal." if signal else "."

    return {
        "status": "success",
        "enabled": True,
        "connected": True,
        "ssid": ssid,
        "signal": signal,
        "message": message,
    }


# The WinRT radio API toggles Wi-Fi and Bluetooth without administrator
# rights, which netsh cannot do. Its calls are async, and PowerShell has no
# await, so this prelude builds one out of the AsTask reflection helper.
_WINRT_AWAIT_PRELUDE = """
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
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
"""


def _windows_set_radio(kind: str, enabled: bool) -> Dict[str, Any]:
    """Turn a radio ('WiFi' or 'Bluetooth') on or off through WinRT."""
    state = "On" if enabled else "Off"
    script = _WINRT_AWAIT_PRELUDE + f"""
$radio = $radios | Where-Object {{ $_.Kind -eq '{kind}' }} | Select-Object -First 1
if (-not $radio) {{ Write-Output 'NORADIO'; exit }}
$result = Await ($radio.SetStateAsync([Windows.Devices.Radios.RadioState]::{state})) ([Windows.Devices.Radios.RadioAccessStatus])
Write-Output $result
"""
    res = pu.powershell(script, timeout=25)
    output = (res.stdout or "").strip()

    if "NORADIO" in output:
        label = "Wi-Fi" if kind == "WiFi" else "Bluetooth"
        return {"status": "error", "message": f"This machine has no {label} radio."}

    if res.returncode != 0 or "Allowed" not in output:
        label = "Wi-Fi" if kind == "WiFi" else "Bluetooth"
        detail = output or (res.stderr or "").strip()
        return {
            "status": "error",
            "message": (
                f"Windows would not let me turn {label} {'on' if enabled else 'off'}"
                f"{': ' + detail[:120] if detail else '.'}"
            ),
        }

    label = "Wi-Fi" if kind == "WiFi" else "Bluetooth"
    return {
        "status": "success",
        "enabled": enabled,
        "powered": enabled,
        "message": f"{label} turned {'on' if enabled else 'off'}.",
    }


def _windows_set_wifi(enabled: bool) -> Dict[str, Any]:
    return _windows_set_radio("WiFi", enabled)


def _windows_bluetooth_status() -> Dict[str, Any]:
    script = _WINRT_AWAIT_PRELUDE + """
$radio = $radios | Where-Object { $_.Kind -eq 'Bluetooth' } | Select-Object -First 1
if (-not $radio) { Write-Output 'NORADIO'; exit }
Write-Output "STATE=$($radio.State)"
Get-PnpDevice -Class Bluetooth -Status OK -ErrorAction SilentlyContinue |
    Where-Object { $_.FriendlyName -notmatch 'Enumerator|Radio|Adapter|Device$' } |
    ForEach-Object { Write-Output "DEVICE=$($_.FriendlyName)" }
"""
    res = pu.powershell(script, timeout=25)
    output = res.stdout or ""

    if "NORADIO" in output:
        return {"status": "error", "message": "This machine has no Bluetooth radio."}
    if res.returncode != 0:
        return {"status": "error", "message": "Could not read the Bluetooth status."}

    powered = bool(re.search(r"STATE=On", output, re.IGNORECASE))
    if not powered:
        return {
            "status": "success",
            "powered": False,
            "connected_devices": [],
            "message": "Bluetooth is currently turned off.",
        }

    connected = [
        line.split("=", 1)[1].strip()
        for line in output.splitlines()
        if line.startswith("DEVICE=") and line.split("=", 1)[1].strip()
    ]

    if connected:
        message = "Bluetooth is on and connected to " + ", ".join(connected) + "."
    else:
        message = "Bluetooth is on but no devices are connected."

    return {
        "status": "success",
        "powered": True,
        "connected_devices": connected,
        "message": message,
    }


def _windows_set_bluetooth(enabled: bool) -> Dict[str, Any]:
    return _windows_set_radio("Bluetooth", enabled)


def _windows_connect_nearest_bluetooth(scan_seconds: int = 8) -> Dict[str, Any]:
    """
    Windows has no unattended pairing path.

    Pairing goes through a WinRT ceremony that requires a PIN to be confirmed
    in a UI prompt, so silently connecting an unpaired device is not possible.
    Rather than pretend, this powers the radio on and opens the Bluetooth
    settings pane so the pairing is one click away.
    """
    power = _windows_set_bluetooth(True)
    if power.get("status") != "success":
        return power

    try:
        pu.launch(["cmd", "/c", "start", "ms-settings:bluetooth"])
        return {
            "status": "partial",
            "message": (
                "Bluetooth is on and I have opened the Bluetooth settings. Windows requires "
                "pairing to be confirmed on screen, so I cannot connect a new device on my own. "
                "Already-paired devices reconnect by themselves."
            ),
        }
    except Exception:
        return {
            "status": "partial",
            "message": (
                "Bluetooth is on. Windows requires pairing to be confirmed on screen, "
                "so I cannot connect a new device on my own."
            ),
        }


# ============================================================================
# ============================================================================
# PUBLIC API — dispatches to the implementation for this platform
#
# These names and return shapes are what router.py and main.py have always
# called. Only the body changed: it now picks a platform first.
# ============================================================================
# ============================================================================
def get_volume_level() -> Dict[str, Any]:
    """Current output volume as a 0-100 percentage, plus mute state."""
    if IS_WINDOWS:
        return _windows_volume_level()
    return _linux_volume_level()


def get_brightness_level() -> Dict[str, Any]:
    """Current display brightness as a 0-100 percentage."""
    if IS_WINDOWS:
        return _windows_brightness_level()
    return _linux_brightness_level()


# ============================================================================
# LEVELS — the one place volume and brightness percentages are decided
#
# Three distinct things a user can mean, and conflating them is the bug this
# section exists to prevent:
#
#   "set volume to 50"        -> absolute   : go to exactly 50
#   "increase volume to 80"   -> absolute   : "to" means a destination
#   "increase volume by 20"   -> relative   : add 20 percentage points
#   "increase volume"         -> step       : add the default
#
# Everything is resolved to an absolute target and applied with an absolute
# set, never a relative shell command. Relative commands like `pactl -5%`
# drift and can silently exceed the range; computing the target here means
# "by 20 percentage points" is exactly 20 points, and the 0-100 clamp is
# enforced in one place rather than trusted to each backend.
# ============================================================================
DEFAULT_STEP = 10   # what a bare "louder" / "brighter" means
MIN_LEVEL = 0
MAX_LEVEL = 100


def _clamp(value: int) -> int:
    """Hard 0-100 bound. Nothing below reaches a device without passing here."""
    return max(MIN_LEVEL, min(MAX_LEVEL, int(value)))


def _resolve_target(current: Optional[int], mode: str, amount: Optional[int]) -> Optional[int]:
    """
    Work out the absolute level a request means.

    Returns None when a relative change is asked for but the current level
    could not be read — guessing there would move the level to somewhere the
    user did not ask for, so the caller reports the failure instead.
    """
    if mode == "set":
        return _clamp(amount if amount is not None else DEFAULT_STEP)

    step = DEFAULT_STEP if amount is None else abs(int(amount))
    if current is None:
        return None

    if mode == "increase":
        return _clamp(current + step)
    if mode == "decrease":
        return _clamp(current - step)
    return None


def _apply_volume(target: int) -> bool:
    """Set the output volume to an absolute percentage. True on success."""
    if IS_WINDOWS:
        return _windows_volume_set(f"{target}%").get("status") == "success"

    res = pu.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{target}%"], timeout=8)
    if res.returncode != 0:
        res = pu.run(["amixer", "set", "Master", f"{target}%"], timeout=8)
    return res.returncode == 0


def _apply_brightness(target: int) -> bool:
    """Set display brightness to an absolute percentage. True on success."""
    if IS_WINDOWS:
        return _windows_brightness_control("set", f"{target}%").get("status") == "success"

    # brightnessctl accepts a percentage directly. A floor of 1% is applied
    # because 0 turns the panel completely black, which looks like a crash
    # and leaves no way to see the screen to undo it.
    res = pu.run(["brightnessctl", "set", f"{max(1, target)}%"], timeout=8)
    return res.returncode == 0


def set_level(kind: str, mode: str, amount: Optional[int] = None) -> Dict[str, Any]:
    """
    Change volume or brightness.

    kind   : "volume" | "brightness"
    mode   : "set" (absolute) | "increase" | "decrease" (by `amount` points)
    amount : percentage points, or None for the default step
    """
    kind = (kind or "").lower()
    mode = (mode or "").lower()

    if kind == "volume":
        reading = get_volume_level()
        current = reading.get("level")
        apply = _apply_volume
        label = "Volume"
    elif kind == "brightness":
        reading = get_brightness_level()
        current = reading.get("level")
        apply = _apply_brightness
        label = "Brightness"
    else:
        return pu.err(f"I do not know how to change '{kind}'.")

    target = _resolve_target(current, mode, amount)

    if target is None:
        if mode == "set":
            return pu.err(f"Tell me what to set the {kind} to.")
        return pu.err(
            f"I could not read the current {kind}, so I cannot change it by a "
            f"set amount. Try 'set {kind} to 50 percent' instead."
        )

    if not apply(target):
        return pu.err(f"I could not change the {kind} on this system.")

    # Setting a level while muted would look like nothing happened, so an
    # explicit volume change also unmutes.
    unmuted = False
    if kind == "volume" and reading.get("muted") and mode in ("set", "increase"):
        if not IS_WINDOWS:
            pu.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"], timeout=5)
            unmuted = True

    # Read back rather than assuming: hardware steps mean the achieved level
    # is not always exactly the requested one.
    after = get_volume_level() if kind == "volume" else get_brightness_level()
    actual = after.get("level")
    final = actual if actual is not None else target

    if mode == "set":
        sentence = f"{label} set to {final} percent."
    elif current is not None:
        moved = "up" if mode == "increase" else "down"
        sentence = f"{label} {moved} to {final} percent."
    else:
        sentence = f"{label} set to {final} percent."

    if unmuted:
        sentence += " Unmuted."

    result = {
        "status": "success",
        "kind": kind,
        "mode": mode,
        "previous": current,
        "requested": target,
        "level": final,
        "message": sentence,
    }
    if kind == "volume":
        result["muted"] = after.get("muted", False)
    return result


def toggle_mute() -> Dict[str, Any]:
    """Flip the output mute state."""
    if IS_WINDOWS:
        result = _windows_volume_control("mute")
    else:
        result = _linux_volume_control("mute")

    after = get_volume_level()
    muted = after.get("muted")
    result["level"] = after.get("level")
    result["muted"] = muted
    result["message"] = "Muted." if muted else "Unmuted."
    return result


# Kept so the /system/volume and /system/brightness endpoints, and any older
# caller, keep working unchanged.
def execute_volume_control(action: str, value: str = "10%") -> Dict[str, Any]:
    """Raise, lower, mute or set the system volume."""
    if action == "mute":
        return toggle_mute()

    match = re.search(r"(\d+)", str(value or ""))
    amount = int(match.group(1)) if match else None
    mode = {"up": "increase", "down": "decrease", "set": "set"}.get(action)

    if mode is None:
        return pu.err(f"Unknown volume action: {action}")
    return set_level("volume", mode, amount)


def execute_brightness_control(action: str, value: str = "10%") -> Dict[str, Any]:
    """Raise or lower display brightness."""
    match = re.search(r"(\d+)", str(value or ""))
    amount = int(match.group(1)) if match else None
    mode = {"up": "increase", "down": "decrease", "set": "set"}.get(action, "set")
    return set_level("brightness", mode, amount)


def execute_system_shutdown(confirm: bool = False) -> Dict[str, Any]:
    """Power the machine off. Refuses to act unless confirm is True."""
    if IS_WINDOWS:
        return _windows_shutdown(confirm)
    return _linux_shutdown(confirm)


def execute_system_restart(confirm: bool = False) -> Dict[str, Any]:
    """Reboot the machine. Refuses to act unless confirm is True."""
    if IS_WINDOWS:
        return _windows_restart(confirm)
    return _linux_restart(confirm)


def get_battery_status() -> Dict[str, Any]:
    """Charge percentage and whether the machine is plugged in."""
    if IS_WINDOWS:
        return _windows_battery_status()
    return _linux_battery_status()


def get_wifi_status() -> Dict[str, Any]:
    """Whether the Wi-Fi radio is on, and what it is connected to."""
    if IS_WINDOWS:
        return _windows_wifi_status()
    return _linux_wifi_status()


def set_wifi(enabled: bool) -> Dict[str, Any]:
    """Turn the Wi-Fi radio on or off."""
    if IS_WINDOWS:
        return _windows_set_wifi(enabled)
    return _linux_set_wifi(enabled)


# ============================================================================
# WIFI — "connect to the strongest available network"
# ============================================================================
def _linux_list_wifi_networks(scan_seconds: int = 8) -> List[Dict[str, Any]]:
    """Rescan Wi-Fi and return [{ssid, signal, security, in_use, known}, ...]."""
    if not shutil.which("nmcli"):
        return []

    # Make sure the radio is on so a scan returns something.
    subprocess.run(
        ["nmcli", "radio", "wifi", "on"], capture_output=True, text=True, timeout=10
    )

    # Force a fresh rescan; otherwise nmcli returns stale results.
    subprocess.run(
        ["nmcli", "device", "wifi", "rescan"],
        capture_output=True, text=True, timeout=10,
    )
    time.sleep(max(2, min(scan_seconds, 12)))

    try:
        res = subprocess.run(
            ["nmcli", "-t", "-f",
             "IN-USE,SSID,SIGNAL,SECURITY,KNOWN", "device", "wifi", "list"],
            capture_output=True, text=True, timeout=12,
        )
    except subprocess.TimeoutExpired:
        return []

    networks: List[Dict[str, Any]] = []
    seen: set = set()
    for line in (res.stdout or "").splitlines():
        # Format: "IN-USE:SSID:SIGNAL:SECURITY:KNOWN" (SSID may itself contain ':')
        parts = line.split(":")
        if len(parts) < 5:
            continue
        in_use, ssid, signal, security, known = parts[0], parts[1], parts[2], parts[3], parts[4]
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        try:
            sig = int(signal)
        except ValueError:
            sig = 0
        networks.append({
            "ssid": ssid,
            "signal": sig,
            "security": security,
            "in_use": in_use == "*",
            "known": known == "yes",
        })
    return networks


def _linux_connect_nearest_wifi(scan_seconds: int = 8) -> Dict[str, Any]:
    """
    Scan, then connect to the strongest reachable Wi-Fi network.

    Networks we have connected to before are tried first (no password prompt).
    If none of those are visible, we try any open network, and only as a last
    resort an unknown secured one — which would still need credentials, so the
    caller will hear about it instead of a silent no-op.
    """
    if not shutil.which("nmcli"):
        return {
            "status": "error",
            "message": "NetworkManager is not installed, so I cannot manage Wi-Fi.",
        }

    networks = _linux_list_wifi_networks(scan_seconds)
    if not networks:
        return {
            "status": "error",
            "message": "I could not find any Wi-Fi networks nearby.",
        }

    # Already connected to something? Just report it.
    for net in networks:
        if net["in_use"]:
            return {
                "status": "success",
                "ssid": net["ssid"],
                "signal": net["signal"],
                "message": f"Already connected to {net['ssid']} at {net['signal']} percent.",
            }

    # Prefer known networks (no password prompt), then by signal strength.
    known = [n for n in networks if n["known"]]
    if known:
        target = max(known, key=lambda n: n["signal"])
    else:
        # Fall back to any open network so the user can at least get online.
        open_nets = [
            n for n in networks
            if not n["security"] or n["security"].lower() in ("", "--")
        ]
        target = max(open_nets or networks, key=lambda n: n["signal"])

    try:
        cmd = ["nmcli", "device", "wifi", "connect", target["ssid"]]
        if not target["known"] and (not target["security"] or target["security"].lower() in ("", "--")):
            cmd.extend(["password", ""])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return {"status": "error", "message": "Connecting to Wi-Fi timed out."}

    if res.returncode == 0:
        return {
            "status": "success",
            "ssid": target["ssid"],
            "signal": target["signal"],
            "message": f"Connected to {target['ssid']} at {target['signal']} percent signal.",
        }

    detail = (res.stderr or res.stdout or "").strip() or "connection failed"
    if "Secrets were required" in detail or "password" in detail.lower():
        return {
            "status": "error",
            "message": (
                f"{target['ssid']} needs a password I do not have. Connect once manually "
                "and ask me again — I will remember it next time."
            ),
        }
    return {
        "status": "error",
        "message": f"Could not connect to {target['ssid']}: {detail}",
    }


def _windows_connect_nearest_wifi(scan_seconds: int = 8) -> Dict[str, Any]:
    """
    Windows Wi-Fi: open the network flyout so the user can pick a network.

    Auto-connecting requires either a known profile or a UI password prompt,
    so the honest answer is to surface the UI.
    """
    try:
        pu.launch(["cmd", "/c", "start", "ms-availablenetworks:"])
        return {
            "status": "partial",
            "message": "I have opened the available Wi-Fi networks list. Pick the one you want.",
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}


def connect_nearest_wifi(scan_seconds: int = 8) -> Dict[str, Any]:
    """Connect to the strongest nearby Wi-Fi network."""
    if IS_WINDOWS:
        return _windows_connect_nearest_wifi(scan_seconds)
    return _linux_connect_nearest_wifi(scan_seconds)


def list_wifi_networks(scan_seconds: int = 8) -> Dict[str, Any]:
    """List the Wi-Fi networks visible right now (used by the UI too)."""
    if IS_WINDOWS:
        return {"status": "error", "message": "Listing networks is not wired up on Windows yet."}
    nets = _linux_list_wifi_networks(scan_seconds)
    return {"status": "success", "networks": nets, "count": len(nets)}


def get_bluetooth_status() -> Dict[str, Any]:
    """Whether Bluetooth is powered, and which devices are connected."""
    if IS_WINDOWS:
        return _windows_bluetooth_status()
    return _linux_bluetooth_status()
    """Turn the Bluetooth radio on or off."""
    if IS_WINDOWS:
        return _windows_set_bluetooth(enabled)
    return _linux_set_bluetooth(enabled)


def connect_nearest_bluetooth(scan_seconds: int = 8) -> Dict[str, Any]:
    """Connect the strongest nearby Bluetooth device (Linux), or open pairing (Windows)."""
    if IS_WINDOWS:
        return _windows_connect_nearest_bluetooth(scan_seconds)
    return _linux_connect_nearest_bluetooth(scan_seconds)
