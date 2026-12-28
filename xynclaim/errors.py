"""Reasons a run or a slot ends early."""
from __future__ import annotations


class RunStopped(Exception):
    pass


class FocusLost(Exception):
    """Roblox stopped being the foreground window mid-run. Every click and key
    this tool sends goes to whatever is focused, so the run has to stop rather
    than type into whatever stole focus."""


class RobloxClosed(RuntimeError):
    """Roblox itself is gone: closed, or it crashed."""


class RobloxBox(RuntimeError):
    """Roblox shows a box of its own over the game, so there's no game to look at. See roblox_box.py."""

    def __init__(self, message: str, code: int | None = None, can_reconnect: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.can_reconnect = can_reconnect


class ResetPassed(Exception):
    """The daily reset came while the run was paused. The slots that were left have missed their day."""


class LookAgain(Exception):
    """Another window came to the front, so what the run was about to press may not be there any
    more. Raised right before the press. The click or key that was being sent catches it and
    reports that it did nothing."""


class PointerMoved(LookAgain):
    """The cursor wasn't on the button any more right before the press."""


class ScreenChanged(LookAgain):
    """The game doesn't show what a click was meant for any more."""


class PressNotSent(RuntimeError):
    """Windows didn't take the mouse button part of a click, so nothing was pressed."""


class JoinCodeRejected(RuntimeError):
    """DBOG kept the private-network panel open after a join request."""


class TookTooLong(RuntimeError):
    """A slot used up all its time, however often parts of it were tried again."""


class SlotUnavailable(RuntimeError):
    """A selected slot is outside the user's configured slot count."""


class SlotHeld(RuntimeError):
    """A slot was intentionally left unclaimed by its slot rule."""

    def __init__(self, message: str, day: int | None = None) -> None:
        super().__init__(message)
        self.day = day


class ClaimRefused(RuntimeError):
    """DBOG kept answering a claim with "Try Again"."""

    def __init__(self, message: str, day: int) -> None:
        super().__init__(message)
        self.day = day


class UnsafeGameState(RuntimeError):
    """The current screen wasn't a recognized safe source or destination."""
