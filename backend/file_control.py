"""
JARVIS FILE & FOLDER CONTROL.

Every path a voice command produces is resolved to its canonical form and
checked against an allowlist of roots (your home directory, plus /tmp) before
anything touches the filesystem. A path that escapes those roots — via `..`, a
symlink, or an absolute path elsewhere — is refused, not clamped.

Deletion is additionally gated behind an explicit confirm flag.
"""

import os
import fnmatch
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional

HOME = Path.home().resolve()
ALLOWED_ROOTS: List[Path] = [HOME, Path("/tmp").resolve()]

# Refuse to delete these outright, even though they live inside an allowed root.
PROTECTED = {
    HOME,
    HOME / "Desktop",
    HOME / "Documents",
    HOME / "Downloads",
    HOME / "Pictures",
    HOME / "Music",
    HOME / "Videos",
    HOME / ".config",
    HOME / ".local",
    HOME / ".ssh",
    Path("/tmp").resolve(),
}


class PathNotAllowed(Exception):
    pass


def _resolve_in_sandbox(raw: str) -> Path:
    """Resolve a user-supplied path and verify it stays inside an allowed root."""
    if not raw or not raw.strip():
        raise PathNotAllowed("No path was given.")

    text = raw.strip().strip("'\"")
    text = os.path.expandvars(os.path.expanduser(text))

    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = HOME / candidate

    # strict=False so we can resolve paths that do not exist yet (mkdir targets).
    resolved = candidate.resolve(strict=False)

    for root in ALLOWED_ROOTS:
        if resolved == root or root in resolved.parents:
            return resolved

    raise PathNotAllowed(
        f"'{raw}' is outside your home directory. I only work inside {HOME} and /tmp."
    )


def _display(path: Path) -> str:
    if path == HOME:
        return "your home folder"
    try:
        return "~/" + str(path.relative_to(HOME))
    except ValueError:
        return str(path)


# ============================================================================
# FOLDERS
# ============================================================================
def create_folder(path: str) -> Dict[str, Any]:
    try:
        target = _resolve_in_sandbox(path)
    except PathNotAllowed as e:
        return {"status": "error", "message": str(e)}

    if target.exists():
        return {
            "status": "exists",
            "path": str(target),
            "message": f"{_display(target)} already exists.",
        }

    try:
        target.mkdir(parents=True, exist_ok=True)
        return {
            "status": "success",
            "path": str(target),
            "message": f"Created folder {_display(target)}.",
        }
    except Exception as e:
        return {"status": "error", "message": f"Could not create that folder: {e}"}


def delete_folder(path: str, confirm: bool = False) -> Dict[str, Any]:
    try:
        target = _resolve_in_sandbox(path)
    except PathNotAllowed as e:
        return {"status": "error", "message": str(e)}

    if target in PROTECTED:
        return {
            "status": "error",
            "message": f"{_display(target)} is a protected directory. I will not delete it.",
        }

    if not target.exists():
        return {"status": "error", "message": f"{_display(target)} does not exist."}

    if not target.is_dir():
        return {"status": "error", "message": f"{_display(target)} is a file, not a folder."}

    if not confirm:
        item_count = sum(1 for _ in target.rglob("*"))
        return {
            "status": "confirmation_required",
            "confirm_needed": True,
            "path": str(target),
            "item_count": item_count,
            "message": (
                f"Delete {_display(target)} and everything inside it "
                f"({item_count} item{'s' if item_count != 1 else ''})? This cannot be undone."
            ),
        }

    try:
        shutil.rmtree(target)
        return {
            "status": "success",
            "path": str(target),
            "message": f"Deleted {_display(target)}.",
        }
    except Exception as e:
        return {"status": "error", "message": f"Could not delete that folder: {e}"}


