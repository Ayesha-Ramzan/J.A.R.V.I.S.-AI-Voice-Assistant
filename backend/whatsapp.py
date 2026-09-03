"""
JARVIS WHATSAPP INTEGRATION.

What is and is not possible here, because the difference matters:

  * Sending a text is possible. The official `https://wa.me/<number>?text=`
    link opens a chat with the message pre-filled; one keypress sends it.
    pywhatkit can additionally automate that keypress, which is faster but
    drives the UI with synthetic input and carries some account risk — so it
    is opt-in per call, never the default.

  * Placing a call is possible only up to opening the call UI. WhatsApp
    publishes no calling API. The desktop client registers a `whatsapp://`
    URI handler that opens a chat, and the call button is then one click away.
    Anything more would mean clicking through the interface with synthetic
    input, which is exactly what gets accounts flagged.

So calls here open the chat and say plainly that the last click is yours.
That is a real, working shortcut — and it is honest about where it stops.
"""

import re
import urllib.parse
from typing import Any, Dict, Optional

import platform_utils as pu
import contacts as contact_book


def resolve_contact(contact: str) -> Dict[str, Any]:
    """
    Turn whatever was said into a phone number.

    Digits pass straight through. Anything else is treated as a spoken name
    and fuzzy-matched against the contact book, so "Saima" finds the contact
    saved as "Saima Sis".
    """
    raw = (contact or "").strip()
    if not raw:
        return {"status": "error", "message": "Tell me who to contact."}

    if re.search(r"\d{7,}", raw):
        return {"status": "success", "number": _clean_number(raw), "input": raw}

    found = contact_book.find_contact(raw)
    if found.get("status") == "found":
        return {"status": "success", "number": found["number"], "name": found["name"]}
    return {"status": "error", "message": found.get("message", f"I could not find '{raw}'.")}


def _clean_number(phone_number: str) -> str:
    """Reduce a spoken or typed number to the digits wa.me expects."""
    digits = re.sub(r"\D", "", phone_number or "")
    return digits


def _validate(phone_number: str) -> Optional[Dict[str, Any]]:
    """Reject anything that is not a plausible international number."""
    digits = _clean_number(phone_number)
    if not digits:
        return pu.err("I need a phone number to do that.")
    # E.164 allows 8-15 digits; below that it is a misheard fragment.
    if len(digits) < 8:
        return pu.err(
            f"'{phone_number}' is too short to be a phone number. "
            "Include the country code, like +92 300 1234567."
        )
    if len(digits) > 15:
        return pu.err(f"'{phone_number}' has too many digits to be a phone number.")
    return None


def _open(url: str) -> Dict[str, Any]:
    """Hand a URL or URI to the desktop, whichever platform this is."""
    try:
        if pu.IS_WINDOWS:
            pu.launch(["cmd", "/c", "start", "", url])
            return {"status": "success"}

        opener = pu.have("xdg-open", "gio")
        if not opener:
            return pu.err("No URL handler is available on this system.")

        argv = [opener, url] if opener == "xdg-open" else [opener, "open", url]
        pu.launch(argv)
        return {"status": "success"}
    except Exception as e:
        return pu.err(f"Could not open WhatsApp: {e}")


# ============================================================================
# MESSAGING
# ============================================================================
def send_whatsapp_message(
    phone_number: str, message: str, auto_send: bool = False
) -> Dict[str, Any]:
    """
    Open a WhatsApp chat with the message pre-filled.

    `phone_number` may be a number or a spoken contact name ("Saima"); names
    are resolved through the contact book. `auto_send=True` additionally uses
    pywhatkit to press Enter. That is the part carrying account-detection
    risk, so it stays off unless explicitly requested and falls back to the
    safe path if pywhatkit is unavailable.
    """
    if not (message or "").strip():
        return pu.err("Tell me what the message should say.")

    if not pu.is_online():
        return pu.offline_message("send a WhatsApp message")

    resolved = resolve_contact(phone_number)
    if resolved.get("status") != "success":
        return resolved

    digits = resolved["number"]
    display = resolved.get("name") or digits

    if auto_send:
        result = _send_via_pywhatkit(digits, message)
        if result is not None:
            return result
        # pywhatkit missing or broken — fall through to the link method.

    url = f"https://wa.me/{digits}?text=" + urllib.parse.quote(message)
    opened = _open(url)
    if opened.get("status") != "success":
        return opened

    preview = message if len(message) <= 60 else message[:60] + "…"
    return {
        "status": "success",
        "number": digits,
        "name": display,
        "message": (
            f"I have opened the WhatsApp chat with {display} and filled in: \"{preview}\". "
            "Press Enter to send it."
        ),
        "note": "The message is typed and ready — the send is yours to confirm.",
    }


