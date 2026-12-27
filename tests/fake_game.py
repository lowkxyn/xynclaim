"""A pretend DBOG for testing whole runs.

Nothing here touches the real screen, mouse, keyboard or clock. `FakeGame.install()`
swaps the Windows calls, the clock and the screen capture inside the xynclaim modules.
The pretend game then answers clicks and keys the way DBOG does, and time only moves
when the app sleeps, so a twelve-slot run takes a moment.

    game = FakeGame({1: Slot(streak=3), 2: Slot(daily=False)})
    game.install(tmp_path)
    runner = DBOGRunner([1, 2], game.log)
    report = runner.run()
    game.uninstall()

`game.at(30, action)` does something 30 seconds in: another window takes focus,
Roblox dies, the player presses pause.
"""
import ctypes
import functools
import os
import subprocess
import sys
import time
import weakref
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROBLOX, SECOND_ROBLOX, XYNCLAIM, OTHER_APP, TASKBAR = 500, 600, 700, 900, 300  # window handles
PROCESS_NAMES = {5252: "RobloxPlayerBeta.exe", os.getpid(): "XynClaim.exe", 6060: "Notepad.exe", 7070: "explorer.exe"}
WINDOW_PROCESS = {SECOND_ROBLOX: 5252, XYNCLAIM: os.getpid(), OTHER_APP: 6060, TASKBAR: 7070}
WINDOW_CLASS = {ROBLOX: "WINDOWSCLIENT", SECOND_ROBLOX: "WINDOWSCLIENT", XYNCLAIM: "WindowsForms10", OTHER_APP: "Notepad", TASKBAR: "Shell_TrayWnd"}
MINIMIZED = (-32000, -32000, 160, 28)  # where Windows puts a minimized window
FRAME = (16, 39)  # window border and title bar, in pixels
DEAF_SECONDS = 0.3  # Roblox ignores clicks this long after coming to the front

# What the app recognises on each screen, named after its ANCHORS.
SCREENS = {
    "blank": (),
    "title": (),
    "main_menu": ("main_menu",),
    "slot_select": ("slot_select",),
    "server_menu": ("server_menu",),
    "private_panel": ("private_panel",),
    "world": ("world",),
    "daily": ("daily_rewards", "world"),
    "game_menu": ("game_menu",),
    "travel_menu": ("game_menu", "travel_menu"),
    "join_error": (),
    "disconnected": (),
}


@dataclass
class Slot:
    """What one character slot does today."""

    streak: int = 0  # days claimed so far, so the button offers streak + 1
    daily: bool = True  # False: already claimed today, so no panel opens
    restore: bool = False  # the paid Restore button is on the panel
    refusals: int = 0  # how many claims the game answers with "Try Again"
    dead_clicks: int = 0  # how many Claim clicks do nothing at all
    closes_panel: bool = False  # the panel shuts by itself once claimed
    locked: bool = False  # today's reward was already used on this account
    missing: bool = False  # not bought, or no character in it
    join_refusals: int = 0  # how many private joins leave the panel open
    panel_blinks: bool = False  # and it goes away for a moment when that happens
    field_eats_a_click: bool = False  # the first click after the code field only leaves the field
    panel_delay: float = 2.0  # seconds from world to panel


class Stuck(BaseException):
    """The app would never finish. Not an Exception, so the app can't catch it and carry on."""


@dataclass
class Shot:
    """A screenshot, and what the pretend game was showing when it was taken."""

    pixels: weakref.ref  # weak, or every old picture would stay in memory
    anchors: tuple
    labels: list
    letters: tuple = ()  # where each letter in the join panel's code field starts and ends


class FakeDetector:
    def __init__(self, game):
        self.game = game

    def score(self, screen, name):
        return 0.95 if name in self.game.shot_of(screen).anchors else 0.1

    def matches(self, screen, name):
        return name in self.game.shot_of(screen).anchors, self.score(screen, name)


class WindowsCalls:
    """Every method that starts with a capital is a pretend Windows function."""

    def __init__(self, game):
        self.game = game
        for name in dir(type(self)):
            if name[0].isupper() or name in {"keybd_event", "mouse_event"}:
                # A partial, unlike a method, lets the app set .argtypes on it.
                setattr(self, name, functools.partial(getattr(type(self), name), self))


