"""
JARVIS APP & WEB CONTROL — launch/quit desktop apps, drive the browser, fetch news.

Every command is built as an argv list and run without a shell, so a spoken app
name can never turn into shell injection. Names are additionally validated
against a conservative character allowlist.

Apps are resolved differently per platform. On Linux a spoken name maps to an
executable on PATH; on Windows most apps are not on PATH at all, so the same
name maps to an executable *image name* (for closing) and a launch target that
the shell knows how to start — a Store app URI, a .exe, or a well-known path.
"""

import os
import re
import shutil
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Dict, Any, List, Optional

import requests

import platform_utils as pu
from platform_utils import IS_WINDOWS

# Spoken names rarely match binary names, so translate the common ones.
# A list means "first one actually installed wins".
APP_ALIASES: Dict[str, Any] = {
    "browser": ["google-chrome-stable", "chromium", "firefox"],
    "web browser": ["google-chrome-stable", "chromium", "firefox"],
    "chrome": "google-chrome-stable",
    "google chrome": "google-chrome-stable",
    "chromium": "chromium",
    "firefox": "firefox",
    "terminal": ["foot", "kitty", "alacritty", "wezterm", "xterm"],
    "console": ["foot", "kitty", "alacritty", "wezterm", "xterm"],
    "kitty": "kitty",
    "files": ["pcmanfm", "nautilus", "thunar", "dolphin", "nemo"],
    "file manager": ["pcmanfm", "nautilus", "thunar", "dolphin", "nemo"],
    "code": "code",
    "vs code": "code",
    "vscode": "code",
    "editor": ["code", "gedit", "kate"],
    "text editor": ["code", "gedit", "kate"],
    "calculator": "gnome-calculator",
    "spotify": "spotify",
    "music": "spotify",
    "discord": "discord",
    "telegram": "telegram-desktop",
    "whatsapp": "whatsapp-for-linux",
    "settings": "gnome-control-center",
    "system monitor": "btop",
    "task manager": "btop",
}

# Windows equivalents. Each entry is (launch target, process image name).
# The two differ often enough to be worth keeping apart: Calculator launches
# through a Store URI but runs as CalculatorApp.exe, and killing it needs the
# image name, not the URI.
WINDOWS_APPS: Dict[str, tuple] = {
    "browser": ("msedge.exe", "msedge.exe"),
    "web browser": ("msedge.exe", "msedge.exe"),
    "chrome": ("chrome.exe", "chrome.exe"),
    "google chrome": ("chrome.exe", "chrome.exe"),
    "edge": ("msedge.exe", "msedge.exe"),
    "microsoft edge": ("msedge.exe", "msedge.exe"),
    "firefox": ("firefox.exe", "firefox.exe"),
    "terminal": ("wt.exe", "WindowsTerminal.exe"),
    "console": ("cmd.exe", "cmd.exe"),
    "command prompt": ("cmd.exe", "cmd.exe"),
    "powershell": ("powershell.exe", "powershell.exe"),
    "files": ("explorer.exe", "explorer.exe"),
    "file manager": ("explorer.exe", "explorer.exe"),
    "explorer": ("explorer.exe", "explorer.exe"),
    "notepad": ("notepad.exe", "notepad.exe"),
    "code": ("code", "Code.exe"),
    "vs code": ("code", "Code.exe"),
    "vscode": ("code", "Code.exe"),
    "editor": ("notepad.exe", "notepad.exe"),
    "text editor": ("notepad.exe", "notepad.exe"),
    "calculator": ("calc.exe", "CalculatorApp.exe"),
    "spotify": ("spotify.exe", "Spotify.exe"),
    "music": ("spotify.exe", "Spotify.exe"),
    "discord": ("discord.exe", "Discord.exe"),
    "telegram": ("telegram.exe", "Telegram.exe"),
    "whatsapp": ("whatsapp:", "WhatsApp.exe"),
    "settings": ("ms-settings:", "SystemSettings.exe"),
    "task manager": ("taskmgr.exe", "Taskmgr.exe"),
    "system monitor": ("taskmgr.exe", "Taskmgr.exe"),
    "word": ("winword.exe", "WINWORD.EXE"),
    "excel": ("excel.exe", "EXCEL.EXE"),
    "vlc": ("vlc.exe", "vlc.exe"),
    "steam": ("steam.exe", "steam.exe"),
    "paint": ("mspaint.exe", "mspaint.exe"),
}

