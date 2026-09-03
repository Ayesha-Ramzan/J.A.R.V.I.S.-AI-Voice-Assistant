"""
JARVIS COMMAND ROUTER.

Turns a natural-language utterance into a structured action, then executes it.

One flag travels with every action and is what the safety rules hang off:
  * confirm — destructive, so the frontend must show a dialog and re-submit

route_command() returns None for anything that isn't a command, which is the
signal for main.py to fall through to the LLM for ordinary conversation.

Mixed Urdu/Hindi/English is handled before matching: multilingual.normalize()
rewrites recognised command vocabulary into canonical English, so every
pattern below is written once rather than three times. Anything it does not
recognise passes through untouched and reaches the language model in the
user's own words.

Pattern order matters. Specific commands are matched before general ones —
"close youtube" has to win before the generic "close <app>" rule sees it.
"""

import re
from typing import Dict, Any, Optional

import app_control
import clipboard_control
import dnd
import file_control
import media_control
import multilingual
import platform_utils as pu
import system_control
import vision
import weather
import websearch
import whatsapp
import contacts as contact_book

# ============================================================================
# PARSING
# ============================================================================
_UP = ("up", "increase", "raise", "higher", "louder", "more")
_DOWN = ("down", "decrease", "lower", "reduce", "quieter", "less", "dim")

# Spoken numbers, because recognition writes "set volume to fifty" as words
# roughly as often as digits.
_SPOKEN_NUMBERS = {
    "zero": 0, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20,
    "twenty five": 25, "thirty": 30, "thirty five": 35, "forty": 40,
    "fourty": 40, "forty five": 45, "fifty": 50, "fifty five": 55,
    "sixty": 60, "sixty five": 65, "seventy": 70, "seventy five": 75,
    "eighty": 80, "eighty five": 85, "ninety": 90, "ninety five": 95,
    "hundred": 100, "a hundred": 100, "one hundred": 100, "full": 100,
    "max": 100, "maximum": 100, "half": 50, "minimum": 0,
}

_LOUDER = ("louder", "brighter", "up", "increase", "raise", "higher", "more", "boost")
_QUIETER = ("quieter", "dimmer", "darker", "down", "decrease", "lower", "reduce", "less", "dim")


def _spoken_number(text: str) -> Optional[int]:
    """Pull a level out of a phrase, digits or words. None if there isn't one."""
    match = re.search(r"(\d{1,3})\s*(?:%|percent|percentage)?", text)
    if match:
        return int(match.group(1))

    # Longest first, so "twenty five" beats "twenty".
    for word in sorted(_SPOKEN_NUMBERS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(word)}\b", text):
            return _SPOKEN_NUMBERS[word]
    return None


def parse_level_command(low: str, kind: str) -> Optional[Dict[str, Any]]:
    """
    Decide what a volume/brightness phrase means: set, increase or decrease,
    and by how much.

    The distinction that matters is the preposition. "by 20" is a relative
    change of twenty percentage points; "to 80" is a destination, even when
    the verb is "increase". Getting these the wrong way round is the whole
    reason this is one function rather than a scatter of regexes:
    "increase volume to 80" must land on 80, not on current + 80.

    Returns {"mode": ..., "amount": ...} or None if this is not a level command.
    """
    # --- explicitly relative: "by 20", "by 20 percent" ------------------
    match = re.search(r"\bby\s+(\d{1,3})\s*(?:%|percent|percentage)?", low)
    if not match:
        match = re.search(
            r"\bby\s+(" + "|".join(sorted(_SPOKEN_NUMBERS, key=len, reverse=True)) + r")\b", low
        )
    if match:
        raw = match.group(1)
        amount = int(raw) if raw.isdigit() else _SPOKEN_NUMBERS[raw]
        if any(w in low for w in _QUIETER):
            return {"mode": "decrease", "amount": amount}
        return {"mode": "increase", "amount": amount}

    # --- explicitly absolute: "to 80", "set to 80", "make it 80", "at 80"
    # "to" is a destination regardless of the verb in front of it.
    absolute = re.search(
        r"\b(?:to|=|at)\s+(\d{1,3})\s*(?:%|percent|percentage)?", low
    ) or re.search(
        r"\b(?:set|make|put|change)\b[^.]*?\b(\d{1,3})\s*(?:%|percent|percentage)?", low
    )
    if absolute:
        return {"mode": "set", "amount": int(absolute.group(1))}

    # Word-number forms of the same thing: "set volume to fifty", "make it half".
    worded = re.search(
        r"\b(?:to|at|set|make|put)\b[^.]*?\b("
        + "|".join(sorted(_SPOKEN_NUMBERS, key=len, reverse=True))
        + r")\b",
        low,
    )
    if worded:
        return {"mode": "set", "amount": _SPOKEN_NUMBERS[worded.group(1)]}

    # --- a bare percentage with a direction: "volume 20% up" -------------
    bare = re.search(r"(\d{1,3})\s*(?:%|percent)", low)
    if bare:
        amount = int(bare.group(1))
        if any(w in low for w in _QUIETER):
            return {"mode": "decrease", "amount": amount}
        if any(w in low for w in _LOUDER):
            return {"mode": "increase", "amount": amount}
        # A percentage with no direction word reads as a destination.
        return {"mode": "set", "amount": amount}

    # --- a bare number with no unit: "make the volume 80" ---------------
    plain = re.search(r"\b(\d{1,3})\b", low)
    if plain and re.search(r"\b(set|make|put|change|to|at)\b", low):
        return {"mode": "set", "amount": int(plain.group(1))}

    # --- no number at all: direction only -------------------------------
    if any(re.search(rf"\b{w}\b", low) for w in _QUIETER):
        return {"mode": "decrease", "amount": None}
    if any(re.search(rf"\b{w}\b", low) for w in _LOUDER):
        return {"mode": "increase", "amount": None}

    return None


