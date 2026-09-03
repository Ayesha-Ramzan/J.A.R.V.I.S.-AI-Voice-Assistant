"""
JARVIS MULTI-LANGUAGE COMMAND NORMALISATION.

The user speaks English, Urdu and Hindi, usually mixed inside one sentence
("jarvis volume thora kam karo", "chrome kholo aur youtube pe gaana lagao").

Rather than duplicating every pattern in router.py three times, commands are
translated into canonical English *first*, and the router then matches one set
of patterns. Adding a feature therefore means writing one English pattern, not
three, and the vocabulary lives in one readable table.

The one genuinely hard part is word order. Urdu and Hindi are subject-object-
verb, so "chrome kholo" puts the object before the verb, while the English
patterns expect "open chrome". Those cases are handled by the reordering rules
at the end, which capture the object and move it after the translated verb.

Only recognised command vocabulary is rewritten. A sentence that is ordinary
conversation passes through untouched and reaches the LLM in the user's own
words, which is what keeps code-switched chat working.
"""

import re
from typing import List, Tuple

# ============================================================================
# PHRASE TRANSLATION
#
# Applied in order, so longer and more specific phrases must come first —
# "awaz band karo" (mute) has to win before "band karo" (close) sees it.
# Patterns are matched case-insensitively against the lowercased utterance.
# ============================================================================
_PHRASE_RULES: List[Tuple[str, str]] = [
    # ------------------------------------------------- volume/brightness levels
    # These run before the plain up/down rules below so a number survives:
    # "awaz 50 pe set karo" has to reach the router as "set volume to 50",
    # not be flattened into a bare "volume up".
    (r"\b(?:awaa?z|volume|sound)\s+(\d{1,3})\s*(?:%|percent|fisad)?\s*(?:pe|par|pr|tak)\s*(?:set\s*)?(?:kar\s*do|karo|kardo)\b", r"set volume to \1"),
    (r"\b(?:awaa?z|volume|sound)\s+(\d{1,3})\s*(?:%|percent|fisad)\s*(?:se\s+)?(?:tez|zyada|barha|badha)\w*\s*(?:karo|kar\s*do|kardo)?\b", r"increase volume by \1 percent"),
    (r"\b(?:awaa?z|volume|sound)\s+(\d{1,3})\s*(?:%|percent|fisad)\s*(?:se\s+)?(?:kam|ghata)\w*\s*(?:karo|kar\s*do|kardo)?\b", r"decrease volume by \1 percent"),
    (r"\b(?:roshni|brightness|chamak)\s+(\d{1,3})\s*(?:%|percent|fisad)?\s*(?:pe|par|pr|tak)\s*(?:set\s*)?(?:kar\s*do|karo|kardo)\b", r"set brightness to \1"),
    (r"\b(?:roshni|brightness|chamak)\s+(\d{1,3})\s*(?:%|percent|fisad)\s*(?:se\s+)?(?:tez|zyada|barha|badha)\w*\s*(?:karo|kar\s*do|kardo)?\b", r"increase brightness by \1 percent"),
    (r"\b(?:roshni|brightness|chamak)\s+(\d{1,3})\s*(?:%|percent|fisad)\s*(?:se\s+)?(?:kam|ghata)\w*\s*(?:karo|kar\s*do|kardo)?\b", r"decrease brightness by \1 percent"),

    # ---------------------------------------------------------------- volume
    (r"\b(?:awaa?z|volume|sound)\s+(?:ko\s+)?(?:bilkul\s+)?(?:band|khamosh|mute)\s*(?:karo|kar\s*do|kardo)?\b", "mute"),
    (r"\b(?:awaa?z|volume|sound)\s+(?:ko\s+)?(?:thora|thoda|zara)?\s*(?:tez|zyada|barha|badha)\w*\s*(?:karo|kar\s*do|kardo|do)?\b", "volume up"),
    (r"\b(?:awaa?z|volume|sound)\s+(?:ko\s+)?(?:thora|thoda|zara)?\s*(?:kam|dheemi|dhimi|halka|neeche|ghata)\w*\s*(?:karo|kar\s*do|kardo|do)?\b", "volume down"),
    (r"\bkhamosh\s*(?:karo|kar\s*do|kardo)?\b", "mute"),

    # ------------------------------------------------------------ brightness
    (r"\b(?:screen\s+ki\s+)?(?:roshni|brightness|chamak)\s+(?:ko\s+)?(?:thora|thoda|zara)?\s*(?:tez|zyada|barha|badha)\w*\s*(?:karo|kar\s*do|kardo|do)?\b", "brightness up"),
    (r"\b(?:screen\s+ki\s+)?(?:roshni|brightness|chamak)\s+(?:ko\s+)?(?:thora|thoda|zara)?\s*(?:kam|dheemi|dhimi|halka|ghata)\w*\s*(?:karo|kar\s*do|kardo|do)?\b", "brightness down"),

    # ----------------------------------------------------------------- power
    # The trailing verb (karo / kar do) is REQUIRED on these, not optional.
    # Without it, an English question like "is the computer off?" would match
    # the bare "computer off" and be rewritten into a shutdown command.
    (r"\b(?:computer|laptop|pc|system)\s+(?:ko\s+)?(?:dobara|dubara)\s+(?:chalu|start)\s*(?:karo|kar\s*do|kardo)\b", "restart the computer"),
    (r"\b(?:computer|laptop|pc|system)\s+(?:ko\s+)?restart\s*(?:karo|kar\s*do|kardo)\b", "restart the computer"),
    (r"\b(?:computer|laptop|pc|system)\s+(?:ko\s+)?(?:band|bandh)\s*(?:karo|kar\s*do|kardo)\b", "shut down the computer"),

    # --------------------------------------------------------------- battery
    (r"\bbattery\s+(?:kitni|kitna|kya)\s*(?:hai|h)?\b", "battery status"),
    (r"\bcharging\s+(?:hai|h)\s*(?:kya)?\b", "battery status"),

    # ------------------------------------------------------------ wifi/bt/net
    # Verb required here too. "is wifi on?" is a status question, and without
    # the verb it would be rewritten into "turn on wifi" and switch the radio.
    (r"\b(?:wifi|wi-fi|internet)\s+(?:ko\s+)?(?:band|bandh|off)\s*(?:karo|kar\s*do|kardo)\b", "turn off wifi"),
    (r"\b(?:wifi|wi-fi|internet)\s+(?:ko\s+)?(?:chalu|on|start)\s*(?:karo|kar\s*do|kardo)\b", "turn on wifi"),
    (r"\bbluetooth\s+(?:ko\s+)?(?:band|bandh|off)\s*(?:karo|kar\s*do|kardo)\b", "turn off bluetooth"),
    (r"\bbluetooth\s+(?:ko\s+)?(?:chalu|on|start)\s*(?:karo|kar\s*do|kardo)\b", "turn on bluetooth"),

    # --------------------------------------------------------------- weather
    (r"\b(?:mausam|mosam|weather)\s+(?:kaisa|kaisi|kya)\s*(?:hai|h)?\b", "weather"),
    (r"\bbahar\s+(?:mausam|mosam)\s*(?:kaisa|kya)?\s*(?:hai|h)?\b", "weather"),
    (r"\b(?:aaj|abhi)\s+(?:ka\s+)?(?:mausam|mosam)\b", "weather"),

    # ----------------------------------------------------------------- media
    (r"\b(?:agla|next)\s+(?:gaana|gana|song|track)\s*(?:chalao|lagao|bajao)?\b", "next track"),
    (r"\b(?:pichla|pichhla|previous)\s+(?:gaana|gana|song|track)\s*(?:chalao|lagao|bajao)?\b", "previous track"),
    (r"\b(?:gaana|gana|music|song|gaane)\s+(?:ko\s+)?(?:band|rok|roko|pause|bandh)\w*\s*(?:karo|kar\s*do|kardo|do)?\b", "pause music"),
    (r"\b(?:gaana|gana|music|song|gaane)\s+(?:ko\s+)?(?:chalao|lagao|bajao|chala\s*do|play\s*karo)\b", "play music"),
    (r"\bkya\s+(?:baj|chal)\s*raha\s*(?:hai|h)\b", "what is playing"),

    # ------------------------------------------------------------- clipboard
    (r"\b(?:ye|yeh|is\s*ko|isko)\s+copy\s*(?:karo|kar\s*do|kardo)\b", "copy that"),
    (r"\bcopy\s*(?:karo|kar\s*do|kardo)\b", "copy that"),
    (r"\b(?:pichli|pichhli|last|akhri)\s+(?:cheez|chiz|wali)\s+paste\s*(?:karo|kar\s*do|kardo)?\b", "paste last thing"),
    (r"\bpaste\s*(?:karo|kar\s*do|kardo)\b", "paste"),

    # ---------------------------------------------------------------- screen
    (r"\b(?:meri|meri\s+)?screen\s+(?:pe|par|pr)\s+kya\s*(?:hai|h|dikh\s*raha\s*hai)?\b", "what is on my screen"),
    (r"\b(?:ye|yeh)\s+kya\s+(?:dikh\s*raha|likha)\s*(?:hai|h)\b", "what is on my screen"),

    # ------------------------------------------------------------------- dnd
    (r"\b(?:mujhe\s+)?(?:mat|na)\s+(?:jagana|jagao|uthana|bulana)\b", "do not disturb"),
    (r"\b(?:so\s*jao|soja|khamosh\s+raho|chup\s+raho|abhi\s+mat\s+bolna)\b", "do not disturb"),
    (r"\b(?:ab|dobara|wapis)\s+(?:sun|suno|jag)\w*\s*(?:sakte\s*ho)?\b", "stop do not disturb"),

    # ---------------------------------------------------------------- search
    (r"\bgoogle\s+(?:pe|par|pr)\s+(.+?)\s+(?:search|dhundo|dhoondo|talash)\s*(?:karo|kar\s*do|kardo)?\b", r"google \1"),
    (r"\byoutube\s+(?:pe|par|pr)\s+(.+?)\s+(?:chalao|lagao|search|dhundo|bajao)\s*(?:karo|kar\s*do|kardo)?\b", r"youtube \1"),
    (r"\b(.+?)\s+(?:google\s+(?:pe|par)\s+)?(?:search|dhundo|dhoondo)\s*(?:karo|kar\s*do|kardo)\b", r"google \1"),

    # ------------------------------------------------------------------ news
    (r"\b(?:khabrein|khabren|khabar|news)\s+(?:suna|sunao|batao|dikhao)\w*\b", "news"),
    (r"\b(?:aaj\s+ki\s+)?(?:khabrein|khabren|khabar)\b", "news"),

    # ------------------------------------------------------------- reminders
    (r"\bmujhe\s+(.+?)\s+(?:ka|ki)\s+yaad\s+dila\w*\b", r"remind me to \1"),
    (r"\byaad\s+dila\w*\b", "remind me"),

    # -------------------------------------------------------------- whatsapp
    (r"\bwhatsapp\s+(?:pe|par|pr)\s+(?:video\s+)?call\s*(?:karo|kar\s*do|kardo)?\b", "whatsapp call"),
    (r"\bwhatsapp\s+(?:pe|par|pr)\s+message\s*(?:karo|bhejo|bhej\s*do)\b", "whatsapp message"),
]