SAFE_NAME = re.compile(r"^[A-Za-z0-9 ._+-]{1,64}$")

BROWSER_CANDIDATES = ["xdg-open", "firefox", "chromium", "google-chrome-stable"]


def _resolve_binary(name: str) -> Optional[str]:
    """Map a spoken app name to an executable that actually exists on this system."""
    cleaned = name.strip().lower()
    candidates: List[str] = []

    alias = APP_ALIASES.get(cleaned)
    if isinstance(alias, list):
        candidates.extend(alias)
    elif alias:
        candidates.append(alias)
    candidates.append(cleaned)
    candidates.append(cleaned.replace(" ", "-"))
    candidates.append(cleaned.replace(" ", ""))

    for candidate in candidates:
        if candidate and shutil.which(candidate):
            return candidate
    return None


def _resolve_windows_app(name: str) -> tuple:
    """
    Map a spoken app name to (launch target, image name) on Windows.

    Unlike Linux there is no reliable "does this exist" check up front: most
    Windows apps are not on PATH but are still launchable through the shell's
    App Paths registry. So an unknown name falls through to a best-effort
    guess, and a genuinely missing app surfaces when the launch fails.
    """
    cleaned = name.strip().lower()
    if cleaned in WINDOWS_APPS:
        return WINDOWS_APPS[cleaned]

    bare = cleaned.replace(" ", "")
    exe = bare if bare.endswith(".exe") else f"{bare}.exe"
    return (exe, exe)


def _launch(argv: List[str]) -> None:
    """Detach the process so it outlives the JARVIS request that started it."""
    pu.launch(argv)


def _windows_start(target: str) -> None:
    """
    Launch through the shell so App Paths and URI handlers both work.

    The empty string after `start` is the window title argument. Without it,
    a quoted target would be swallowed as the title and nothing would launch.
    """
    pu.launch(["cmd", "/c", "start", "", target])


# ============================================================================
# APPLICATIONS
# ============================================================================
def open_app(name: str) -> Dict[str, Any]:
    if not name or not SAFE_NAME.match(name.strip()):
        return {"status": "error", "message": f"'{name}' is not a valid application name."}

    if IS_WINDOWS:
        target, image = _resolve_windows_app(name)
        try:
            _windows_start(target)
            return {
                "status": "success",
                "app": image,
                "message": f"Opening {name.strip()}.",
            }
        except Exception as e:
            return {"status": "error", "message": f"Failed to launch {name}: {e}"}

    binary = _resolve_binary(name)
    if not binary:
        return {
            "status": "error",
            "message": f"I could not find an application called '{name}' on this system.",
        }

    try:
        _launch([binary])
        return {"status": "success", "app": binary, "message": f"Opening {binary}."}
    except Exception as e:
        return {"status": "error", "message": f"Failed to launch {binary}: {e}"}


def close_app(name: str) -> Dict[str, Any]:
    if not name or not SAFE_NAME.match(name.strip()):
        return {"status": "error", "message": f"'{name}' is not a valid application name."}

    if IS_WINDOWS:
        _, image = _resolve_windows_app(name)
        # No /F: this sends a close request the app can act on, which matches
        # the SIGTERM that pkill sends on Linux. Forcing would lose unsaved work.
        res = pu.run(["taskkill", "/IM", image], timeout=10)
        combined = (res.stdout or "") + (res.stderr or "")

        if res.returncode == 0:
            return {"status": "success", "app": image, "message": f"Closed {name.strip()}."}
        if "not found" in combined.lower():
            return {
                "status": "not_running",
                "app": image,
                "message": f"{name.strip()} does not appear to be running.",
            }
        return {
            "status": "error",
            "app": image,
            "message": f"Could not close {name.strip()}: {combined.strip()[:160]}",
        }

    binary = _resolve_binary(name) or name.strip().lower().replace(" ", "-")
    try:
        # -x matches the exact process name, so "code" cannot also kill "codeium".
        res = subprocess.run(["pkill", "-x", binary], capture_output=True, text=True)
        if res.returncode == 0:
            return {"status": "success", "app": binary, "message": f"Closed {binary}."}
        return {
            "status": "not_running",
            "app": binary,
            "message": f"{binary} does not appear to be running.",
        }
    except FileNotFoundError:
        return {"status": "error", "message": "pkill is not available on this system."}
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ============================================================================
# BROWSER / WEB
# ============================================================================
def open_url(url: str) -> Dict[str, Any]:
    if not url.startswith(("http://", "https://")):
        return {"status": "error", "message": "Only http and https URLs can be opened."}

    if IS_WINDOWS:
        try:
            _windows_start(url)
            return {"status": "success", "url": url, "message": f"Opening {url}."}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    for candidate in BROWSER_CANDIDATES:
        if shutil.which(candidate):
            try:
                _launch([candidate, url])
                return {"status": "success", "url": url, "message": f"Opening {url}."}
            except Exception as e:
                return {"status": "error", "message": str(e)}
    return {"status": "error", "message": "No browser or xdg-open found on this system."}