def _action(
    name: str,
    params: Optional[Dict[str, Any]] = None,
    confirm: bool = False,
    owner_only: bool = False,
    prompt: str = "",
) -> Dict[str, Any]:
    return {
        "action": name,
        "params": params or {},
        "confirm": confirm,
        "owner_only": owner_only,
        "prompt": prompt,
    }


def _strip_prefix(text: str, *phrases: str) -> str:
    out = text
    for phrase in phrases:
        out = re.sub(rf"^\s*{phrase}\s*", "", out, flags=re.IGNORECASE)
    return out.strip(" .,'\"")


# Filler words that surround a spoken name but are not part of it:
# "create folder BY THIS NAME ash", "make folder CALLED ash please",
# "delete the folder NAMED ash for me".
_ENTITY_FILLER_RE = re.compile(
    r"\b(?:by|with|this|that|the|a|an|of|to|as|is|it|please|for|me|"
    r"jarvis|name|named|called|titled|title|new|create|make|delete|remove|"
    r"open|find|folder|directory|dir|file)\b",
    re.IGNORECASE,
)

# Patterns that explicitly introduce a name — matched first so the segment
# after them is taken whole before any filler-stripping happens.
_NAME_INTRO_RE = re.compile(
    r"(?:by\s+(?:this|that|the)?\s*name|with\s+(?:the\s+)?name|"
    r"called|named|titled|name)\s+(.+?)\s*$",
    re.IGNORECASE,
)


def _clean_entity_name(raw: str) -> str:
    """
    Reduce a captured file/folder phrase to just the name the user said.

    "by this name ash" -> "ash"
    "called project files please" -> "project files"
    "\"my stuff\"" -> "my stuff"
    "ash" -> "ash"

    A quoted segment always wins. Otherwise, if an introducing phrase
    ("called", "named", "by this name", ...) is present, everything after the
    LAST one is the name. As a final resort the filler words are stripped
    from the whole capture and whatever survives is the name.
    """
    text = (raw or "").strip().strip("?.!,").strip()
    if not text:
        return ""

    # Quoted names are unambiguous.
    quoted = re.search(r"[\"'\u201c\u201d''](.+?)[\"'\u201c\u201d'']", text)
    if quoted and quoted.group(1).strip():
        return quoted.group(1).strip()

    # Prefer the segment after an explicit introducing phrase.
    matches = list(_NAME_INTRO_RE.finditer(text))
    if matches:
        candidate = matches[-1].group(1).strip()
        # "name ash for me" — drop a trailing politeness tail.
        candidate = re.sub(
            r"\s+(?:please|for\s+me|thanks|thank\s+you)\s*$", "", candidate,
            flags=re.IGNORECASE,
        ).strip()
        if candidate:
            return candidate

    # No introducing phrase: strip filler words from the whole capture.
    cleaned = _ENTITY_FILLER_RE.sub(" ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -_'\".,")
    return cleaned


