"""Look at the game, click it, and wait for a screen to appear or go."""
from __future__ import annotations

import ctypes
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from xynclaim import paths, reports, roblox_window, server_access
from xynclaim.errors import FocusLost, RunStopped, UnsafeGameState
from xynclaim.reports import MAX_DIAGNOSTICS
from xynclaim.roblox_window import ROBLOX_PROCESS

POLL_INTERVAL = 0.12
# How long a menu transition may show neither screen after a click landed.
TRANSITION_GRACE_SECONDS = 10.0
# How long a source screen may take to finish fading in before the first click.
SOURCE_SETTLE_SECONDS = 2.0


class GameScreen:
    """The eyes and hands of a run. Every other part builds on this one."""

    def clock(self) -> float:
        """Monotonic time minus time spent paused, so waits don't expire while paused."""
        return time.monotonic() - getattr(self, "_paused_seconds", 0.0)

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
        if self.stop_event.is_set():
            raise RunStopped

    def normal_input_guard(self) -> None:
        self.check_stopped()
        self.require_focus(cancel_check=self.check_stopped)
        self.check_stopped()

    def click(
        self, x: int, y: int, clicks: int = 1, cleanup: bool = False,
        before_button_send: Callable[[], None] | None = None,
    ) -> None:
        focus_guard = self.require_focus if cleanup else self.normal_input_guard

        def click_guard() -> None:
            focus_guard()
            if self.geometry is not None:
                target_process = roblox_window.process_name_at_screen_point(
                    self.geometry.left + x,
                    self.geometry.top + y,
                )
                if target_process.lower() != ROBLOX_PROCESS:
                    raise FocusLost(
                        f"Roblox click point ({x}, {y}) is obstructed by "
                        f"{target_process or 'an unknown window'}"
                    )

        click_guard()
        if before_button_send is None:
            self.input.click(x, y, click_guard, clicks)
        else:
            self.input.click(x, y, click_guard, clicks, before_button_send=before_button_send)

    def tap(self, key: str, modifier: str | None = None) -> None:
        self.normal_input_guard()
        if modifier:
            self.input.tap(key, self.normal_input_guard, modifier)
        else:
            self.input.tap(key, self.normal_input_guard)

    def require_focus(
        self, timeout: float = 3.0, cancel_check: Callable[[], None] | None = None
    ) -> None:
        if cancel_check is not None:
            cancel_check()
        if self.geometry is not None:
            if ctypes.windll.user32.GetForegroundWindow() == self.geometry.hwnd:
                return
            if cancel_check is not None and getattr(self, "_focus_stop_armed", False):
                raise FocusLost(
                    "You switched away from Roblox, so the run stopped. "
                    "Start it again when you're ready"
                )
            deadline = self.clock() + timeout
            while self.clock() < deadline:
                if cancel_check is not None:
                    cancel_check()
                if roblox_window.focus_roblox(self.geometry.hwnd):
                    return
                time.sleep(0.1)
        raise FocusLost(
            f"Roblox lost focus (foreground window: {roblox_window.foreground_process_name() or 'unknown'})"
        )

    def process_running(self, pid: int | None = None) -> bool:
        if self.roblox_handle is None:
            return False
        return ctypes.windll.kernel32.WaitForSingleObject(self.roblox_handle, 0) == 0x102

    def screenshot(self) -> np.ndarray:
        self.normal_input_guard()
        if self.roblox_handle and not self.process_running():
            raise RuntimeError("The attached Roblox process exited during the run")
        if self.geometry is not None and roblox_window.client_geometry(self.geometry.hwnd) != self.geometry:
            raise RuntimeError("Roblox client geometry changed during the run")
        return self.capture.grab()

    def save_diagnostic(self, screen: np.ndarray, label: str) -> Path:
        """Save a local-only screenshot with identity and server-code areas redacted."""
        self.require_focus()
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
        if not cv2.imwrite(str(path), redacted):
            raise OSError(f"Couldn't save diagnostic image to {path}")
        reports.prune_report_files("diagnostic_*.png", MAX_DIAGNOSTICS)
        return path

    def wait_for(
        self,
        name: str,
        timeout: float,
        on_poll: Callable[[np.ndarray, float], None] | None = None,
    ) -> tuple[np.ndarray, float]:
        deadline = self.clock() + timeout
        best_score = 0.0
        while self.clock() < deadline:
            screen = self.screenshot()
            matched, score = self.detector.matches(screen, name)
            best_score = max(best_score, score)
            if matched:
                return screen, score
            if on_poll:
                on_poll(screen, score)
            time.sleep(POLL_INTERVAL)
        raise TimeoutError(f"Timed out waiting for {name}; best score {best_score:.3f}")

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
        self,
        x: int,
        y: int,
        target: str,
        timeout: float,
        source: str,
        clicks: int = 1,
    ) -> tuple[np.ndarray, float]:
        for attempt in range(3):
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
            self.click(x, y, clicks)
            try:
                return self.wait_for(target, timeout)
            except TimeoutError:
                if attempt < 2:
                    self.log(
                        f"{source} needs confirmation — retrying ({attempt + 2}/3)"
                    )
                    continue
                raise
        raise AssertionError("unreachable")

    def click_until_gone(
        self,
        x: int,
        y: int,
        source: str,
        timeout: float,
        clicks: int = 1,
        before_first_click: Callable[[], None] | None = None,
        on_input_not_sent: Callable[[], None] | None = None,
        validate_source: Callable[[np.ndarray], None] | None = None,
        retry: bool = True,
    ) -> bool:
        clicked = False
        button_attempted = False

        def before_button_send() -> None:
            nonlocal button_attempted
            button_attempted = True

        for attempt in range(2 if retry else 1):
            before_click = self.screenshot()
            source_visible, _ = self.detector.matches(before_click, source)
            if not source_visible:
                return clicked
            if validate_source is not None:
                validate_source(before_click)
            try:
                if attempt == 0 and before_first_click is not None:
                    before_first_click()
                if on_input_not_sent is None:
                    self.click(x, y, clicks)
                else:
                    self.click(x, y, clicks, before_button_send=before_button_send)
            except (Exception, KeyboardInterrupt):
                if not clicked and not button_attempted and on_input_not_sent is not None:
                    on_input_not_sent()
                raise
            clicked = True
            try:
                self.wait_until_gone(source, timeout)
                return True
            except TimeoutError:
                if attempt == 0 and retry:
                    self.log(f"{source} needs a confirmation click — retrying once")
                    continue
                raise