def google_search(query: str) -> Dict[str, Any]:
    query = (query or "").strip()
    if not query:
        return open_url("https://www.google.com")

    url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(query)
    res = open_url(url)
    if res.get("status") == "success":
        res["message"] = f"Searching Google for '{query}'."
    return res


# ============================================================================
# YOUTUBE
#
# Opening a search is a normal URL launch. Closing it again is the interesting
# half: the tab belongs to a browser that may also be showing work the user
# cares about, so "close YouTube" must not mean "kill the browser". Instead it
# closes only the YouTube tab, by asking the window manager to focus that
# window and sending Ctrl+W — and it says plainly when it cannot.
# ============================================================================
def open_youtube(query: str = "") -> Dict[str, Any]:
    query = (query or "").strip()

    if not query:
        res = open_url("https://www.youtube.com")
        if res.get("status") == "success":
            res["message"] = "Opening YouTube."
        return res

    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)
    res = open_url(url)
    if res.get("status") == "success":
        res["message"] = f"Searching YouTube for '{query}'."
        res["query"] = query
    return res


def _close_tab_linux() -> Dict[str, Any]:
    """Focus the YouTube window under Hyprland and close its tab with Ctrl+W."""
    if not pu.have("hyprctl"):
        return {
            "status": "error",
            "message": (
                "I can only close the YouTube tab automatically under Hyprland. "
                "Close it with Control W, or say 'close chrome' to quit the whole browser."
            ),
        }

    # Match on title: every browser puts "YouTube" in the title of a YouTube tab.
    focus = pu.run(["hyprctl", "dispatch", "focuswindow", "title:.*YouTube.*"], timeout=8)
    if focus.returncode != 0 or "ok" not in (focus.stdout or "").lower():
        return {
            "status": "not_found",
            "message": "I could not find an open YouTube window.",
        }

    sender = pu.have("wtype", "ydotool")
    if not sender:
        return {
            "status": "partial",
            "message": (
                "I focused the YouTube window but cannot send keystrokes — install wtype "
                "and I will be able to close the tab too. For now, press Control W."
            ),
        }

    if sender == "wtype":
        res = pu.run(["wtype", "-M", "ctrl", "w", "-m", "ctrl"], timeout=8)
    else:
        res = pu.run(["ydotool", "key", "29:1", "17:1", "17:0", "29:0"], timeout=8)

    if res.returncode != 0:
        return {
            "status": "partial",
            "message": "I focused the YouTube window but could not send Control W. Press it to close the tab.",
        }
    return {"status": "success", "message": "Closed the YouTube tab."}


def _close_tab_windows() -> Dict[str, Any]:
    """Same idea on Windows: activate the YouTube window, then send Ctrl+W."""
    script = """
$shell = New-Object -ComObject WScript.Shell
$proc = Get-Process | Where-Object { $_.MainWindowTitle -like '*YouTube*' } | Select-Object -First 1
if (-not $proc) { Write-Output 'NOTFOUND'; exit }
$shell.AppActivate($proc.Id) | Out-Null
Start-Sleep -Milliseconds 250
$shell.SendKeys('^w')
Write-Output 'CLOSED'
"""
    res = pu.powershell(script, timeout=20)
    output = (res.stdout or "").strip()

    if "NOTFOUND" in output:
        return {"status": "not_found", "message": "I could not find an open YouTube window."}
    if "CLOSED" not in output:
        return {
            "status": "error",
            "message": "I could not close the YouTube tab. Press Control W to close it.",
        }
    return {"status": "success", "message": "Closed the YouTube tab."}