def _send_via_pywhatkit(digits: str, message: str) -> Optional[Dict[str, Any]]:
    """
    Fully automated send. Returns None if pywhatkit cannot be used at all.

    pywhatkit drives the browser with synthetic keyboard input, so it needs a
    real graphical session and a logged-in WhatsApp Web.
    """
    try:
        import pywhatkit
    except ImportError:
        return None

    try:
        pywhatkit.sendwhatmsg_instantly(
            phone_no=f"+{digits}",
            message=message,
            wait_time=15,
            tab_close=True,
            close_time=3,
        )
        return {
            "status": "success",
            "number": digits,
            "message": f"WhatsApp message sent to {digits}.",
            "warning": (
                "Sent by automating WhatsApp Web. That carries some account-detection "
                "risk, so use it sparingly."
            ),
        }
    except Exception as e:
        print(f"pywhatkit send failed, falling back to the link method: {e}")
        return None


# ============================================================================
# CALLING
# ============================================================================
def _call(contact: str, video: bool) -> Dict[str, Any]:
    """
    Open the WhatsApp chat ready for a call.

    `contact` may be a number or a spoken name; names resolve through the
    contact book, so "call Saima" works when the contact is "Saima Sis".
    """
    resolved = resolve_contact(contact)
    if resolved.get("status") != "success":
        return resolved

    digits = resolved["number"]
    display = resolved.get("name") or digits
    kind = "video call" if video else "voice call"

    # The desktop client's URI handler opens the chat directly; wa.me is the
    # web fallback when the desktop app is not installed.
    opened = _open(f"whatsapp://send?phone={digits}")
    if opened.get("status") != "success":
        opened = _open(f"https://wa.me/{digits}")
        if opened.get("status") != "success":
            return opened

    return {
        "status": "partial",
        "number": digits,
        "name": display,
        "call_type": "video" if video else "voice",
        "message": (
            f"I have opened the WhatsApp chat with {display} for a {kind}. "
            f"Tap the {'video' if video else 'call'} button to connect — WhatsApp has no "
            "API that lets me place the call itself, and automating the button would put "
            "the account at risk."
        ),
        "note": f"Chat opened; press the {kind} button to connect.",
    }


def start_voice_call(phone_number: str) -> Dict[str, Any]:
    """Open the WhatsApp chat ready for a voice call."""
    return _call(phone_number, video=False)


def start_video_call(phone_number: str) -> Dict[str, Any]:
    """Open the WhatsApp chat ready for a video call."""
    return _call(phone_number, video=True)


def open_whatsapp(contact: Optional[str] = None) -> Dict[str, Any]:
    """Open WhatsApp, optionally focused on one contact's chat."""
    if contact:
        # A spoken name resolves through the contact book first.
        if not re.search(r"\d{7,}", contact):
            resolved = resolve_contact(contact)
            if resolved.get("status") == "success":
                contact = resolved["number"]
            else:
                return resolved

        digits = _clean_number(contact)
        if digits:
            opened = _open(f"whatsapp://send?phone={digits}")
            if opened.get("status") != "success":
                opened = _open(f"https://wa.me/{digits}")
            if opened.get("status") == "success":
                return pu.ok(f"Opening the WhatsApp chat with {digits}.", number=digits)
            return opened

    # No contact: just bring the app up.
    if pu.IS_WINDOWS:
        opened = _open("whatsapp:")
    elif pu.have("whatsapp-for-linux"):
        try:
            pu.launch(["whatsapp-for-linux"])
            return pu.ok("Opening WhatsApp.")
        except Exception:
            opened = _open("https://web.whatsapp.com")
    else:
        opened = _open("https://web.whatsapp.com")

    if opened.get("status") != "success":
        return opened
    return pu.ok("Opening WhatsApp.")
