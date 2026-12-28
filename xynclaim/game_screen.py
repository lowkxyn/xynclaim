"""Look at the game, click it, and wait for a screen to appear or go."""
from __future__ import annotations

import ctypes
import re
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

import cv2
import numpy as np

from xynclaim import paths, reports, roblox_window, server_access
from xynclaim.errors import (
    FocusLost, LookAgain, PointerMoved, RobloxClosed, RunStopped, ScreenChanged, TookTooLong, UnsafeGameState,
)
from xynclaim.reports import MAX_DIAGNOSTICS
from xynclaim.roblox_box import roblox_box
from xynclaim.roblox_window import ROBLOX_PROCESS

POLL_INTERVAL = 0.12
# How long a menu transition may show neither screen after a click landed.
TRANSITION_GRACE_SECONDS = 10.0
# How long a source screen may take to finish fading in before the first click.
SOURCE_SETTLE_SECONDS = 2.0
# Roblox ignores clicks for a moment after it comes to the front, and has to repaint.
FRONT_SETTLE_SECONDS = 0.4
# XynClaim's own window doesn't stop a run. The run waits, and goes back to Roblox by itself once
# nobody has touched the mouse or keyboard for this long.
IN_APP_SECONDS = 10.0
# The same after pressing PAUSE there: it only has to finish the slot, so it doesn't keep you waiting.
IN_APP_PAUSING_SECONDS = 1.5
# How long another window may be in front before the run stops. Nothing is sent meanwhile.
COVERED_SECONDS = 10.0  # how long a window may lie over a button before the run stops
# How long clicks may keep being left out, because the mouse is moved or the game shows something else.
NOT_CLICKED_SECONDS = 30.0
ANOTHER_MATTER_SECONDS = 12.0  # a click left out longer ago than this has nothing to do with this one
# How long one slot may take, with everything that's tried again. Usually it's less than one minute.
SLOT_SECONDS = 600.0
AWAY_SECONDS = {
    "another app": 1.5,  # a pop-up can come and go by itself
    "windows": 10.0,  # the taskbar, Alt+Tab and Start are on the way to somewhere
    "xynclaim": 10.0,  # only counts once the run is trying to go back
}