# ============================================================================
# WORD-ORDER REORDERING
#
# Urdu and Hindi put the verb last. These rules pull the object back in front
# of a translated English verb. They run after phrase translation and are
# deliberately conservative: the object is capped in length so a whole spoken
# sentence cannot be swallowed as an application name.
# ============================================================================
_REORDER_RULES: List[Tuple[str, str]] = [
    # "chrome kholo" -> "open chrome"     |  "folder banao" -> "create folder"
    (r"^(.{1,40}?)\s+(?:ko\s+)?(?:kholo|khol\s*do|kholdo|chalu\s*karo|chala\s*do|start\s*karo|open\s*karo)$", r"open \1"),
    (r"^(.{1,40}?)\s+(?:ko\s+)?(?:band\s*karo|bandh\s*karo|band\s*kar\s*do|close\s*karo|bandkaro)$", r"close \1"),
    (r"^(.{1,40}?)\s+(?:naam\s+ka\s+)?folder\s+(?:banao|bana\s*do|banado)$", r"create folder \1"),
    # Deleting a folder must produce "delete folder <name>", not "delete
    # <name> folder" — the router keys off the noun coming straight after the
    # verb, and getting this wrong would silently drop a destructive command.
    (
        r"^(.{1,40}?)\s+(?:naam\s+ka\s+)?(?:folder|directory)\s+"
        r"(?:delete|hatao|mitao|remove)\s*(?:karo|kar\s*do|kardo)?$",
        r"delete folder \1",
    ),
    (r"^(.{1,40}?)\s+(?:naam\s+ki\s+)?file\s+(?:dhundo|dhoondo|talash\s*karo)$", r"find file \1"),
    (r"^(.{1,40}?)\s+(?:ko\s+)?delete\s*(?:karo|kar\s*do|kardo)$", r"delete \1"),
]

