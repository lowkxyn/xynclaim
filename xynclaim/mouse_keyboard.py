"""Send clicks and keys to Roblox."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Callable

import pydirectinput

from xynclaim import roblox_window
from xynclaim.errors import FocusLost, PointerMoved, PressNotSent, ScreenChanged
from xynclaim.roblox_window import SCREEN_HEIGHT, SCREEN_WIDTH, RobloxGeometry

# DBOG looks at the keyboard once per frame, and a key that comes sooner after a click can get lost.
KEYBOARD_REACHES_FIELD_SECONDS = 0.2
POINTER_TOLERANCE = 2  # pixels Windows may round the cursor's place by
PICTURE_SECONDS = 1.5  # how old the picture a click or key relies on may be


class DirectInput:
    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1
    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_ABSOLUTE = 0x8000
    MOUSEEVENTF_VIRTUALDESK = 0x4000
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

    class MouseInput(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong),
        ]

    class KeyboardInput(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong),
        ]

    class InputUnion(ctypes.Union):
        pass

    class Input(ctypes.Structure):
        pass

    InputUnion._fields_ = [("mi", MouseInput), ("ki", KeyboardInput)]
    Input._anonymous_ = ("union",)
    Input._fields_ = [("type", ctypes.c_ulong), ("union", InputUnion)]

    def __init__(self, geometry: RobloxGeometry | None = None) -> None:
        pydirectinput.PAUSE = 0.1
        self.user32 = ctypes.windll.user32
        self.geometry = geometry

    def set_geometry(self, geometry: RobloxGeometry) -> None:
        self.geometry = geometry

    def _absolute_point(self, x: int, y: int) -> tuple[int, int]:
        if self.geometry is None:
            raise RuntimeError("Roblox window geometry is unavailable")
        absolute_x = self.geometry.left + round(x * self.geometry.width / SCREEN_WIDTH)
        absolute_y = self.geometry.top + round(y * self.geometry.height / SCREEN_HEIGHT)
        return absolute_x, absolute_y

    def _mouse_event(self, x: int, y: int, flags: int) -> Input:
        absolute_x, absolute_y = self._absolute_point(x, y)
        virtual_left = self.user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
        virtual_top = self.user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
        virtual_width = self.user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
        virtual_height = self.user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
        normalized_x = round((absolute_x - virtual_left) * 65535 / max(1, virtual_width - 1))
        normalized_y = round((absolute_y - virtual_top) * 65535 / max(1, virtual_height - 1))
        return self.Input(
            type=self.INPUT_MOUSE,
            mi=self.MouseInput(
                normalized_x,
                normalized_y,
                0,
                flags | self.MOUSEEVENTF_VIRTUALDESK,
                0,
                0,
            ),
        )

    def _plain_mouse_event(self, flags: int, dx: int = 0, dy: int = 0) -> Input:
        return self.Input(
            type=self.INPUT_MOUSE,
            mi=self.MouseInput(dx, dy, 0, flags, 0, 0),
        )

    def _send_mouse_events(self, events: ctypes.Array[Input]) -> None:
        expected = len(events)
        sent = self.user32.SendInput(expected, events, ctypes.sizeof(self.Input))
        if sent != expected:
            pressed = any(event.mi.dwFlags & self.MOUSEEVENTF_LEFTDOWN for event in events[:sent])
            error = RuntimeError if pressed else PressNotSent
            raise error(f"Windows accepted only {sent}/{expected} mouse input events")

    def _send_unicode_character(self, character: str) -> None:
        units = character.encode("utf-16-le")
        events: list[DirectInput.Input] = []
        for index in range(0, len(units), 2):
            scan = int.from_bytes(units[index : index + 2], "little")
            events.extend(
                (
                    self.Input(
                        type=self.INPUT_KEYBOARD,
                        ki=self.KeyboardInput(0, scan, self.KEYEVENTF_UNICODE, 0, 0),
                    ),
                    self.Input(
                        type=self.INPUT_KEYBOARD,
                        ki=self.KeyboardInput(
                            0,
                            scan,
                            self.KEYEVENTF_UNICODE | self.KEYEVENTF_KEYUP,
                            0,
                            0,
                        ),
                    ),
                )
            )
        packet = (self.Input * len(events))(*events)
        sent = self.user32.SendInput(len(packet), packet, ctypes.sizeof(self.Input))
        if sent != len(packet):
            raise RuntimeError(
                f"Windows accepted only {sent}/{len(packet)} shared-code input events"
            )

    def click(
        self, x: int, y: int, focus_guard: Callable[[], None], look: Callable[[], bool],
        before_button_send: Callable[[], None] | None = None,
    ) -> None:
        """The only place that presses the mouse button.

        look takes a new picture and says whether the game still shows what this click is for. It comes
        last, so nothing slow can come between it and the press.
        """
        if self.geometry is None:
            raise FocusLost("Roblox couldn't be focused for input")
        time.sleep(0.1)
        focus_guard()
        self._check_window()
        self._aim(x, y)
        focus_guard()
        self._check_window()
        self._check_pointer(x, y)
        looked = time.monotonic()
        if not look():
            raise ScreenChanged
        focus_guard()
        # A paid button is on the same panel as Claim, so where the cursor was sent isn't enough.
        self._check_pointer(x, y)
        self.check_picture_still_fits(looked)
        if before_button_send is not None:
            before_button_send()
        try:
            # Windows lets no other input in between these, so the press can't land where the mouse was
            # moved to since. The button itself has no position: monitors left of the main one need that.
            self._send_mouse_events(
                (self.Input * 3)(
                    self._mouse_event(x, y, self.MOUSEEVENTF_MOVE | self.MOUSEEVENTF_ABSOLUTE),
                    self._plain_mouse_event(self.MOUSEEVENTF_LEFTDOWN),
                    self._plain_mouse_event(self.MOUSEEVENTF_LEFTUP),
                )
            )
        except PressNotSent:
            raise
        except (Exception, KeyboardInterrupt):
            # A partial packet can leave the button down; release without another press.
            try:
                self._send_mouse_events(
                    (self.Input * 1)(self._plain_mouse_event(self.MOUSEEVENTF_LEFTUP))
                )
            except Exception:
                pass
            raise

    def check_picture_still_fits(self, looked: float) -> None:
        """The last check before a click or key that relies on a picture taken at this moment."""
        self._check_window()  # a moved window has something else here
        if time.monotonic() - looked >= PICTURE_SECONDS:
            raise ScreenChanged

    def _check_window(self) -> None:
        if roblox_window.client_geometry(self.geometry.hwnd) != self.geometry:
            raise RuntimeError("Roblox client geometry changed before input")

    def _check_pointer(self, x: int, y: int) -> None:
        wanted_x, wanted_y = self._absolute_point(x, y)
        pointer = wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(pointer)):
            raise RuntimeError("Windows couldn't say where the cursor is")
        if max(abs(pointer.x - wanted_x), abs(pointer.y - wanted_y)) > POINTER_TOLERANCE:
            raise PointerMoved

    def point_at(self, x: int, y: int) -> None:
        self._aim(x, y)

    def _aim(self, x: int, y: int) -> None:
        absolute_x, absolute_y = self._absolute_point(x, y)
        if not self.user32.SetCursorPos(absolute_x, absolute_y):
            raise RuntimeError("Windows couldn't position the Roblox cursor")
        time.sleep(0.02)

        # Roblox's raw-input cursor ignores a zero-delta synthetic move until
        # it sees a real delta. This mirrors XynMacro's proven click sequence.
        self._send_mouse_events(
            (self.Input * 1)(self._plain_mouse_event(self.MOUSEEVENTF_MOVE, 1, 0))
        )
        time.sleep(0.005)
        self._send_mouse_events(
            (self.Input * 1)(self._plain_mouse_event(self.MOUSEEVENTF_MOVE, -1, 0))
        )
        time.sleep(0.01)

        move = (self.Input * 1)(
            self._mouse_event(x, y, self.MOUSEEVENTF_MOVE | self.MOUSEEVENTF_ABSOLUTE)
        )
        self._send_mouse_events(move)
        time.sleep(0.01)
        self._send_mouse_events(move)
        time.sleep(0.01)

    @staticmethod
    def tap(key: str, focus_guard: Callable[[], None], modifier: str | None = None) -> None:
        focus_guard()
        if modifier:
            pydirectinput.keyDown(modifier)
        try:
            pydirectinput.keyDown(key)
            try:
                time.sleep(0.03)
            finally:
                pydirectinput.keyUp(key)
        finally:
            if modifier:
                pydirectinput.keyUp(modifier)

    @staticmethod
    def empty_field(focus_guard: Callable[[], None]) -> None:
        """Take everything out of the text field that was just clicked."""
        time.sleep(KEYBOARD_REACHES_FIELD_SECONDS)
        focus_guard()
        pydirectinput.keyDown("ctrl")
        try:
            focus_guard()
            pydirectinput.press("a")
        finally:
            pydirectinput.keyUp("ctrl")
        focus_guard()
        pydirectinput.press("backspace")

    def type_letter(self, letter: str, focus_guard: Callable[[], None]) -> None:
        focus_guard()
        self._send_unicode_character(letter)
