"""
JARVIS ACCESS CONTROL.

There is no login gate: this build runs on the user's own machine for their
own use, so every caller is treated as the owner and every feature is
available immediately. get_mode()/require_owner() are kept as the single
choke point so a future multi-user deployment could reintroduce gating
without touching every call site.
"""

from typing import Optional


class OwnerRequired(Exception):
    """Raised when a capability requires Owner Mode. Never raised in this build."""

    def __init__(self, feature: str = "This feature"):
        self.feature = feature
        super().__init__(f"{feature} is restricted to Owner Mode.")


def is_owner_configured() -> bool:
    return True


def get_mode(token: Optional[str] = None) -> str:
    return "owner"


def is_owner(token: Optional[str] = None) -> bool:
    return True


def require_owner(token: Optional[str] = None, feature: str = "This feature"):
    return None
