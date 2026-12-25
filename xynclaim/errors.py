"""Reasons a run or a slot ends early."""
from __future__ import annotations


class RunStopped(Exception):
    pass


class FocusLost(Exception):
    """Roblox stopped being the foreground window mid-run. Every click and key
    this tool sends goes to whatever is focused, so the run has to stop rather
    than type into whatever stole focus."""


class JoinCodeRejected(RuntimeError):
    """DBOG kept the private-network panel open after a join request."""


class SlotUnavailable(RuntimeError):
    """A selected slot is outside the user's configured slot count."""


class SlotHeld(RuntimeError):
    """A slot was intentionally left unclaimed by its slot rule."""

    def __init__(self, message: str, day: int | None = None) -> None:
        super().__init__(message)
        self.day = day


class UnsafeGameState(RuntimeError):
    """The current screen wasn't a recognized safe source or destination."""
