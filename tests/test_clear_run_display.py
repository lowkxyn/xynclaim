import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

from xynclaim import roblox_window, window_size
from xynclaim import bridge


def display(device, left, top, width, height, primary):
    return window_size.DisplayInfo(device, left, top, width, height, left, top, width, height - 40, primary)


PRIMARY = display("DISPLAY1", 0, 0, 2560, 1600, True)
SECOND = display("DISPLAY2", -1920, 183, 1920, 1080, False)


class FakeUser32:
    def __init__(self, rect, zoomed=False):
        self.rect = rect
        self.zoomed = zoomed
        self.minimized = False
        self.calls = []

    def FindWindowExW(self, _parent, after, _cls, _title):
        # In front of the app is a folder window that's also called XynClaim.
        return {None: 76, 76: 77}.get(after, 0)

    def GetWindowThreadProcessId(self, hwnd, pid_ref):
        pid_ref._obj.value = os.getpid() if hwnd == 77 else 4

    def GetWindowRect(self, _hwnd, rect_ref):
        rect = rect_ref._obj
        rect.left, rect.top, rect.right, rect.bottom = self.rect

    def IsZoomed(self, _hwnd):
        return self.zoomed

    def IsIconic(self, _hwnd):
        return self.minimized

    def ShowWindow(self, hwnd, command):
        self.calls.append(("show", hwnd, command))
        self.minimized = command == bridge.SW_MINIMIZE

    def SetWindowPos(self, hwnd, _after, x, y, width, height, _flags):
        self.calls.append(("move", x, y, width, height))


def run_clear(monkeypatch, user32, displays, roblox=None, run_display="primary"):
    monkeypatch.setattr(bridge.ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    monkeypatch.setattr(window_size, "list_displays", lambda: displays)
    monkeypatch.setattr(roblox_window, "find_roblox_window", lambda: roblox)
    api = bridge.XynClaimAPI(Path(tempfile.mkdtemp()) / "settings.json")
    api._clear_run_display(run_display)
    return api


def test_window_over_run_display_moves_to_other_display(monkeypatch):
    user32 = FakeUser32((100, 80, 1364, 901))
    run_clear(monkeypatch, user32, [PRIMARY, SECOND])
    kind, x, y, width, height = user32.calls[-1]
    assert kind == "move" and (width, height) == (1264, 821)
    assert SECOND.left <= x and x + width <= SECOND.left + SECOND.width


def test_single_display_minimizes_until_the_run_ends(monkeypatch):
    user32 = FakeUser32((100, 80, 1364, 901))
    api = run_clear(monkeypatch, user32, [PRIMARY])
    assert user32.calls == [("show", 77, bridge.SW_MINIMIZE)]
    api._bring_window_back()
    assert user32.calls[1:] == [("show", 77, bridge.SW_RESTORE)]


def test_a_window_you_brought_back_yourself_is_left_alone(monkeypatch):
    user32 = FakeUser32((100, 80, 1364, 901))
    api = run_clear(monkeypatch, user32, [PRIMARY])
    user32.minimized = False
    api._bring_window_back()
    assert len(user32.calls) == 1


def test_a_window_you_minimized_yourself_stays_that_way(monkeypatch):
    user32 = FakeUser32((-1900, 190, -636, 1011))
    api = run_clear(monkeypatch, user32, [PRIMARY, SECOND])
    user32.minimized = True
    api._bring_window_back()
    assert user32.calls == []


def test_window_already_elsewhere_is_left_alone(monkeypatch):
    user32 = FakeUser32((-1900, 190, -636, 1011))
    run_clear(monkeypatch, user32, [PRIMARY, SECOND])
    assert user32.calls == []


def test_during_a_run_the_window_keeps_off_the_display_roblox_really_is_on(monkeypatch):
    user32 = FakeUser32((-1900, 190, -636, 1011))
    api = run_clear(monkeypatch, user32, [PRIMARY, SECOND])
    monkeypatch.setattr(window_size, "display_for_window", lambda hwnd: {5: SECOND}[hwnd])
    api._make_room(5)
    kind, x, _y, width, _height = user32.calls[-1]
    assert kind == "move" and PRIMARY.left <= x and x + width <= PRIMARY.width


def test_current_display_follows_the_open_roblox_window(monkeypatch):
    user32 = FakeUser32((-1900, 190, -636, 1011))
    monkeypatch.setattr(window_size, "display_for_window", lambda _hwnd: SECOND)
    run_clear(monkeypatch, user32, [PRIMARY, SECOND], roblox=SimpleNamespace(hwnd=5), run_display="current")
    kind, x, _y, width, _height = user32.calls[-1]
    assert kind == "move" and PRIMARY.left <= x and x + width <= PRIMARY.width


def test_maximized_window_is_restored_before_moving(monkeypatch):
    user32 = FakeUser32((0, 0, 2560, 1560), zoomed=True)
    run_clear(monkeypatch, user32, [PRIMARY, SECOND])
    assert user32.calls[0] == ("show", 77, bridge.SW_RESTORE)
    assert user32.calls[-1][3] <= SECOND.work_width