def route_command(message: str) -> Optional[Dict[str, Any]]:
    """Match an utterance to an action, or return None to let the LLM answer."""
    text = (message or "").strip()
    if not text:
        return None

    # Mixed-language commands become canonical English before any matching.
    text = multilingual.normalize(text)

    low = text.lower().strip(" .!?")
    # "Jarvis, turn off wifi" -> "turn off wifi"
    low = re.sub(r"^(hey\s+)?jarvis[\s,]*", "", low).strip()

    # ------------------------------------------------------ do not disturb
    # Placed first: "don't wake up for an hour" contains "wake"/"up" tokens
    # that later rules would otherwise claim.
    if re.search(r"\b(do not disturb|dont disturb|don't disturb)\b", low) or re.search(
        r"\bdon'?t\s+(wake|listen|respond)\b", low
    ):
        if re.search(r"\b(stop|end|cancel|off|resume|disable)\b", low) and re.search(
            r"\b(do not disturb|dnd)\b", low
        ):
            return _action("dnd_off")
        minutes = dnd.parse_duration(low) or 60
        return _action("dnd_on", {"minutes": minutes})

    if re.search(r"\b(stop do not disturb|start listening again|you can listen again|wake up again)\b", low):
        return _action("dnd_off")

    if re.fullmatch(r"(go quiet|be quiet|sleep for a while)", low):
        return _action("dnd_on", {"minutes": dnd.parse_duration(low) or 60})

    # ---------------------------------------------------------------- power
    if re.search(r"\b(shut ?down|power off|turn off (the )?(pc|computer|system|laptop))\b", low):
        return _action(
            "shutdown",
            confirm=True,
            prompt="Shut down this machine now? Any unsaved work will be lost.",
        )

    if re.search(r"\b(restart|reboot)\b.*\b(pc|computer|system|laptop|machine)\b", low) or re.fullmatch(
        r"(restart|reboot)", low
    ):
        return _action(
            "restart",
            confirm=True,
            prompt="Restart this machine now? Any unsaved work will be lost.",
        )

    # -------------------------------------------------------------- battery
    if re.search(r"\bbattery\b|\bcharg(e|ing)\b.*\b(status|level|percent)", low):
        return _action("battery")

    # -------------------------------------------------------------- weather
    if re.search(
        r"\b(weather|temperature|forecast|rain|raining|snow|sunny|humid|"
        r"how (hot|cold) is it|how(?:'s| is)? it outside)\b",
        low,
    ):
        city = ""
        for pattern in (
            r"\bforecast\s+(?:in|at|for|of)\s+(.+)",
            r"\bweather\s+(?:in|at|for|of)\s+(.+)",
            r"\btemperature\s+(?:in|at|for|of)\s+(.+)",
        ):
            match = re.search(pattern, low)
            if match:
                city = match.group(1).strip(" ?.")
                # "weather for tomorrow" names a time, not a place.
                if city in ("today", "tomorrow", "the week", "this week", "now"):
                    city = ""
                break

        # A forecast is a different question from current conditions, and
        # asking for "the week" should not answer with one temperature.
        wants_forecast = bool(
            re.search(r"\b(forecast|tomorrow|this week|next few days|coming days|rest of the week)\b", low)
        )
        if wants_forecast:
            days = 7 if re.search(r"\b(week|7 days|seven days)\b", low) else 3
            return _action("forecast", {"city": city, "days": days})

        return _action("weather", {"city": city})

    # ----------------------------------------------------------------- wifi
    if re.search(r"\bwi[\s-]?fi\b|\bwireless\b", low):
        if re.search(r"\b(connect|join|pair|find|search)\b", low):
            return _action("wifi_connect_nearest")
        if re.search(r"\b(turn on|enable|switch on|start)\b", low):
            return _action("wifi_on")
        if re.search(r"\b(turn off|disable|switch off|stop)\b", low):
            return _action("wifi_off")
        return _action("wifi_status")

    # ------------------------------------------------------------ bluetooth
    if re.search(r"\bbluetooth\b", low):
        if re.search(r"\bconnect\b", low):
            return _action("bluetooth_connect_nearest")
        if re.search(r"\b(turn on|enable|switch on)\b", low):
            return _action("bluetooth_on")
        if re.search(r"\b(turn off|disable|switch off)\b", low):
            return _action("bluetooth_off")
        return _action("bluetooth_status")

    # --------------------------------------------------------------- volume
    if re.search(r"\b(volume|sound|audio|loud(er|ness)?|quieter)\b", low):
        if re.search(r"\b(mute|silence|unmute)\b", low):
            return _action("volume_mute")

        parsed = parse_level_command(low, "volume")
        if parsed:
            return _action("volume_level", parsed)

    if re.fullmatch(r"(mute|unmute)", low):
        return _action("volume_mute")

    # ----------------------------------------------------------- brightness
    # "brighter", "dimmer" and "darker" carry the noun implicitly — "make my
    # screen brighter" never says the word "brightness".
    if re.search(
        r"\bbright(ness|er)?\b|\bscreen\s+(light|dim)\b|\bdim(mer)?\b|\bdarker\b", low
    ):
        parsed = parse_level_command(low, "brightness")
        if parsed:
            return _action("brightness_level", parsed)
        # Named brightness with no direction and no number: nudge it up, which
        # is what "brightness" alone almost always means.
        return _action("brightness_level", {"mode": "increase", "amount": None})

    # ------------------------------------------------------- screen vision
    # Before the generic app rules: "what's on my screen" is not "open screen".
    if re.search(
        r"\b(what(?:'s| is)?\s+on\s+(?:my\s+)?screen|read\s+(?:my\s+)?screen|"
        r"look\s+at\s+(?:my\s+)?screen|describe\s+(?:my\s+)?screen|"
        r"what\s+am\s+i\s+looking\s+at|explain\s+(?:this\s+)?(?:screen|error))\b",
        low,
    ):
        return _action("screen_describe", {"question": text})

    if re.search(r"\btake\s+a?\s*screenshot\b", low):
        return _action("screen_describe", {"question": ""})

    # --------------------------------------------------------------- media
    if re.search(r"\b(what(?:'s| is)?\s+(playing|this song)|now playing|current track)\b", low):
        return _action("media_now_playing")

    if re.search(r"\b(next|skip)\s+(track|song|music)\b", low) or re.fullmatch(r"(next|skip)", low):
        return _action("media_next")

    if re.search(r"\b(previous|last|back)\s+(track|song)\b", low) or re.fullmatch(r"previous", low):
        return _action("media_previous")

    if re.search(r"\b(pause|stop)\s+(the\s+)?(music|song|track|playback|media|video)\b", low):
        action = "media_stop" if "stop" in low else "media_pause"
        return _action(action)
    if re.fullmatch(r"pause", low):
        return _action("media_pause")

    if re.search(r"\b(play|resume)\s+(the\s+)?(music|song|track|playback|media)\b", low):
        return _action("media_play")
    if re.fullmatch(r"(play|resume)", low):
        return _action("media_play")

    # ------------------------------------------------------------ clipboard
    if re.search(r"\bpaste\s+(the\s+)?last\s+(thing|item|one)\b", low):
        return _action("clipboard_paste_last", {"offset": 1})

    match = re.search(r"\bpaste\s+the\s+(?:thing|one)\s+before\s+last\b", low)
    if match:
        return _action("clipboard_paste_last", {"offset": 2})

    if re.search(r"\bcopy\s+(that|this|it|the selection)\b", low) or re.fullmatch(r"copy", low):
        return _action("clipboard_copy")

    if re.fullmatch(r"paste( that| this| it)?", low):
        return _action("clipboard_paste")

    if re.search(r"\bclipboard\s+history\b", low) or re.search(r"\bwhat.*\bon\s+the\s+clipboard\b", low):
        return _action("clipboard_history")

    # -------------------------------------------------------------- youtube
    # Matched before the general search and app rules.
    if re.search(r"\byoutube\b", low):
        if re.search(r"\b(close|quit|exit|shut)\b", low):
            return _action("youtube_close")

        match = re.search(
            r"\byoutube\s+(?:and\s+)?(?:search\s+(?:for\s+)?|play\s+|and\s+play\s+)?(.+)", low
        )
        query = ""
        if match:
            query = match.group(1).strip(" .,'\"")
            # Strip a leading verb the pattern left behind ("open youtube and
            # search cats" -> "cats").
            query = re.sub(r"^(?:search\s+for|search|play|open|and)\s+", "", query).strip()
        if query and query not in ("open", "close"):
            return _action("youtube_search", {"query": query})
        return _action("youtube_open")

    # ------------------------------------------------------------- whatsapp
    # Contacts may be a number or a spoken NAME ("call Saima", where the
    # contact is saved as "Saima Sis"). Resolution happens in the handler via
    # the contact book; here we just capture whatever follows the verb.

    # "save contact <name> <number>" — the name is everything before the
    # final number token; the \s+ boundary stops the number group from
    # eating the tail of a name ("saima sis" must not become "saima s").
    save_match = re.search(
        r"\b(?:save|add|store)\s+(?:a\s+)?contact\s+(.+?)\s+([+\d][\d\s()-]{6,})\s*$",
        low,
    )
    if save_match:
        return _action(
            "contact_save",
            {"name": save_match.group(1).strip(), "phone_number": save_match.group(2).strip()},
        )

    # "what is saima's number" / "saima ka number"
    if re.search(r"\b(number|nambar)\b", low) and not re.search(r"\b(call|text|message)\b", low):
        who = re.search(r"\b(?:what(?:'?s| is)?\s+|ka\s+)?(.+?)(?:'s)?\s+(?:ka\s+)?number\b", low)
        if who:
            name = _clean_entity_name(who.group(1))
            if name:
                return _action("contact_lookup", {"name": name})

    # Video before voice, since "video call" contains "call".
    # Plain "call <name>" is included: for a known contact that means a
    # WhatsApp voice call — the way people actually phrase it.
    if (
        re.search(r"\bwhatsapp\b", low)
        or re.search(r"\b(video|voice)\s+call\b", low)
        or re.search(r"\b(?:call|dial)\s+[a-z]", low)
    ):
        contact_match = re.search(r"([+\d][\d\s()-]{6,})", text)
        if contact_match:
            contact = contact_match.group(1).strip()
        else:
            # Spoken name: everything after the verb, cleaned of filler.
            name_match = re.search(
                r"\b(?:video\s*call|voice\s*call|call|whatsapp\s+(?:video\s*call|voice\s*call|call))\s+"
                r"(.+?)\s*(?:on\s+whatsapp)?\s*$",
                low,
            )
            contact = _clean_entity_name(name_match.group(1)) if name_match else None

        if re.search(r"\bvideo\s*call\b", low):
            if not contact:
                return _action("whatsapp_call_no_number", {"call_type": "video"})
            return _action(
                "whatsapp_video_call",
                {"contact": contact},
                confirm=True,
                prompt=f"Open a WhatsApp video call with {contact}?",
            )

        if re.search(r"\b(voice\s*call|call)\b", low) and re.search(r"\bwhatsapp\b", low):
            if not contact:
                return _action("whatsapp_call_no_number", {"call_type": "voice"})
            return _action(
                "whatsapp_voice_call",
                {"contact": contact},
                confirm=True,
                prompt=f"Open a WhatsApp voice call with {contact}?",
            )

        # Plain "call <name>" also means a WhatsApp call when the name is a
        # known contact — the common way people phrase it.
        if not re.search(r"\bwhatsapp\b", low) and contact:
            return _action(
                "whatsapp_voice_call",
                {"contact": contact},
                confirm=True,
                prompt=f"Call {contact} on WhatsApp?",
            )

    # "text/message <contact> saying <message>" — a bare "text saima hi"
    # (no 'saying') is the same thing: everything after the name is the text.
    send_match = re.search(
        r"\b(?:text|message|whatsapp\s+message|whatsapp\s+text)\s+(.+?)\s*"
        r"(?:on\s+whatsapp)?\s*(?:saying|that says|telling (?:her|him|them) that|:)\s+(.+)",
        low,
    )
    if not send_match:
        # Bare form: "text saima hi", "message saima sis i am coming".
        # Where the name ends and the text starts is only knowable from the
        # contact book ("saima sis" is one person, "hi" is the message), so a
        # known-contact prefix split is tried before the positional guess.
        rest_match = re.search(r"\b(?:text|message)\s+(.+)$", low)
        if rest_match:
            split = contact_book.split_name_and_message(rest_match.group(1))
            if split:
                contact, body = split
                contact = _clean_entity_name(contact)
                if contact and body:
                    return _action(
                        "whatsapp_send",
                        {"contact": contact, "message": body},
                        confirm=True,
                        prompt=f'Send "{body}" to {contact} on WhatsApp?',
                    )
            # No known contact matched — guess positionally: first token is
            # the name, the rest is the message.
            send_match = re.search(r"\b(?:text|message)\s+([a-z][\w'.-]{0,30}?)\s+(.+)$", low)
    if send_match:
        contact = _clean_entity_name(send_match.group(1))
        body = send_match.group(2).strip(" .,'\"")
        if contact and body:
            return _action(
                "whatsapp_send",
                {"contact": contact, "message": body},
                confirm=True,
                prompt=f'Send "{body}" to {contact} on WhatsApp?',
            )

    if re.search(r"\bwhatsapp\b", low):
        contact = None
        match = re.search(r"(?:chat with|message|to)\s+(.+)$", low)
        if match:
            contact = _clean_entity_name(match.group(1))
        return _action("open_whatsapp", {"contact": contact})

    # --------------------------------------------------------------- google
    # "open google and search X" wants the browser; a plain "google X" wants
    # the answer spoken back, which is the more useful default for voice.
    match = re.search(
        r"\bopen\s+google\b(?:\s+(?:and\s+)?(?:search\s+(?:for\s+)?)?(.+))?", low
    )
    if match:
        return _action("google_open", {"query": (match.group(1) or "").strip()})

    # Checked before the pattern below, which would otherwise capture the
    # pronoun in "google it" and search for the literal word "it".
    if re.fullmatch(r"(search google|google it|google that|search the web|search online)", low):
        return _action("web_search", {"query": ""})

    match = re.search(
        r"\b(?:google|search\s+(?:google\s+|the\s+web\s+|online\s+)?for|search\s+for|"
        r"search\s+google|look\s+up|web\s+search)\s+(.+)",
        low,
    )
    if match:
        return _action("web_search", {"query": match.group(1).strip(" ?.")})

    # ----------------------------------------------------------------- news
    if re.search(r"\bnews\b|\bheadlines\b", low):
        topic = ""
        match = re.search(r"(?:news|headlines)\s+(?:about|on|for|regarding)\s+(.+)", low)
        if match:
            topic = match.group(1).strip()
        else:
            match = re.search(r"(?:latest|today's|todays)\s+(.+?)\s+news", low)
            if match:
                topic = match.group(1).strip()
        return _action("news", {"topic": topic})

    # ---------------------------------------------------------------- files
    match = re.search(
        r"\b(?:create|make|new)\s+(?:a\s+)?(?:folder|directory|dir)\s+(?:called\s+|named\s+)?(.+)",
        low,
    )
    if match:
        name = _clean_entity_name(match.group(1))
        if name:
            return _action("folder_create", {"path": name})
    if re.search(r"\bmake\s+directory\b|\bmkdir\b", low):
        path = _clean_entity_name(_strip_prefix(low, r"make directory", r"mkdir"))
        if path:
            return _action("folder_create", {"path": path})

    match = re.search(
        r"\b(?:delete|remove|rm)\s+(?:the\s+)?(?:folder|directory|dir)\s+(?:called\s+|named\s+)?(.+)",
        low,
    )
    if match:
        path = _clean_entity_name(match.group(1))
        if path:
            return _action(
                "folder_delete",
                {"path": path},
                confirm=True,
                prompt=f"Delete the folder '{path}' and everything inside it? This cannot be undone.",
            )

    match = re.search(r"\b(?:find|search for|locate)\s+(?:the\s+)?file\s+(?:called\s+|named\s+|by\s+(?:this|the)\s+name\s+)?(.+)", low)
    if match:
        name = _clean_entity_name(match.group(1))
        if name:
            return _action("file_find", {"name": name})

    match = re.search(r"\bopen\s+(?:the\s+)?file\s+(.+)", low)
    if match:
        name = _clean_entity_name(match.group(1))
        if name:
            return _action("file_open", {"path": name})

    # ------------------------------------------------------- open a folder
    # Two shapes: the word "folder" is said explicitly, or the name is one of
    # the standard folders and needs no noun ("open Downloads").
    match = re.search(
        r"\bopen\s+(?:my\s+|the\s+)?(?:folder|directory|dir)\s+(?:called\s+|named\s+)?(.+)", low
    )
    if match:
        name = _clean_entity_name(match.group(1))
        if name:
            return _action("folder_open", {"name": name})

    match = re.search(
        r"\bopen\s+(?:my\s+|the\s+)?(.+?)\s+(?:folder|directory|dir)\b", low
    )
    if match:
        name = _clean_entity_name(match.group(1))
        if name:
            return _action("folder_open", {"name": name})

    match = re.search(r"\b(?:open|show|go to)\s+(?:my\s+|the\s+)?([\w .-]{2,40})$", low)
    if match:
        candidate = match.group(1).strip()
        # Only claim this for names that are actually standard folders. Any
        # other bare "open X" is far more likely to mean an application, and
        # is left to the app rule further down.
        if candidate.lower() in file_control.COMMON_FOLDERS:
            return _action("folder_open", {"name": candidate})

    # ------------------------------------------------- terminal commands
    # "run ls", "execute ls -la", "type df -h in the terminal",
    # "open terminal and run ls" — the command runs and the output is read
    # back. Placed before the app rule so "run X" never means "launch app X".
    term_match = (
        re.search(r"\bopen\s+(?:a\s+|the\s+)?terminal\s+and\s+(?:run\s+|execute\s+|type\s+)?(.+)$", low)
        or re.search(r"\b(?:in|into|on)\s+(?:the\s+)?terminal\s+(?:run\s+|execute\s+|type\s+)?(.+)$", low)
        or re.search(r"\btype\s+(.+?)\s+(?:in|into)\s+(?:the\s+)?terminal\s*$", low)
        or re.search(r"\b(?:run|execute)\s+(?:this\s+|the\s+)?(?:shell\s+|terminal\s+)?command\s+(.+)$", low)
        or re.search(r"\b(?:run|execute)\s+(.+)$", low)
    )
    if term_match:
        command = term_match.group(1).strip(" .,!?'\"")
        if command and command not in ("a command", "command", "something"):
            open_first = bool(re.match(r"^open\s+(?:a\s+|the\s+)?terminal", low))
            return _action(
                "terminal_open_run" if open_first else "terminal_run",
                {"command": command},
            )

    # ----------------------------------------------------------------- apps
    match = re.search(r"\b(?:close|quit|kill|exit)\s+(?:the\s+)?(?:app\s+)?([\w .+-]{2,40})$", low)
    if match:
        name = match.group(1).strip()
        if name not in ("app", "application", "window", "it"):
            return _action("app_close", {"name": name})

    match = re.search(r"\b(?:open|launch|start|run)\s+(?:the\s+)?(?:app\s+)?([\w .+-]{2,40})$", low)
    if match:
        name = match.group(1).strip()
        if name not in ("app", "application", "it", "up"):
            return _action("app_open", {"name": name})

    return None