def inside(rect, x, y):
    left, top, width, height = rect
    return left <= x < left + width and top <= y < top + height


class User32(WindowsCalls):
    def GetForegroundWindow(self):
        return self.game.foreground

    def SetForegroundWindow(self, hwnd):
        if self.game.focus_allowed and hwnd in self.game.windows:
            self.game.switch_to(hwnd)
        return 1

    def GetWindowThreadProcessId(self, hwnd, pid):
        if pid is not None:
            pid._obj.value = self.game.process_of(hwnd) if hwnd in self.game.windows else 0
        return hwnd

    def IsWindowVisible(self, hwnd):
        return int(hwnd in self.game.windows)

    def EnumWindows(self, visit, data):
        for hwnd in list(self.game.windows):
            if not visit(hwnd, data):
                break
        return 1

    def GetWindowRect(self, hwnd, rect):
        if hwnd not in self.game.windows:
            return 0
        left, top, width, height = self.game.windows[hwnd]
        rect = rect._obj
        rect.left, rect.top, rect.right, rect.bottom = left, top, left + width, top + height
        return 1

    def GetClientRect(self, hwnd, rect):
        if hwnd not in self.game.windows:
            return 0
        _left, _top, width, height = self.game.client(hwnd)
        rect = rect._obj
        rect.left, rect.top, rect.right, rect.bottom = 0, 0, width, height
        return 1

    def ClientToScreen(self, hwnd, point):
        if hwnd not in self.game.windows:
            return 0
        left, top, _width, _height = self.game.client(hwnd)
        point._obj.x += left
        point._obj.y += top
        return 1

    def GetClassNameW(self, hwnd, name, _size):
        name.value = WINDOW_CLASS.get(hwnd, "")
        return len(name.value)

    def GetLastInputInfo(self, info):
        info._obj.dwTime = int(self.game.last_touched * 1000)
        return 1

    def FindWindowExW(self, _parent, after, _class, title):
        return XYNCLAIM if title == "XynClaim" and not after and XYNCLAIM in self.game.windows else 0

    def IsZoomed(self, _hwnd):
        return 0

    def IsIconic(self, hwnd):
        return int(hwnd in self.game.minimized)

    def IsWindow(self, hwnd):
        return int(hwnd in self.game.windows)

    def ShowWindow(self, hwnd, how):
        if how == 6:
            self.game.minimize(hwnd)
        elif how == 9 and hwnd in self.game.minimized:
            self.game.windows[hwnd] = self.game.minimized.pop(hwnd)
        return 1

    def WindowFromPoint(self, point):
        return self.game.window_at(point.x, point.y)

    def SetWindowPos(self, hwnd, _after, left, top, width, height, _flags):
        self.game.note("window moved", [left, top, width, height])
        self.game.windows[hwnd] = (left, top, width, height)
        return 1

    def MonitorFromWindow(self, hwnd, _flags):
        left, top, width, height = self.game.windows.get(hwnd, (0, 0, 1, 1))
        for index, display in enumerate(self.game.displays):
            if inside(display, left + width // 2, top + height // 2):
                return index + 1
        return 1

    def GetMonitorInfoW(self, monitor, info):
        left, top, width, height = self.game.displays[monitor - 1]
        info = info._obj
        info.rcMonitor.left, info.rcMonitor.top = left, top
        info.rcMonitor.right, info.rcMonitor.bottom = left + width, top + height
        info.rcWork.left, info.rcWork.top = left, top
        info.rcWork.right, info.rcWork.bottom = left + width, top + height - 48
        info.dwFlags = int(monitor == 1)
        info.szDevice = f"DISPLAY{monitor}"
        return 1

    def EnumDisplayMonitors(self, _dc, _clip, visit, data):
        for index in range(len(self.game.displays)):
            visit(index + 1, 0, None, data)
        return 1

    def GetSystemMetrics(self, number):
        width = max(left + width for left, _top, width, _height in self.game.displays)
        height = max(top + height for _left, top, _width, height in self.game.displays)
        return {76: self._left(), 77: self._top(), 78: width - self._left(), 79: height - self._top()}[number]

    def _left(self):
        return min(left for left, _top, _width, _height in self.game.displays)

    def _top(self):
        return min(top for _left, top, _width, _height in self.game.displays)

    def SetCursorPos(self, x, y):
        self.game.cursor = (x, y)
        return 1

    def GetCursorPos(self, point):
        point._obj.x, point._obj.y = self.game.cursor
        return 1

    def SendInput(self, count, events, _size):
        for event in events[:count]:
            if event.type == 0 and event.mi.dwFlags & 0x8001 == 0x8001:  # to a place on all screens together
                self.game.cursor = (
                    self._left() + round(event.mi.dx * (self.GetSystemMetrics(78) - 1) / 65535),
                    self._top() + round(event.mi.dy * (self.GetSystemMetrics(79) - 1) / 65535),
                )
            elif event.type == 0 and event.mi.dwFlags == 0x0002:
                self.game.mouse_down()
            elif event.type == 1 and not event.ki.dwFlags & 0x0002:
                self.game.type_character(chr(event.ki.wScan))
        return count

    def PostMessageW(self, hwnd, message, _wparam, _lparam):
        self.game.note("message", [hwnd, message])
        if hwnd == ROBLOX and message == 0x0010 and self.game.closes_politely:
            self.game.after(1.0, self.game.close_roblox)
        return 1

    def OpenDesktopW(self, *_args):
        return 0

    def _nothing(self, *_args):
        return 1

    AllowSetForegroundWindow = AttachThreadInput = BringWindowToTop = _nothing
    SetActiveWindow = SetFocus = SetThreadDesktop = mouse_event = _nothing

    def keybd_event(self, *_args):
        self.game.last_touched = self.game.now  # Windows can't tell it from the player's own keys
        return 1


class Wtsapi32(WindowsCalls):
    def WTSQuerySessionInformationW(self, _server, _session, _kind, info, _size):
        self.info = (wintypes.LONG * 6)(1, 0, 1, 0, 0 if self.game.locked else 1)
        info._obj.contents = self.info
        return 1

    def WTSFreeMemory(self, _info):
        return None


class Kernel32(WindowsCalls):
    def GetCurrentThreadId(self):
        return 1

    def GetTickCount(self):
        return int(self.game.now * 1000)

    def OpenProcess(self, _access, _inherit, pid):
        pid = getattr(pid, "value", pid)
        return pid if self.game.name_of(pid) and self.game.alive(pid) else 0

    def QueryFullProcessImageNameW(self, handle, _flags, name, _size):
        name.value = "C:\\Programs\\" + self.game.name_of(handle)
        return 1

    def WaitForSingleObject(self, handle, _milliseconds):
        return 0x102 if self.game.alive(handle) else 0

    def TerminateProcess(self, handle, _code):
        self.game.note("terminated", handle)
        self.game.after(self.game.exit_seconds, self.game.close_roblox) if self.game.exit_seconds else self.game.close_roblox()
        return 1

    def GetPriorityClass(self, _handle):
        return 0x20

    def SetPriorityClass(self, _handle, priority):
        self.game.note("priority", priority)
        return 1

    def SetThreadExecutionState(self, state):
        self.game.awake = bool(state & 0x2)
        self.game.note("kept awake", self.game.awake)
        return 1

    def CreateMutexW(self, *_args):
        return 77

    def GetLastError(self):
        return 183 if self.game.another_run else 0

    def ReleaseMutex(self, _mutex):
        self.game.note("run lock", "released")
        return 1

    def CloseHandle(self, _handle):
        return 1


class FakeGame:
    def __init__(
        self,
        slots=None,
        *,
        running=False,
        screen="blank",
        picked=None,
        window=(100, 80, 1296, 759),
        displays=((0, 0, 2560, 1440),),
        load_seconds=20.0,
        started=datetime(2026, 12, 25, 0, 30, tzinfo=timezone.utc),
    ):
        self.slots = slots or {}
        self.now = 1000.0
        self.started = started - timedelta(seconds=self.now)
        self.screen = "blank"
        self.slot = picked  # the slot being previewed or played
        self.selected = None
        self.typed = ""
        self.right_code = None  # any other code is refused, and the field emptied
        self.lost_letters = set()  # typed letters that never arrive, counted from 1 over the whole run
        self.letters_typed = 0
        self.garbled_entries = 0  # how many times a code arrives with a wrong letter in it
        self.field_delay = 0.0  # seconds before letters show up in the field
        self.field_holds = 99  # letters
        self.touching_letters = set()  # these, counted from 1, touch the one before them
        self.deaf_to_backspace = False
        self.all_selected_once = False
        self.ctrl_down = False
        self.all_selected = False  # Ctrl+A: the next letter replaces everything
        self.cursor = (0, 0)
        self.toast_until = 0.0
        self.button = "claim"
        self.windows = {XYNCLAIM: (1400, 900, 900, 500)}
        self.roblox_rect = (100, 80, 1296, 759) if window in displays else window
        self.displays = displays
        self.minimized = {}  # window -> where it was
        self.roblox_pid = 4242  # goes up by one each time Roblox is opened again
        self.was_open = running
        self.on_top = set()  # windows that stay above the one in front
        self.foreground = XYNCLAIM
        self.front_since = 0.0  # when Roblox last came to the front
        self.last_touched = self.now  # when the player last used the mouse or keyboard
        self.focus_allowed = True
        self.launch_seconds = 4.0
        self.closes_politely = True
        self.exit_seconds = 0.0  # how long Windows needs to end it by force
        self.locked = False  # Windows' lock screen
        self.another_run = False
        self.shut = False  # DBOG is down for an update
        self.disconnect_code = 278  # what the Disconnected box says
        self.reconnects = 0  # how many times Reconnect was pressed
        self.opens = True  # False: Roblox never shows a window
        self.awake = False
        self.load_seconds = load_seconds
        self.play_ready_at = 0.0
        self.queue = []  # (when, order, action)
        self.order = 0
        self.shots = deque(maxlen=12)  # the app only looks back a few pictures
        self.grabs = 0
        self.grabs_this_moment = 0  # pictures since time last moved
        self.sleeps = 0
        self.on_grab = {}  # screenshot number -> action
        self.trace = []
        self.in_code_field = False
        self.stray = []  # clicks that hit nothing on the current screen
        self.forbidden = []  # clicks that cost Robux or change the player's server
        self.elsewhere = []  # clicks and keys that landed outside Roblox
        self.claims = []  # accepted claims, as (slot, day)
        self.codes = []  # what was in the code field at each Join
        self.lines = []
        self._saved = []
        if running:
            self.windows[ROBLOX] = window
            self.screen = screen

    # Time and notes

    def at(self, seconds, action):
        """Do something this many seconds after the run started."""
        self.after(seconds - (self.now - 1000.0), action)

    def after(self, seconds, action):
        self.order += 1
        self.queue.append((self.now + seconds, self.order, action))

    def sleep(self, seconds):
        self.sleeps += 1
        self.grabs_this_moment = 0
        if self.now > 1000.0 + 6 * 3600:
            raise Stuck("the run has gone on for six hours")
        until = self.now + max(0.0, seconds)
        while self.queue and min(self.queue)[:2] <= (until, float("inf")):
            event = min(self.queue, key=lambda item: item[:2])
            self.queue.remove(event)
            self.now = max(self.now, event[0])
            event[2]()
        self.now = max(self.now, until)

    def note(self, kind, detail=None):
        self.trace.append((round(self.now - 1000.0, 3), kind, detail))

    def log(self, message):
        self.lines.append(message)
        self.note("log", message)

    def show(self, screen, after=0.0):
        def change():
            if ROBLOX in self.windows:
                self.screen = screen
                self.note("screen", screen)

        if after:
            self.after(after, change)
        else:
            change()

    # Windows and processes

    def process_of(self, hwnd):
        return self.roblox_pid if hwnd == ROBLOX else WINDOW_PROCESS.get(hwnd, 0)

    def name_of(self, pid):
        return "RobloxPlayerBeta.exe" if 4242 <= pid <= self.roblox_pid else PROCESS_NAMES.get(pid, "")

    def alive(self, pid):
        if 4242 <= pid <= self.roblox_pid:
            return pid == self.roblox_pid and ROBLOX in self.windows
        return pid != 5252 or SECOND_ROBLOX in self.windows

    def client(self, hwnd):
        left, top, width, height = self.windows[hwnd]
        if (left, top, width, height) in self.displays:
            return left, top, width, height  # fullscreen has no border
        return left + FRAME[0] // 2, top + FRAME[1] - FRAME[0] // 2, width - FRAME[0], height - FRAME[1]

    def switch_to(self, hwnd):
        if self.foreground != hwnd:
            self.foreground = hwnd
            self.front_since = self.now
            self.note("front window", self.name_of(self.process_of(hwnd)))

    def player_opens(self, hwnd, for_seconds=0.0):
        """The player clicks a window, and keeps using it for a while."""
        self.windows.setdefault(hwnd, (0, 0, 2560, 1440))
        if hwnd in self.minimized:
            self.windows[hwnd] = self.minimized.pop(hwnd)
        self.switch_to(hwnd)
        self.last_touched = self.now
        for second in range(1, int(for_seconds) + 1):
            self.after(second, lambda: setattr(self, "last_touched", self.now))

    def pops_up(self, seconds):
        """Another program's window takes the front for a moment, then closes itself."""
        behind = self.foreground
        self.windows[OTHER_APP] = (600, 300, 900, 600)
        self.switch_to(OTHER_APP)

        def close():
            self.windows.pop(OTHER_APP, None)
            if self.foreground == OTHER_APP:
                self.switch_to(behind)

        self.after(seconds, close)

    def minimize(self, hwnd):
        if hwnd in self.windows and hwnd not in self.minimized:
            self.minimized[hwnd] = self.windows[hwnd]
            self.windows[hwnd] = MINIMIZED
            if self.foreground == hwnd:
                self.foreground = 0  # the desktop, if nothing else is open
                for other in self.windows:
                    if other not in self.minimized:
                        self.switch_to(other)
                        break

    def window_at(self, x, y):
        for hwnd in [*self.on_top, self.foreground, *self.windows]:
            if hwnd in self.windows and inside(self.windows[hwnd], x, y):
                return hwnd
        return 0

    def launch_roblox(self, *_args):
        self.note("launch")
        if ROBLOX in self.windows or not self.opens:
            return True

        self.after(self.launch_seconds, self.open_roblox)
        return True

    def open_roblox(self):
        """Roblox's window comes up with DBOG loading in it, whoever started it."""
        if ROBLOX in self.windows:
            return
        self.roblox_pid += int(self.was_open)
        self.was_open = True
        self.windows[ROBLOX] = self.roblox_rect
        self.switch_to(ROBLOX)
        self.screen = "blank"
        self.show("join_error" if self.shut else "title", 15.0)

    def loses_connection(self):
        """Roblox drops out of the server, whatever DBOG was showing or loading."""
        if ROBLOX in self.windows:
            self.queue = [event for event in self.queue if event[2].__name__ not in {"change", "_enter_world"}]
            self.disconnect_code = 277
            self.show("disconnected")

    def close_roblox(self):
        if self.windows.pop(ROBLOX, None):
            self.note("roblox closed")
            self.screen = "blank"
            self.foreground = OTHER_APP if OTHER_APP in self.windows else XYNCLAIM

    def run_command(self, command, **_options):
        output = ""
        if command[0] == "tasklist" and ROBLOX in self.windows:
            output = f'"RobloxPlayerBeta.exe","{self.roblox_pid}","Console","1","900,000 K"\nRobloxPlayerBeta.exe  {self.roblox_pid}'
        elif command[0] == "taskkill":
            self.note("taskkill", command[-1])
            self.close_roblox()
        return SimpleNamespace(stdout=output, returncode=0)

    # What the screen shows

    def labels(self):
        labels = []
        if self.screen == "daily":
            slot = self.slots[self.slot]
            labels.append((490, 740, f"Streak {slot.streak} / 14"))
            text = {"claim": f"Claim Day {slot.streak % 14 + 1}", "refused": "Try Again", "claimed": "Claimed"}[self.button]
            labels.append((960, 738, text))
            if slot.restore:
                labels.append((1395, 269, "Restore · R$ 45"))
        if self.screen == "join_error":
            labels += [
                (960, 440, "Join Error"),
                (960, 527, "You do not have permission to join this experience."),
                (960, 548, "(Error Code: 524)"),
                (960, 627, "Leave"),
            ]
        if self.screen == "disconnected":
            labels += [
                (960, 440, "Disconnected"),
                (960, 527, "You were disconnected for being idle 20 minutes"),
                (960, 548, f"(Error Code: {self.disconnect_code})"),
                (868, 627, "Leave"),
                (1053, 627, "Reconnect"),
            ]
        if self.now < self.toast_until:
            labels.append((960, 80, "Daily reward"))
            slot = self.slots[self.slot]
            labels.append((
                960, 110,
                "This boost was already claimed on this account." if slot.locked else "You received +1,250 Zeni.",
            ))
        return labels

    def grab(self, _area=None):
        self.grabs += 1
        self.grabs_this_moment += 1
        if self.grabs_this_moment > 50:
            raise Stuck("the app keeps looking without ever waiting")
        action = self.on_grab.pop(self.grabs, None)
        if action:
            action()
        anchors = SCREENS[self.screen]
        if self.screen == "daily" and self.slots[self.slot].restore:
            anchors += ("restore_streak",)
        if self.screen == "daily" and self.button == "refused" and self._cursor_in((845, 712, 230, 53)):
            anchors += ("try_again",)  # the words look different without the cursor on them
        pixels = np.zeros((1080, 1920, 4), dtype=np.uint8)
        if self.screen in {"join_error", "disconnected"}:  # Roblox's own grey box
            pixels[415:665, 760:1160] = (61, 59, 58, 255)
        if self.screen == "disconnected":
            pixels[609:645, 965:1140] = 255
        letters = ()
        if self.screen == "private_panel":
            letters = self._letters_in_field()
        self.shots.append(Shot(weakref.ref(pixels), anchors, self.labels(), letters))
        return pixels

    def _letters_in_field(self):
        """In the middle of the field, like DBOG shows them, each with a width of its own."""
        widths = [8 + ord(letter) % 7 for letter in self.typed]
        x = 195 - (sum(widths) + 3 * len(widths)) // 2
        letters = []
        for number, width in enumerate(widths, 1):
            if number in self.touching_letters and letters:
                letters[-1] = (letters[-1][0], x + width)
            else:
                letters.append((x, x + width))
            x += width + 3
        if self._cursor_in((440, 512, 390, 56)):  # looks like one more
            letters.append((370, 385))
        return tuple(letters)

    def _cursor_in(self, area):
        left, top, width, height = self.client(ROBLOX)
        x, y = self.cursor
        return inside(area, (x - left) * 1920 / width, (y - top) * 1080 / height)

    def shot_of(self, image):
        pixels = image if image.base is None else image.base
        return next(shot for shot in reversed(self.shots) if shot.pixels() is pixels)

    def read_labels(self, image):
        """Stands in for OCR: the text whose position falls inside this crop."""
        shot = self.shot_of(image)
        offset = image.__array_interface__["data"][0] - shot.pixels().__array_interface__["data"][0]
        top, left = divmod(offset // 4, 1920)
        height, width = image.shape[:2]
        return [
            text for x, y, text in sorted(shot.labels, key=lambda label: label[1])
            if top <= y < top + height and left <= x < left + width
        ]

    # Mouse and keys

    def mouse_down(self):
        x, y = self.cursor
        hwnd = self.window_at(x, y)
        if hwnd != ROBLOX:
            self.elsewhere.append(("click", x, y))
            self.note("click outside Roblox", [x, y])
            return
        left, top, width, height = self.client(ROBLOX)
        x, y = round((x - left) * 1920 / width), round((y - top) * 1080 / height)
        if self.now - self.front_since < DEAF_SECONDS:
            self.note("click too early", [self.screen, x, y])
            return
        self.note("click", [self.screen, x, y])
        react = getattr(self, f"_click_{self.screen}", None)
        if react is None or react(x, y) is False:
            self.stray.append((self.screen, x, y))

    def type_character(self, character):
        if self.foreground != ROBLOX:
            self.elsewhere.append(("key", character))
        elif self.screen == "private_panel":
            self.letters_typed += 1
            if self.letters_typed not in self.lost_letters:
                self._field_gets(character)
        self.note("typed", character)

    def _field_gets(self, letter):
        if self.garbled_entries and self.all_selected_once:
            self.garbled_entries -= 1
            letter = "?"
        self.all_selected_once = False

        def arrive():
            if len(self.typed) < self.field_holds:
                self.typed += letter

        self.after(self.field_delay, arrive) if self.field_delay else arrive()

    def key_up(self, key):
        if key == "ctrl":
            self.ctrl_down = False
        return True

    def key_down(self, key):
        self.note("key", key)
        if key == "ctrl":
            self.ctrl_down = True
        if key in {"ctrl", "shift"}:
            return True
        if self.foreground != ROBLOX:
            self.elsewhere.append(("key", key))
        elif key == "f11":
            fullscreen = self.windows[ROBLOX] in self.displays
            if fullscreen:
                self.windows[ROBLOX] = self.roblox_rect
            else:
                self.roblox_rect = self.windows[ROBLOX]
                monitor = User32(self).MonitorFromWindow(ROBLOX, 2)
                self.windows[ROBLOX] = self.displays[monitor - 1]
        elif key == "m" and self.screen == "world":
            self.show("game_menu", 0.3)
        elif key == "m" and self.screen in {"game_menu", "travel_menu"}:
            self.show("world", 0.3)
        elif key == "a" and self.ctrl_down:
            self.all_selected = True
        elif key == "backspace" and not self.deaf_to_backspace:
            left = "" if self.all_selected else self.typed[:-1]
            self.all_selected, self.all_selected_once = False, True
            self.after(self.field_delay, lambda: setattr(self, "typed", left))
        return True

    def _click_disconnected(self, x, y):
        if not inside((965, 609, 175, 36), x, y):
            return False
        self.reconnects += 1
        self.show("blank", 0.5)
        self.show("title", 12.0)
        return True

    def _click_title(self, _x, _y):
        self.show("main_menu", 1.0)
        self.play_ready_at = self.now + 3.0

    def _click_main_menu(self, x, y):
        if not inside((700, 850, 520, 70), x, y):
            return y < 400  # the harmless wake-up click near the top
        if self.now >= self.play_ready_at:
            self.selected = None
            self.show("slot_select", 0.6)
        return True

    def _click_slot_select(self, x, y):
        for number in range(1, 13):
            column, row = (number - 1) % 2, (number - 1) // 2
            if abs(x - (1200 if column else 715)) < 200 and abs(y - (330 + row * 122)) < 50:
                if self.selected != number:
                    self.selected = number  # the first click only previews the slot
                elif not self.slots.get(number, Slot()).missing:
                    self.slot = number
                    self.slots.setdefault(number, Slot())
                    self.show("blank", 0.05)
                    self.show("server_menu", 1.5)
                return True
        return False

    def _click_server_menu(self, x, y):
        if not inside((640, 220, 600, 100), x, y):
            return False
        self.typed = ""
        self.show("private_panel", 0.5)
        return True

    def _click_private_panel(self, x, y):
        slot = self.slots[self.slot]
        if inside((480, 660, 306, 52), x, y):  # Join Server
            if slot.field_eats_a_click and self.in_code_field:
                self.in_code_field = False
                return True
            self.codes.append(self.typed)
            if self.right_code not in {None, self.typed}:
                self.typed = ""
                return True
            if slot.join_refusals:
                slot.join_refusals -= 1
                if slot.panel_blinks:
                    self.show("blank", 0.3)
                    self.show("private_panel", 0.8)
                return True
        elif inside((860, 885, 200, 50), x, y):  # Quick Join, a public server
            pass
        elif inside((480, 585, 306, 60), x, y):
            self.forbidden.append(("Generate", x, y))
            return True
        else:
            self.in_code_field = inside((480, 505, 306, 70), x, y)
            return self.in_code_field
        self.show("blank", 1.0)
        self.after(1.0 + self.load_seconds, self._enter_world)
        return True

    def _enter_world(self):
        if ROBLOX not in self.windows:
            return
        slot = self.slots[self.slot]
        self.button = "claim"
        self.show("world")
        if slot.daily:
            self.show("daily", slot.panel_delay)

    def _click_daily(self, x, y):
        slot = self.slots[self.slot]
        if slot.restore and inside((1297, 247, 197, 45), x, y):
            self.forbidden.append(("Restore", x, y))
            return True
        if inside((440, 805, 120, 30), x, y):  # Back
            self.show("world", 0.3)
            return True
        if not inside((845, 712, 230, 53), x, y):
            return False
        if self.button == "claimed":
            return True
        if slot.dead_clicks:
            slot.dead_clicks -= 1
        elif slot.refusals:
            slot.refusals -= 1
            self.after(0.6, lambda: setattr(self, "button", "refused"))
        else:
            self.after(0.8, self._accept_claim)
        return True

    def _accept_claim(self):
        slot = self.slots[self.slot]
        if ROBLOX not in self.windows or not slot.daily:
            return
        slot.streak = slot.streak % 14 + 1
        slot.daily = slot.restore = False
        self.button = "claimed"
        self.toast_until = self.now + 6.0
        self.claims.append((self.slot, slot.streak))
        self.note("claimed", [self.slot, slot.streak])
        if slot.closes_panel:
            self.show("world")

    def _click_game_menu(self, x, y):
        if not inside((12, 575, 46, 46), x, y):
            return False
        self.show("travel_menu", 0.3)
        return True

    def _click_travel_menu(self, x, y):
        if not inside((60, 462, 250, 44), x, y):
            return False
        self.show("blank", 0.5)
        self.show("title", 12.0)
        return True

    # Putting the pretend game under the app

    def swap(self, owner, name, value):
        self._saved.append((owner, name, getattr(owner, name)))
        setattr(owner, name, value)

    def install(self, data_dir=None):
        """Point every loaded xynclaim module at this game.

        The app's modules are searched by name, so moving code between them doesn't
        need a change here.
        """
        from xynclaim import ocr, settings  # noqa: F401 - the app loads settings late, and its clock counts too

        game = self

        class GameDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                moment = game.started + timedelta(seconds=game.now)
                return moment.astimezone(tz) if tz else moment.astimezone().replace(tzinfo=None)

        stand_ins = {
            "time": SimpleNamespace(
                sleep=self.sleep, monotonic=lambda: self.now, time=lambda: self.started.timestamp() + self.now,
                strftime=time.strftime,
            ),
            "datetime": GameDatetime,
            "pydirectinput": SimpleNamespace(
                PAUSE=0, keyDown=lambda key: self.key_down(key), keyUp=self.key_up, press=lambda key: self.key_down(key)
            ),
            "mss": SimpleNamespace(mss=lambda: SimpleNamespace(grab=self.grab, close=lambda: None)),
            "subprocess": SimpleNamespace(run=self.run_command, CREATE_NO_WINDOW=subprocess.CREATE_NO_WINDOW),
            "launch_roblox_on_default_desktop": self.launch_roblox,
            "mute_process_audio": lambda pid: self.note("muted", pid) or [("session", False)],
            "restore_process_audio": lambda sessions: self.note("unmuted"),
            "VisualDetector": lambda: FakeDetector(self),
            "letters_in_code_field": lambda screen: self.shot_of(screen).letters,
        }
        self.swap(ocr, "ocr_lines", self.read_labels)
        self.swap(os, "fsync", lambda _file: None)  # waiting for the disk is most of a pretend run
        self.swap(ctypes, "windll", SimpleNamespace(user32=User32(self), kernel32=Kernel32(self), wtsapi32=Wtsapi32(self)))
        for module_name, module in list(sys.modules.items()):
            if not module_name.startswith("xynclaim"):
                continue
            for name, stand_in in stand_ins.items():
                if hasattr(module, name):
                    self.swap(module, name, stand_in)
            if data_dir is not None:
                for name, value in list(vars(module).items()):
                    if isinstance(value, Path) and self._is_data(value):
                        self.swap(module, name, self._moved(value, Path(data_dir)))
        return self

    @staticmethod
    def _is_data(path):
        return "XynClaim" in path.parts or path.name == "GlobalBasicSettings_13.xml"

    @staticmethod
    def _moved(path, data_dir):
        if "XynClaim" not in path.parts:
            return data_dir / path.name
        last = max(index for index, part in enumerate(path.parts) if part == "XynClaim")
        return data_dir.joinpath(*path.parts[last + 1:])

    def uninstall(self):
        for owner, name, value in reversed(self._saved):
            setattr(owner, name, value)
        self._saved.clear()
