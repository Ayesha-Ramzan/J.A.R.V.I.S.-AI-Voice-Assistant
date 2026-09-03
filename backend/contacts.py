import json
import os
import re
import difflib
from typing import Any, Dict, List, Optional

# ============================================================================
# CONTACT BOOK — spoken names resolved to phone numbers
#
# WhatsApp publishes no contacts API, so the book is a local JSON file the
# assistant learns from. "Call Saima" matches a contact saved as "Saima Sis"
# through fuzzy matching, and once a contact is known it never needs to be
# spelled out again.
# ============================================================================

_STORE_PATH = os.path.join(os.path.dirname(__file__), "contacts.json")

# Below this similarity a spoken name is considered "no match" rather than a
# guess — a wrong number dialled confidently is far worse than one follow-up
# question.
MATCH_THRESHOLD = 0.45


def _load() -> Dict[str, str]:
    try:
        with open(_STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save(book: Dict[str, str]) -> None:
    with open(_STORE_PATH, "w", encoding="utf-8") as f:
        json.dump(book, f, ensure_ascii=False, indent=2)


def _norm(name: str) -> str:
    """Lowercase, collapse spaces, drop punctuation — comparison form."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (name or "").lower())).strip()


def save_contact(name: str, phone_number: str) -> Dict[str, Any]:
    """Add or update a contact. Numbers are stored as digits."""
    clean_name = (name or "").strip()
    digits = re.sub(r"\D", "", phone_number or "")
    if not clean_name or not digits:
        return {"status": "error", "message": "I need both a name and a number."}

    book = _load()
    existing = _exact_lookup(book, clean_name)
    book[clean_name] = digits
    _save(book)

    if existing and existing != digits:
        return {
            "status": "success",
            "updated": True,
            "name": clean_name,
            "number": digits,
            "message": f"Updated {clean_name}'s number to {digits}.",
        }
    return {
        "status": "success",
        "name": clean_name,
        "number": digits,
        "message": f"Saved {clean_name} at {digits}.",
    }


def _exact_lookup(book: Dict[str, str], name: str) -> Optional[str]:
    target = _norm(name)
    for stored, number in book.items():
        if _norm(stored) == target:
            return number
    return None


def find_contact(spoken_name: str) -> Dict[str, Any]:
    """
    Fuzzy-match a spoken name against the contact book.

    Matching cascade, loosest first so a nickname still finds the full name:
      1. exact (normalized) match
      2. whole-token containment either way — "saima" finds "saima sis"
      3. best difflib ratio at or above MATCH_THRESHOLD
    """
    spoken = _norm(spoken_name)
    if not spoken:
        return {"status": "not_found", "message": "Whose number do I look up?"}

    book = _load()
    if not book:
        return {
            "status": "empty",
            "message": (
                "I do not have any contacts saved yet. Tell me the number, for example: "
                "\"save contact Saima 92 300 1234567\" — and I will remember it."
            ),
        }

    # 1 — exact
    for stored, number in book.items():
        if _norm(stored) == spoken:
            return {"status": "found", "name": stored, "number": number, "exact": True}

    spoken_tokens = set(spoken.split())
    # 2 — token containment ("saima" ⊂ "saima sis"). Prefer the shortest
    # stored name so "saima" picks "saima sis" over "saima sister in law".
    containment = []
    for stored, number in book.items():
        stored_norm = _norm(stored)
        stored_tokens = set(stored_norm.split())
        if spoken_tokens and spoken_tokens <= stored_tokens:
            containment.append((len(stored_norm), stored, number))
        elif spoken_tokens and stored_tokens <= spoken_tokens:
            containment.append((len(spoken), stored, number))
    if containment:
        containment.sort()
        _, name, number = containment[0]
        return {"status": "found", "name": name, "number": number, "match": "partial"}

    # 3 — fuzzy ratio
    best_name, best_number, best_ratio = None, None, 0.0
    for stored, number in book.items():
        ratio = difflib.SequenceMatcher(None, spoken, _norm(stored)).ratio()
        if ratio > best_ratio:
            best_name, best_number, best_ratio = stored, number, ratio
    if best_name and best_ratio >= MATCH_THRESHOLD:
        return {
            "status": "found", "name": best_name, "number": best_number,
            "match": "fuzzy", "confidence": round(best_ratio, 2),
        }

    return {
        "status": "not_found",
        "message": (
            f"I do not have anyone called '{spoken_name}' saved. Tell me their number — "
            f"\"save contact {spoken_name} followed by the number\" — and I will remember them."
        ),
    }


def list_contacts() -> Dict[str, Any]:
    book = _load()
    return {"status": "success", "contacts": book, "count": len(book)}


def delete_contact(name: str) -> Dict[str, Any]:
    book = _load()
    target = _norm(name)
    for stored in list(book):
        if _norm(stored) == target:
            del book[stored]
            _save(book)
            return {"status": "success", "message": f"Removed {stored} from my contacts."}
    return {"status": "not_found", "message": f"I do not have '{name}' saved."}


def split_name_and_message(rest: str):
    """
    Split "saima sis hi how are you" into the contact and the message.

    The name and the message run together in bare commands like
    "text saima sis hi" — where one name ends and the text begins is only
    knowable from the contact book. The LONGEST known-contact prefix wins,
    so "saima sis" beats "saima" and "hi how are you" is left as the text.

    Returns (name, message) or None when the book is empty or nothing
    matches — the caller then falls back to a positional guess.
    """
    book = _load()
    if not book:
        return None

    words = (rest or "").split()
    for count in range(min(len(words), 5), 0, -1):
        prefix = " ".join(words[:count])
        pn = _norm(prefix)
        pn_tokens = set(pn.split())
        for stored in book:
            sn = _norm(stored)
            # Exact, or the spoken prefix is a proper subset of the stored
            # name's words ("saima" ⊂ "saima sis"). Superset is deliberately
            # NOT a match: "saima sis i am coming" must not swallow the
            # message as part of the name.
            if pn == sn or (pn_tokens and pn_tokens < set(sn.split())):
                return prefix, " ".join(words[count:]).strip()
    return None