# ============================================================================
# EXECUTION
# ============================================================================
def execute_action(
    action: str,
    params: Optional[Dict[str, Any]] = None,
    mode: str = "guest",
    confirmed: bool = False,
) -> Dict[str, Any]:
    """
    Run one action and return {"reply": str, "result": dict}.

    Destructive actions re-check `confirmed` here rather than trusting the UI,
    so a hand-crafted request cannot skip the confirmation step.
    """
    params = params or {}

    # ------------------------------------------------------------ system
    if action == "shutdown":
        result = system_control.execute_system_shutdown(confirm=confirmed)
        return {"reply": result.get("message", "Shutting down."), "result": result}

    if action == "restart":
        result = system_control.execute_system_restart(confirm=confirmed)
        return {"reply": result.get("message", "Restarting."), "result": result}

    if action == "battery":
        result = system_control.get_battery_status()
        return {"reply": result.get("message", "Battery status unavailable."), "result": result}

    if action == "volume_mute":
        result = system_control.toggle_mute()
        return {"reply": result.get("message", "Toggled mute."), "result": result}

    if action in ("volume_level", "brightness_level"):
        kind = "volume" if action == "volume_level" else "brightness"
        result = system_control.set_level(
            kind, params.get("mode", "increase"), params.get("amount")
        )
        return {"reply": result.get("message", ""), "result": result}

    # Older action names, kept so a stored confirmation or an external caller
    # using them still works.
    if action in ("volume_up", "volume_down", "volume_set"):
        sub = action.split("_", 1)[1]
        result = system_control.execute_volume_control(sub, params.get("value", "10%"))
        return {"reply": result.get("message", ""), "result": result}

    if action in ("brightness_up", "brightness_down"):
        sub = action.split("_")[1]
        result = system_control.execute_brightness_control(sub, params.get("value", "10%"))
        return {"reply": result.get("message", ""), "result": result}

    if action == "wifi_status":
        result = system_control.get_wifi_status()
        return {"reply": result.get("message", ""), "result": result}

    if action == "wifi_connect_nearest":
        result = system_control.connect_nearest_wifi()
        return {"reply": result.get("message", ""), "result": result}

    if action in ("wifi_on", "wifi_off"):
        result = system_control.set_wifi(action == "wifi_on")
        return {"reply": result.get("message", ""), "result": result}

    if action == "bluetooth_status":
        result = system_control.get_bluetooth_status()
        return {"reply": result.get("message", ""), "result": result}

    if action in ("bluetooth_on", "bluetooth_off"):
        result = system_control.set_bluetooth(action == "bluetooth_on")
        return {"reply": result.get("message", ""), "result": result}

    if action == "bluetooth_connect_nearest":
        result = system_control.connect_nearest_bluetooth()
        return {"reply": result.get("message", ""), "result": result}

    # ----------------------------------------------------------- weather
    if action == "weather":
        result = weather.get_weather(params.get("city", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "forecast":
        result = weather.get_forecast(params.get("city", ""), int(params.get("days", 3)))
        return {"reply": result.get("message", ""), "result": result}

    # ------------------------------------------------------------- media
    if action.startswith("media_"):
        sub = action.split("_", 1)[1]
        if sub == "now_playing":
            result = media_control.now_playing()
        else:
            result = media_control.media_command(sub)
        return {"reply": result.get("message", ""), "result": result}

    # --------------------------------------------------------- clipboard
    if action == "clipboard_copy":
        result = clipboard_control.copy_selection()
        return {"reply": result.get("message", ""), "result": result}

    if action == "clipboard_paste":
        result = clipboard_control.paste_selection()
        return {"reply": result.get("message", ""), "result": result}

    if action == "clipboard_paste_last":
        result = clipboard_control.paste_last(int(params.get("offset", 1)))
        return {"reply": result.get("message", ""), "result": result}

    if action == "clipboard_history":
        result = clipboard_control.get_history()
        return {"reply": result.get("message", ""), "result": result}

    # ------------------------------------------------------------ vision
    if action == "screen_describe":
        result = vision.describe_screen(params.get("question", ""))
        return {"reply": result.get("message", result.get("description", "")), "result": result}

    # --------------------------------------------------- do not disturb
    if action == "dnd_on":
        result = dnd.enable(int(params.get("minutes", 60)))
        dnd.sync_desktop_dnd(True)
        return {"reply": result.get("message", ""), "result": result}

    if action == "dnd_off":
        result = dnd.disable()
        dnd.sync_desktop_dnd(False)
        return {"reply": result.get("message", ""), "result": result}

    # -------------------------------------------------------------- apps
    if action == "app_open":
        result = app_control.open_app(params.get("name", ""))
        return {"reply": result.get("message", ""), "result": result}

    # ---------------------------------------------------------- terminal
    if action == "terminal_run":
        result = app_control.run_shell_command(params.get("command", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "terminal_open_run":
        result = app_control.open_terminal_and_run(params.get("command", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "app_close":
        result = app_control.close_app(params.get("name", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "web_search":
        query = params.get("query", "")
        if not query:
            return {
                "reply": "What would you like me to search for?",
                "result": {"status": "needs_input"},
            }
        result = websearch.search_and_summarize(query)
        return {"reply": result.get("message", ""), "result": result}

    # Kept as a separate action: opening the browser and answering out loud
    # are different requests, and "open google" means the former.
    if action in ("google_open", "google_search"):
        result = app_control.google_search(params.get("query", ""))
        return {"reply": result.get("message", ""), "result": result}

    # ----------------------------------------------------------- youtube
    if action == "youtube_open":
        result = app_control.open_youtube("")
        return {"reply": result.get("message", ""), "result": result}

    if action == "youtube_search":
        result = app_control.open_youtube(params.get("query", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "youtube_close":
        result = app_control.close_youtube()
        return {"reply": result.get("message", ""), "result": result}

    # ---------------------------------------------------------- whatsapp
    if action == "open_whatsapp":
        result = whatsapp.open_whatsapp(params.get("contact"))
        reply = result.get("message", "")
        if result.get("note"):
            reply = f"{reply} {result['note']}"
        return {"reply": reply.strip(), "result": result}

    if action == "whatsapp_send":
        result = whatsapp.send_whatsapp_message(
            params.get("contact", ""), params.get("message", "")
        )
        reply = result.get("message", "")
        if result.get("warning"):
            reply = f"{reply} {result['warning']}"
        return {"reply": reply.strip(), "result": result}

    if action == "whatsapp_voice_call":
        result = whatsapp.start_voice_call(params.get("contact", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "whatsapp_video_call":
        result = whatsapp.start_video_call(params.get("contact", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "whatsapp_call_no_number":
        kind = params.get("call_type", "voice")
        return {
            "reply": (
                f"Tell me the number to {kind} call, including the country code — "
                "for example, WhatsApp video call +92 300 1234567."
            ),
            "result": {"status": "needs_input"},
        }

    # ------------------------------------------------------------- contacts
    if action == "contact_save":
        result = contact_book.save_contact(
            params.get("name", ""), params.get("phone_number", "")
        )
        return {"reply": result.get("message", ""), "result": result}

    if action == "contact_lookup":
        result = contact_book.find_contact(params.get("name", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "news":
        result = app_control.get_news(params.get("topic", ""))
        return {"reply": app_control.format_news(result), "result": result}

    # ------------------------------------------------------------- files
    if action == "folder_create":
        result = file_control.create_folder(params.get("path", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "folder_delete":
        result = file_control.delete_folder(params.get("path", ""), confirm=confirmed)
        return {"reply": result.get("message", ""), "result": result}

    if action == "folder_open":
        result = file_control.open_folder(params.get("name", ""))
        return {"reply": result.get("message", ""), "result": result}

    if action == "file_find":
        result = file_control.find_files(params.get("name", ""))
        return {"reply": file_control.format_find_results(result), "result": result}

    if action == "file_open":
        result = file_control.open_file(params.get("path", ""))
        return {"reply": result.get("message", ""), "result": result}

    return {
        "reply": f"I do not know how to perform '{action}'.",
        "result": {"status": "error", "message": f"Unknown action: {action}"},
    }