class GameScreen:
    """The eyes and hands of a run. Every other part builds on this one."""

    def clock(self) -> float:
        """Time that stands still while the run waits for you, so no time limit runs out then."""
        stopped_at = self._clock_stopped_at  # once: the app's window asks for the time from another thread
        return (time.monotonic() if stopped_at is None else stopped_at) - self._paused_seconds

    @contextmanager
    def clock_stopped(self) -> Iterator[None]:
        self._clock_stopped_at = time.monotonic()
        try:
            yield
        finally:
            self._paused_seconds += time.monotonic() - self._clock_stopped_at
            self._clock_stopped_at = None

    def log(self, message: str) -> None:
        try:
            self._log(server_access.redact_secret(message, self.server_code))
        except Exception as error:
            detail = server_access.redact_secret(
                f"Log output failed: {type(error).__name__}: {error}", self.server_code
            )
            if detail not in self.errors:
                self.errors.append(detail)

    def check_stopped(self) -> None:
        # Once the PC is being put back, STOP has nothing left to stop.
        if self.stop_event.is_set() and not self._tidying_up:
            raise RunStopped

    def check_slot_time(self) -> None:
        if self._slot_ends_at is not None and self.clock() >= self._slot_ends_at:
            raise TookTooLong(f"This slot took more than {SLOT_SECONDS / 60:.0f} minutes")

    def normal_input_guard(self) -> None:
        """Have Roblox in front, unless the run was stopped."""
        self.check_stopped()
        self.require_focus(cancel_check=self.check_stopped)
        self.check_stopped()

    def press_guard(self) -> None:
        """The last check before a button or key goes down. It never waits for Roblox or takes the
        focus back: by then the game may show something else, and Ctrl may be held down."""
        self.check_stopped()
        self.check_slot_time()
        if not self.roblox_in_front():
            raise LookAgain

    def click(
        self, x: int, y: int, look: Callable[[np.ndarray], bool],
        before_button_send: Callable[[], None] | None = None, on_roblox_box: bool = False,
    ) -> bool:
        """Click a point of the game, if look says the picture taken right before it still fits.

        False means it wasn't clicked: another window came to the front, the mouse was moved, or the game
        shows something else now. Take a new picture before trying again: that's where a run waits for Roblox.
        """

        def last_look() -> bool:
            screen = self.capture.grab()  # screenshot may wait for minutes
            return (roblox_box(screen) is not None) == on_roblox_box and look(screen)

        def click_guard() -> None:
            self.press_guard()
            self.check_clicks_get_through()
            target_process = roblox_window.process_name_at_screen_point(
                self.geometry.left + x,
                self.geometry.top + y,
            )
            if target_process.lower() != ROBLOX_PROCESS:
                self.wait_for_a_clear_spot(target_process)

        try:
            click_guard()
            self.input.click(x, y, click_guard, last_look, before_button_send)
        except (PointerMoved, ScreenChanged) as reason:
            self.click_left_out(mouse_moved=isinstance(reason, PointerMoved))
            return False
        except LookAgain:
            return False
        self._covered_since = self._not_clicked_since = None
        return True

    def showing(self, *names: str) -> Callable[[np.ndarray], bool]:
        """A look for a click that belongs to one of these screens."""
        return lambda screen: self.shows(screen, *names)

    def wait_for_a_clear_spot(self, program: str) -> None:
        """Something lies over the button. A notification goes away by itself, so look again for a while."""
        if self._covered_since is None:
            self._covered_since = self.clock()
        if self.clock() - self._covered_since < COVERED_SECONDS:
            time.sleep(0.25)
            raise LookAgain
        self._covered_since = None
        if program.lower() == "msedgewebview2.exe":  # Roblox shows its web pages in one of these
            raise FocusLost("Roblox is showing a sign-in or web page over the game. Finish that and run again")
        raise FocusLost(f"{program or 'Another window'} is over a button in Roblox. Move or close it and run again")

    def click_left_out(self, mouse_moved: bool) -> None:
        self.check_clicks_get_through()
        now = self.clock()
        if self._not_clicked_since is None:
            self._not_clicked_since = now
            self._mouse_was_moved = False
        if mouse_moved and not self._mouse_was_moved:
            self.log("The mouse was moved, so nothing was clicked. Leave it alone for a moment")
            self._mouse_was_moved = True
        self._last_left_out = now
        time.sleep(0.25 if mouse_moved else POLL_INTERVAL)

    def check_clicks_get_through(self) -> None:
        if self._not_clicked_since is None:
            return
        now = self.clock()
        if now - self._last_left_out > ANOTHER_MATTER_SECONDS:
            self._not_clicked_since = None
        elif now - self._not_clicked_since >= NOT_CLICKED_SECONDS:
            raise self.no_click_got_through()

    def no_click_got_through(self) -> Exception:
        self._not_clicked_since = None
        if self._mouse_was_moved:
            return FocusLost("The mouse kept being moved, so nothing could be clicked. Leave it alone and run again")
        return UnsafeGameState("The game kept showing something else right before a click, so nothing was clicked")

    def point_at(self, x: int, y: int) -> bool:
        """Put the cursor somewhere in the game without clicking. False means it didn't, like click."""
        try:
            self.press_guard()
        except LookAgain:
            return False
        self.input.point_at(x, y)
        return True

    def tap(self, key: str, modifier: str | None = None, any_screen: bool = False) -> bool:
        """Press a key. False means it wasn't pressed, like click. A key that does the same on every
        screen (any_screen) needs no new picture, so that one waits for Roblox by itself."""
        guard = self.normal_input_guard if any_screen else self.press_guard
        try:
            guard()
            self.input.tap(key, guard, modifier)
        except LookAgain:
            return False
        return True

    def typing_guard(self, look: Callable[[np.ndarray], bool]) -> Callable[[], None]:
        """Keys go wherever the game is, so each one needs a picture of the text field, like a click."""
        def guard() -> None:
            self.press_guard()
            looked = time.monotonic()
            screen = self.capture.grab()
            if roblox_box(screen) is not None or not look(screen):
                raise ScreenChanged
            self.press_guard()
            self.input.check_picture_still_fits(looked)

        return guard

    def empty_field(self, look: Callable[[np.ndarray], bool]) -> bool:
        """Take everything out of the text field that was just clicked. False means it wasn't, like click."""
        try:
            self.input.empty_field(self.typing_guard(look))
        except LookAgain:
            return False
        return True

    def type_letter(self, letter: str, look: Callable[[np.ndarray], bool]) -> bool:
        """False means it wasn't typed, like click."""
        try:
            self.input.type_letter(letter, self.typing_guard(look))
        except LookAgain:
            return False
        return True

    def roblox_in_front(self) -> bool:
        return ctypes.windll.user32.GetForegroundWindow() == self.geometry.hwnd

    def require_focus(
        self, timeout: float = 3.0, cancel_check: Callable[[], None] | None = None
    ) -> None:
        """Have Roblox in front. A run waits for it, or stops; setting up and tidying up take it back."""
        if cancel_check is not None:
            cancel_check()
        if self.geometry is not None:
            if self.roblox_in_front():
                return
            if cancel_check is not None and self._focus_stop_armed:
                self.wait_for_roblox_in_front()
                return
            deadline = self.clock() + timeout
            while self.clock() < deadline:
                if cancel_check is not None:
                    cancel_check()
                if roblox_window.focus_roblox(self.geometry.hwnd):
                    time.sleep(FRONT_SETTLE_SECONDS)
                    if self.roblox_in_front():
                        return
                time.sleep(0.1)
        raise FocusLost(
            f"Roblox lost focus (foreground window: {roblox_window.foreground_process_name() or 'unknown'})"
        )

    def wait_for_roblox_in_front(self) -> None:
        """Another window is in front: send nothing until Roblox is back, or stop the run.

        Looking at XynClaim is fine, or its own buttons would stop the run. The limits for everything
        else are in AWAY_SECONDS.
        """
        with self.clock_stopped():
            in_front, since = "", time.monotonic()
            tried_at = float("-inf")
            try:
                while not self.roblox_in_front():
                    self.check_stopped()
                    self.check_roblox_is_open()
                    before, in_front = in_front, roblox_window.who_is_in_front()
                    self.in_the_app = in_front == "xynclaim"
                    if in_front != before:
                        since = time.monotonic()
                        if self.in_the_app:
                            self.log(
                                "Waiting while you're in XynClaim. The run carries on when you click Roblox, "
                                f"or {self.in_app_seconds():.0f} seconds after you stop using the mouse and keyboard"
                            )
                    # Getting Roblox back presses Alt, and Windows counts that as you using the keyboard.
                    if self.in_the_app and self.seconds_until_carrying_on() > 0 and (
                        roblox_window.seconds_since_last_input() < time.monotonic() - tried_at
                    ):
                        since = time.monotonic()
                    elif self.in_the_app:
                        roblox_window.focus_roblox(self.geometry.hwnd)
                        tried_at = time.monotonic()
                    if time.monotonic() - since >= AWAY_SECONDS[in_front]:
                        raise FocusLost(
                            "Roblox didn't come back to the front, so the run stopped" if self.in_the_app else
                            "You switched away from Roblox, so the run stopped. "
                            "Start it again when you're ready"
                        )
                    time.sleep(0.1)
            finally:
                self.in_the_app = False
            # XynClaim's small window stays on top of everything, so it may still cover a button.
            self.make_room(self.geometry.hwnd)
            time.sleep(FRONT_SETTLE_SECONDS)

    def in_app_seconds(self) -> float:
        return IN_APP_PAUSING_SECONDS if self.pause_event.is_set() else IN_APP_SECONDS

    def seconds_until_carrying_on(self) -> float:
        return max(0.0, self.in_app_seconds() - roblox_window.seconds_since_last_input())

    def check_roblox_is_open(self) -> None:
        # The window goes first. Roblox itself can take a few seconds more to end.
        if self.roblox_handle and not (
            self.process_running() and ctypes.windll.user32.IsWindow(self.geometry.hwnd)
        ):
            raise RobloxClosed("Roblox closed during the run")

    def process_running(self, pid: int | None = None) -> bool:
        if self.roblox_handle is None:
            return False
        return ctypes.windll.kernel32.WaitForSingleObject(self.roblox_handle, 0) == 0x102

    def screenshot(self) -> np.ndarray:
        """What the game shows now. This is where a run waits while another window is in front."""
        while True:
            self.normal_input_guard()
            self.check_slot_time()
            self.check_roblox_is_open()
            geometry = roblox_window.client_geometry(self.geometry.hwnd)
            picture = self.capture.grab()
            # If another window came to the front meanwhile, the picture may show that one.
            if self.roblox_in_front():
                break
        if geometry != self.geometry:
            raise RuntimeError("Roblox client geometry changed during the run")
        box = roblox_box(picture)
        if box is not None:
            raise box
        return picture

    def save_diagnostic(self, screen: np.ndarray, label: str) -> Path:
        """Save a local-only screenshot with identity and server-code areas redacted."""
        current_geometry = roblox_window.client_geometry(self.geometry.hwnd) if self.geometry else None
        if current_geometry != self.geometry:
            raise RuntimeError("Roblox geometry changed; diagnostic capture was discarded")
        paths.REPORT_DIR.mkdir(parents=True, exist_ok=True)
        safe_label = re.sub(r"[^a-z0-9_-]+", "_", label.lower()).strip("_") or "state"
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
        path = paths.REPORT_DIR / f"diagnostic_{stamp}_{safe_label}.png"
        redacted = screen.copy()
        redacted[0:115, 0:650] = 0
        redacted[405:605, 1375:1665] = 0  # pre-October 2026 code field
        # October 2026: the private code sits in the left join card, (633, 540).
        redacted[495:590, 380:890] = 0
        if self.access_mode == "shared":
            redacted[:215] = 0  # DBOG's messages at the top can name the friend's code
        if not cv2.imwrite(str(path), redacted):
            raise OSError(f"Couldn't save diagnostic image to {path}")
        reports.prune_report_files("diagnostic_*.png", MAX_DIAGNOSTICS)
        return path

    def shows(self, screen: np.ndarray, *names: str) -> bool:
        """Whether this picture is one of these screens."""
        return any(self.detector.matches(screen, name)[0] for name in names)

    def wait_for(
        self,
        name: str | tuple[str, ...],
        timeout: float,
        on_poll: Callable[[np.ndarray], None] | None = None,
    ) -> tuple[np.ndarray, float]:
        """Keep looking until this screen shows, or one of these screens."""
        names = (name,) if isinstance(name, str) else name
        deadline = self.clock() + timeout
        best_score = 0.0
        while self.clock() < deadline:
            screen = self.screenshot()
            for wanted in names:
                matched, score = self.detector.matches(screen, wanted)
                best_score = max(best_score, score)
                if matched:
                    return screen, score
            if on_poll:
                on_poll(screen)
            time.sleep(POLL_INTERVAL)
        raise TimeoutError(f"Timed out waiting for {' or '.join(names)}; best score {best_score:.3f}")

    def wait_for_either(
        self, first: str, second: str, timeout: float
    ) -> tuple[str | None, np.ndarray | None, float]:
        """The first of two screens to appear, or (None, None, 0.0) on timeout."""
        deadline = self.clock() + timeout
        while self.clock() < deadline:
            screen = self.screenshot()
            for name in (first, second):
                matched, score = self.detector.matches(screen, name)
                if matched:
                    return name, screen, score
            time.sleep(POLL_INTERVAL)
        return None, None, 0.0

    def wait_until_gone(self, name: str, timeout: float) -> None:
        deadline = self.clock() + timeout
        while self.clock() < deadline:
            matched, _ = self.detector.matches(self.screenshot(), name)
            if not matched:
                return
            time.sleep(POLL_INTERVAL)
        raise TimeoutError(f"{name} never disappeared")

    def click_transition(
        self, x: int, y: int, target: str, timeout: float, source: str
    ) -> tuple[np.ndarray, float]:
        """Click something on one screen (source) that opens another (target). Three tries."""
        attempt = 0
        while True:
            before_click = self.screenshot()
            target_visible, target_score = self.detector.matches(
                before_click, target
            )
            if target_visible:
                return before_click, target_score
            source_visible, _ = self.detector.matches(before_click, source)
            if not source_visible:
                # A menu still fading in, or the flash after a click that only
                # previewed, can hide both screens for a moment. Wait for either.
                settle = TRANSITION_GRACE_SECONDS if attempt else SOURCE_SETTLE_SECONDS
                seen, frame, score = self.wait_for_either(target, source, settle)
                if seen == target:
                    return frame, score
                source_visible = seen == source
            if not source_visible:
                raise UnsafeGameState(
                    f"Neither {source} nor {target} was visible before click "
                    f"{attempt + 1}; refusing input"
                )
            if not self.click(x, y, self.showing(source)):
                continue
            attempt += 1
            try:
                return self.wait_for(target, timeout)
            except TimeoutError:
                if attempt == 3:
                    raise
                self.log(f"{source} needs confirmation — retrying ({attempt + 1}/3)")

    def click_until_gone(self, x: int, y: int, source: str, timeout: float) -> None:
        """Click something that makes this screen go away. Two tries."""
        attempt = 0
        while self.detector.matches(self.screenshot(), source)[0]:
            if not self.click(x, y, self.showing(source)):
                continue
            attempt += 1
            try:
                return self.wait_until_gone(source, timeout)
            except TimeoutError:
                if attempt == 2:
                    raise
                self.log(f"{source} needs a confirmation click — retrying once")