# ============================================================================
# FILES
# ============================================================================
def find_files(name: str, root: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
    query = (name or "").strip().strip("'\"")
    if not query:
        return {"status": "error", "message": "Tell me which file name to look for."}

    try:
        search_root = _resolve_in_sandbox(root) if root else HOME
    except PathNotAllowed as e:
        return {"status": "error", "message": str(e)}

    pattern = query if any(c in query for c in "*?") else f"*{query}*"
    matches: List[Dict[str, Any]] = []
    needle = pattern.lower()

    try:
        for entry in search_root.rglob("*"):
            # Skip dotfile trees and virtualenvs — they bury real results.
            if any(part.startswith(".") for part in entry.parts[len(search_root.parts):]):
                continue
            if not entry.is_file():
                continue
            if not fnmatch.fnmatch(entry.name.lower(), needle):
                continue

            matches.append(
                {
                    "name": entry.name,
                    "path": str(entry),
                    "display": _display(entry),
                    "size_kb": round(entry.stat().st_size / 1024, 1),
                }
            )
            if len(matches) >= limit:
                break
    except Exception as e:
        return {"status": "error", "message": f"Search failed: {e}"}

    return {
        "status": "success",
        "query": query,
        "count": len(matches),
        "matches": matches,
        "message": (
            f"Found {len(matches)} file(s) matching '{query}'."
            if matches
            else f"I found no files matching '{query}' under {_display(search_root)}."
        ),
    }


def open_file(path: str) -> Dict[str, Any]:
    try:
        target = _resolve_in_sandbox(path)
    except PathNotAllowed as e:
        return {"status": "error", "message": str(e)}

    if not target.exists():
        return {"status": "error", "message": f"{_display(target)} does not exist."}

    if not shutil.which("xdg-open"):
        return {"status": "error", "message": "xdg-open is not available on this system."}

    try:
        subprocess.Popen(
            ["xdg-open", str(target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {
            "status": "success",
            "path": str(target),
            "message": f"Opening {_display(target)}.",
        }
    except Exception as e:
        return {"status": "error", "message": f"Could not open that file: {e}"}


def format_find_results(result: Dict[str, Any]) -> str:
    if result.get("status") != "success":
        return result.get("message", "The search failed.")

    matches = result.get("matches", [])
    if not matches:
        return result.get("message", "No matches found.")

    lines = [result["message"]]
    for i, m in enumerate(matches, 1):
        lines.append(f"{i}. {m['display']} ({m['size_kb']} KB)")
    return "\n".join(lines)


# ============================================================================
# OPENING FOLDERS BY NAME
#
# "Open Downloads" should work without a path. Three passes, cheapest first:
# a known XDG folder, a direct child of home, then a search of the home tree.
# The search is last because it is the slow one and the first two answer the
# overwhelming majority of requests.
# ============================================================================

# Spoken names for the standard folders, including the ones people say rather
# than the ones the filesystem uses ("my downloads", "pics").
COMMON_FOLDERS: Dict[str, str] = {
    "home": "",
    "downloads": "Downloads",
    "download": "Downloads",
    "documents": "Documents",
    "document": "Documents",
    "docs": "Documents",
    "desktop": "Desktop",
    "pictures": "Pictures",
    "pics": "Pictures",
    "photos": "Pictures",
    "images": "Pictures",
    "music": "Music",
    "songs": "Music",
    "videos": "Videos",
    "movies": "Videos",
    "public": "Public",
    "templates": "Templates",
    "projects": "Projects",
    "trash": ".local/share/Trash/files",
}

# Directories that bury real results and are never what "open X" means.
_SKIP_DIRS = {
    "node_modules", "venv", ".venv", "__pycache__", ".git", ".cache",
    "site-packages", ".local", ".config", "dist", "build", ".npm",
}


def _open_path(target: Path) -> Dict[str, Any]:
    """Hand a path to the system file manager."""
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", str(target)])
            return {"status": "success"}

        opener = shutil.which("xdg-open") or shutil.which("gio")
        if not opener:
            return {"status": "error", "message": "No file manager opener is available."}

        argv = [opener, str(target)] if opener.endswith("xdg-open") else [opener, "open", str(target)]
        subprocess.Popen(
            argv,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"status": "success"}
    except Exception as e:
        return {"status": "error", "message": f"Could not open that folder: {e}"}


def find_folders(name: str, limit: int = 8) -> List[Path]:
    """
    Search the home directory for folders matching a spoken name.

    Exact name matches are ranked above partial ones, and shallower paths
    above deeper ones — "Projects" directly in home should beat a nested
    "old/backup/Projects".
    """
    needle = (name or "").strip().lower()
    if not needle:
        return []

    exact: List[Path] = []
    partial: List[Path] = []

    for root, dirs, _ in os.walk(HOME):
        # Prune in place so os.walk does not descend into them at all.
        dirs[:] = [
            d for d in dirs
            if d not in _SKIP_DIRS and not (d.startswith(".") and d.lower() != needle)
        ]

        for directory in dirs:
            lowered = directory.lower()
            if lowered == needle:
                exact.append(Path(root) / directory)
            elif needle in lowered:
                partial.append(Path(root) / directory)

        if len(exact) >= limit:
            break

    depth = lambda p: len(p.parts)
    exact.sort(key=depth)
    partial.sort(key=depth)
    return (exact + partial)[:limit]


def open_folder(name: str) -> Dict[str, Any]:
    """
    Open a folder by spoken name.

    Falls back to searching the home directory, and when several folders match
    it opens the best one but names the alternatives rather than silently
    picking for you.
    """
    raw = (name or "").strip().strip("'\"")
    if not raw:
        return {"status": "error", "message": "Tell me which folder to open."}

    # Strip the filler people put around folder names.
    cleaned = re.sub(
        r"^(?:my|the|a)\s+|\s+(?:folder|directory|dir)$", "", raw, flags=re.IGNORECASE
    ).strip()
    cleaned = cleaned or raw

    # 1. A known standard folder.
    key = cleaned.lower()
    if key in COMMON_FOLDERS:
        target = HOME / COMMON_FOLDERS[key] if COMMON_FOLDERS[key] else HOME
        if target.is_dir():
            opened = _open_path(target)
            if opened.get("status") != "success":
                return opened
            return {
                "status": "success",
                "path": str(target),
                "message": f"Opening {_display(target)}.",
            }

    # 2. An explicit or home-relative path that already exists.
    try:
        direct = _resolve_in_sandbox(cleaned)
        if direct.is_dir():
            opened = _open_path(direct)
            if opened.get("status") != "success":
                return opened
            return {
                "status": "success",
                "path": str(direct),
                "message": f"Opening {_display(direct)}.",
            }
    except PathNotAllowed:
        pass  # not a path — fall through to the search

    # 3. Search the home tree.
    matches = find_folders(cleaned)
    if not matches:
        return {
            "status": "not_found",
            "message": f"I could not find a folder called '{cleaned}' in your home directory.",
        }

    best = matches[0]
    opened = _open_path(best)
    if opened.get("status") != "success":
        return opened

    message = f"Opening {_display(best)}."
    if len(matches) > 1:
        others = ", ".join(_display(p) for p in matches[1:4])
        message += f" I also found {others}."

    return {
        "status": "success",
        "path": str(best),
        "matches": [str(p) for p in matches],
        "message": message,
    }