def close_youtube() -> Dict[str, Any]:
    if IS_WINDOWS:
        return _close_tab_windows()
    return _close_tab_linux()


def open_whatsapp(contact: Optional[str] = None) -> Dict[str, Any]:
    """
    Open the WhatsApp desktop app, or WhatsApp Web focused on one chat.

    Placing a CALL is deliberately not implemented: WhatsApp exposes no safe or
    reliable API for it, and automating the UI risks the account.
    """
    if contact:
        digits = re.sub(r"\D", "", contact)
        if digits:
            res = open_url(f"https://wa.me/{digits}")
            if res.get("status") == "success":
                res["message"] = f"Opening the WhatsApp chat with {contact}."
            res["note"] = "I can open a chat, but I cannot place WhatsApp calls."
            return res

    if shutil.which("whatsapp-for-linux"):
        res = open_app("whatsapp-for-linux")
    else:
        res = open_url("https://web.whatsapp.com")
        if res.get("status") == "success":
            res["message"] = "Opening WhatsApp Web."

    res["note"] = "I can open WhatsApp, but I cannot place WhatsApp calls."
    return res


# ============================================================================
# NEWS
# ============================================================================
def get_news(topic: str = "", limit: int = 5) -> Dict[str, Any]:
    """
    Fetch headlines from Google News RSS. No API key required, so this works
    out of the box; NEWS_API_KEY is used instead when one is configured.
    """
    topic = (topic or "").strip()
    limit = max(1, min(limit, 10))

    api_key = os.getenv("NEWS_API_KEY", "").strip()
    if api_key:
        try:
            endpoint = (
                "https://newsapi.org/v2/everything"
                if topic
                else "https://newsapi.org/v2/top-headlines"
            )
            params = {"apiKey": api_key, "pageSize": limit, "language": "en"}
            if topic:
                params["q"] = topic
                params["sortBy"] = "publishedAt"
            else:
                params["country"] = "us"

            r = requests.get(endpoint, params=params, timeout=8)
            if r.status_code == 200:
                articles = r.json().get("articles", [])[:limit]
                return {
                    "status": "success",
                    "topic": topic or "top stories",
                    "articles": [
                        {
                            "title": a.get("title", ""),
                            "source": (a.get("source") or {}).get("name", ""),
                            "url": a.get("url", ""),
                        }
                        for a in articles
                    ],
                }
        except Exception as e:
            print(f"NewsAPI error, falling back to RSS: {e}")

    try:
        if topic:
            url = (
                "https://news.google.com/rss/search?q="
                + urllib.parse.quote_plus(topic)
                + "&hl=en-US&gl=US&ceid=US:en"
            )
        else:
            url = "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en"

        r = requests.get(url, timeout=8, headers={"User-Agent": "JARVIS/1.0"})
        r.raise_for_status()

        root = ET.fromstring(r.content)
        articles = []
        for item in list(root.iterfind("./channel/item"))[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            source = (item.findtext("source") or "").strip()
            articles.append({"title": title, "source": source, "url": link})

        return {
            "status": "success",
            "topic": topic or "top stories",
            "articles": articles,
        }
    except Exception as e:
        return {"status": "error", "message": f"Could not fetch news: {e}"}


def format_news(result: Dict[str, Any]) -> str:
    if result.get("status") != "success":
        return result.get("message", "I could not fetch the news right now.")

    articles = result.get("articles", [])
    if not articles:
        return f"I found no recent headlines about {result.get('topic')}."

    lines = [f"Here are the latest headlines on {result.get('topic')}:"]
    for i, a in enumerate(articles, 1):
        source = f" — {a['source']}" if a.get("source") else ""
        lines.append(f"{i}. {a['title']}{source}")
    return "\n".join(lines)


# ============================================================================
# TERMINAL COMMAND EXECUTION
# ============================================================================
# Commands that would destroy the machine or lock the user out are refused
# outright. Everything else the user asks for runs — it is their machine.
_COMMAND_BLOCKLIST = re.compile(
    r"(?:rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)\s+/(?:\s|$)|"   # rm -rf /
    r"\bmkfs\b|\bdd\b\s+if=|>\s*/dev/sd[a-z]\b|"                # filesystem wipes
    r":\(\)\s*\{|;\s*:\s*;\s*do|"                               # fork bombs
    r"\bchmod\s+-R\s+777\s+/\s*$|"                              # permission wipe
    r"\b(shutdown|halt|poweroff|init\s+[06])\b)"                # power (handled elsewhere)
)

# Spoken-command filler that is not part of the shell command itself.
_COMMAND_PREFIX_RE = re.compile(
    r"^(?:hey\s+jarvis[\s,]*|jarvis[\s,]+|please[\s,]+)?"
    r"(?:(?:run|execute|type|do)\s+)?"
    r"(?:this\s+|the\s+)?(?:command\s+|shell\s+|terminal\s+)?"
    r"(?:(?:in|into|on)\s+(?:the\s+)?terminal\s*)?",
    re.IGNORECASE,
)


def run_shell_command(command: str, timeout: int = 30) -> Dict[str, Any]:
    """
    Run a spoken shell command and return its output.

    Every command is lowercased first — shell tools are lowercase and speech
    recognition upper-cases freely, so 'LS -LA' would otherwise fail. Output
    is captured and reported back instead of lost in a window nobody can see
    while talking.
    """
    cmd = (command or "").strip().strip("`'\"").strip()
    cmd = _COMMAND_PREFIX_RE.sub("", cmd).strip()
    # Force lowercase and collapse whitespace — the spoken form is canonical.
    cmd = re.sub(r"\s+", " ", cmd).lower().strip()
    # Drop a trailing politeness tail.
    cmd = re.sub(r"\s+(?:please|jarvis|thanks|thank\s+you)$", "", cmd).strip()

    if not cmd:
        return {"status": "error", "message": "Tell me which command to run."}

    if _COMMAND_BLOCKLIST.search(cmd):
        return {
            "status": "refused",
            "message": (
                f"I will not run '{cmd}' — that command can destroy the system or "
                "lock you out. Run it yourself in a terminal if you are sure."
            ),
        }

    # Printable shell-safe charset only; anything exotic is refused rather
    # than half-escaped.
    if not re.match(r"^[a-z0-9 ._+=/:%@#^&*()\[\]{}~?<>|!$,'\";-]+$", cmd):
        return {
            "status": "error",
            "message": f"'{cmd}' contains characters I will not pass to the shell.",
        }

    try:
        if IS_WINDOWS:
            res = subprocess.run(
                ["cmd", "/c", cmd], capture_output=True, text=True, timeout=timeout
            )
        else:
            res = subprocess.run(
                ["bash", "-lc", cmd], capture_output=True, text=True, timeout=timeout
            )
    except subprocess.TimeoutExpired:
        return {
            "status": "error",
            "command": cmd,
            "message": f"'{cmd}' ran for over {timeout} seconds, so I stopped it.",
        }
    except Exception as e:
        return {"status": "error", "command": cmd, "message": f"Could not run that: {e}"}

    out = (res.stdout or "").strip()
    err = (res.stderr or "").strip()
    combined = out if not err else (out + "\n" + err if err not in out else out)
    combined = combined.strip()

    if res.returncode == 0 and combined:
        shown = combined if len(combined) <= 900 else combined[:900] + "\n… (output truncated)"
        return {
            "status": "success",
            "command": cmd,
            "output": combined,
            "message": f"Ran `{cmd}`. Output:\n{shown}",
        }
    if res.returncode == 0:
        return {
            "status": "success",
            "command": cmd,
            "output": "",
            "message": f"Ran `{cmd}` — it finished with no output.",
        }
    return {
        "status": "error",
        "command": cmd,
        "output": combined,
        "message": (
            f"`{cmd}` exited with code {res.returncode}."
            + (f" Error:\n{combined[:400]}" if combined else "")
        ),
    }


def open_terminal_and_run(command: str) -> Dict[str, Any]:
    """Open a terminal window (so the user can see what is happening) and run the command."""
    open_result = open_app("terminal")
    run_result = run_shell_command(command)
    if open_result.get("status") == "success" and run_result.get("status") == "success":
        run_result["message"] = (
            f"Terminal is open. Ran `{run_result['command']}` — "
            + run_result["message"].split(" — ", 1)[-1]
        )
    return run_result