# Filler words that add nothing to a command but break patterns when left in.
_FILLERS = [
    r"\bzara\b", r"\bthora\b", r"\bthoda\b", r"\bplease\b", r"\bpls\b",
    r"\bkindly\b", r"\bek\s+kaam\s+karo\b", r"\byaar\b", r"\bbhai\b",
]


def _apply(rules: List[Tuple[str, str]], text: str) -> str:
    for pattern, replacement in rules:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


def normalize(text: str) -> str:
    """
    Translate a mixed-language command into canonical English.

    Returns the text unchanged when nothing matched, so ordinary conversation
    reaches the language model in the user's own words.
    """
    if not text or not text.strip():
        return text

    working = text.strip()

    # Strip fillers first — "awaz zara kam karo" must reduce to a phrase the
    # volume rule recognises.
    for filler in _FILLERS:
        working = re.sub(filler, " ", working, flags=re.IGNORECASE)
    working = re.sub(r"\s+", " ", working).strip()

    working = _apply(_PHRASE_RULES, working)
    working = _apply(_REORDER_RULES, working)

    return re.sub(r"\s+", " ", working).strip() or text


# Script ranges for Urdu (Arabic block) and Hindi (Devanagari). Used to tell
# the frontend which language to speak a reply in.
_ARABIC = re.compile(r"[؀-ۿݐ-ݿ]")
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")

# Roman-script markers. Deliberately words that are common in Urdu/Hindi and
# rare in English, so an English sentence is not misread as code-switched.
_ROMAN_MARKERS = re.compile(
    r"\b(?:kya|hai|hain|karo|kar|karna|nahi|nahin|mujhe|mera|meri|aap|tum|"
    r"kaise|kaisa|kitna|kitni|acha|theek|abhi|kal|aaj|yaar|bhai|chalao|"
    r"kholo|band|dikhao|batao|suno|dena|dedo|gaana|mausam|khabrein|yaad)\b",
    re.IGNORECASE,
)


def detect_language(text: str) -> str:
    """
    Best guess at the language of an utterance: 'ur', 'hi', 'roman', or 'en'.

    'roman' means Urdu/Hindi written in Latin letters, which is the common
    case in speech recognition and needs an English-script voice to read back.
    """
    if not text:
        return "en"

    if _ARABIC.search(text):
        return "ur"
    if _DEVANAGARI.search(text):
        return "hi"
    if _ROMAN_MARKERS.search(text):
        return "roman"
    return "en"
