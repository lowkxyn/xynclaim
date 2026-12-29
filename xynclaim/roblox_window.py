"""Find Roblox's window, start Roblox, and bring it to the front."""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

GAME_URI = "roblox://placeId=4195834406"
SCREEN_WIDTH = 1920
SCREEN_HEIGHT = 1080


def _configure_winapi() -> None:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        # Per-monitor DPI awareness keeps client geometry, capture, and SendInput
        # in the same physical-pixel coordinate space.
        dpi_result = ctypes.windll.shcore.SetProcessDpiAwareness(2)
        if dpi_result not in (0, -2147024891):  # S_OK or already configured
            raise RuntimeError(f"Windows rejected per-monitor DPI awareness ({dpi_result})")
    except AttributeError:
        if not user32.SetProcessDPIAware():
            raise RuntimeError("Windows couldn't enable DPI-aware coordinates")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    kernel32.GetPriorityClass.restype = wintypes.DWORD
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]


_configure_winapi()


def find_roblox_executable() -> str | None:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Classes\roblox\shell\open\command"
        ) as key:
            val, _ = winreg.QueryValueEx(key, "")
            val = val.strip()
            if val.startswith('"'):
                end = val.find('"', 1)
                if end != -1:
                    return val[1:end]
            return val.split()[0]
    except Exception:
        pass
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    if local_appdata:
        candidates = list(
            Path(local_appdata).glob("Roblox/Versions/*/RobloxPlayerBeta.exe")
        )
        if candidates:
            return str(candidates[-1])
    return None


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_char_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def launch_roblox_on_default_desktop(game_uri: str = GAME_URI) -> bool:
    ensure_default_desktop()
    exe = find_roblox_executable()
    if exe and os.path.exists(exe):
        cmd = f'"{exe}" {game_uri}'
        si = _STARTUPINFOW()
        si.cb = ctypes.sizeof(_STARTUPINFOW)
        si.lpDesktop = "WinSta0\\Default"
        pi = _PROCESS_INFORMATION()
        res = ctypes.windll.kernel32.CreateProcessW(
            None,
            cmd,
            None,
            None,
            False,
            0,
            None,
            None,
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if res:
            ctypes.windll.kernel32.CloseHandle(pi.hThread)
            ctypes.windll.kernel32.CloseHandle(pi.hProcess)
            return True
    try:
        os.startfile(game_uri)
        return True
    except Exception:
        return False


ROBLOX_PROCESS = "robloxplayerbeta.exe"


@dataclass(frozen=True)
class RobloxGeometry:
    hwnd: int
    left: int
    top: int
    width: int
    height: int


def client_geometry(hwnd: int) -> RobloxGeometry | None:
    client = wintypes.RECT()
    origin = wintypes.POINT(0, 0)
    user32 = ctypes.windll.user32
    if not user32.GetClientRect(hwnd, ctypes.byref(client)):
        return None
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    width = client.right - client.left
    height = client.bottom - client.top
    if width < 640 or height < 480:
        return None
    return RobloxGeometry(hwnd, origin.x, origin.y, width, height)


def unminimize(hwnd: int) -> None:
    """A minimized window has no size, so nothing else works on it until it's back."""
    if ctypes.windll.user32.IsIconic(hwnd):
        ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE


def wait_for_stable_geometry(
    hwnd: int, timeout: float = 30.0, stable_for: float = 2.0,
    cancel_check: Callable[[], None] | None = None, process_id: int | None = None,
) -> RobloxGeometry:
    """Wait through Roblox's launch window replacement and resize animation.

    process_id: only accept another window of this process.
    """
    deadline = time.monotonic() + timeout
    last_bounds: tuple[int, int, int, int, int] | None = None
    stable_since = time.monotonic()
    latest: RobloxGeometry | None = None
    while time.monotonic() < deadline:
        if cancel_check is not None:
            cancel_check()
        unminimize(hwnd)
        latest = client_geometry(hwnd)
        if latest is None:
            replacement = find_roblox_window(process_id)
            if replacement is not None:
                hwnd = replacement.hwnd
                latest = replacement
            else:
                last_bounds = None
                stable_since = time.monotonic()
                time.sleep(0.2)
                continue
        bounds = (latest.hwnd, latest.left, latest.top, latest.width, latest.height)
        if bounds != last_bounds:
            last_bounds = bounds
            stable_since = time.monotonic()
        elif time.monotonic() - stable_since >= stable_for:
            return latest
        time.sleep(0.2)
    if latest is None:
        raise RuntimeError("Roblox client area became unavailable")
    raise RuntimeError("Roblox window size didn't stabilize after launch")


def process_id(hwnd: int) -> int:
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _process_image_name(hwnd: int) -> str:
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    # Enough for the program's name. It doesn't ask for permission to read the program's memory.
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        name = ctypes.create_unicode_buffer(260)
        size = wintypes.DWORD(260)
        if not ctypes.windll.kernel32.QueryFullProcessImageNameW(
            handle, 0, name, ctypes.byref(size)
        ):
            return ""
        return name.value
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def foreground_process_name() -> str:
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    return os.path.basename(_process_image_name(hwnd)) if hwnd else ""


# Parts of Windows that come to the front for a moment on the way to another window.
WINDOWS_PROGRAMS = {"startmenuexperiencehost.exe", "searchhost.exe", "shellexperiencehost.exe"}
# Explorer draws the taskbar and Alt+Tab, but also these: a folder window and the desktop.
EXPLORER_APP_WINDOWS = {"CabinetWClass", "Progman", "WorkerW"}


def who_is_in_front() -> str:
    """Whose window has the keyboard: "xynclaim", "windows" (taskbar, Alt+Tab, Start, or no
    window at all) or "another app". Only asked when it isn't the game."""
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "windows"
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == os.getpid():
        return "xynclaim"
    program = os.path.basename(_process_image_name(hwnd)).lower()
    if program == "explorer.exe":
        window_class = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, window_class, 64)
        return "another app" if window_class.value in EXPLORER_APP_WINDOWS else "windows"
    return "windows" if program in WINDOWS_PROGRAMS else "another app"


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def pc_is_locked() -> bool:
    """Whether Windows shows its lock screen. Nothing can be seen or clicked then."""
    wtsapi32 = ctypes.windll.wtsapi32
    info, size = ctypes.POINTER(wintypes.LONG)(), wintypes.DWORD()
    this_server, this_session, session_info_ex = None, -1, 25
    if not wtsapi32.WTSQuerySessionInformationW(
        this_server, this_session, session_info_ex, ctypes.byref(info), ctypes.byref(size)
    ):
        return False  # not known, so let the run find out
    try:
        return info[4] == 0  # SessionFlags: 0 locked, 1 unlocked
    finally:
        wtsapi32.WTSFreeMemory(info)


def seconds_since_last_input() -> float:
    """How long nobody has touched the mouse or keyboard."""
    last = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO), 0)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last))
    # Both count milliseconds and start again at 0 after 49 days.
    return ((ctypes.windll.kernel32.GetTickCount() - last.dwTime) & 0xFFFFFFFF) / 1000


def process_name_at_screen_point(x: int, y: int) -> str:
    user32 = ctypes.windll.user32
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    return os.path.basename(_process_image_name(hwnd)) if hwnd else ""


def roblox_focused() -> bool:
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    if not hwnd:
        return False
    if os.path.basename(_process_image_name(hwnd)).lower() != ROBLOX_PROCESS:
        return False
    target_pid = os.environ.get("XYNCLAIM_ROBLOX_PID")
    if target_pid and target_pid.isdigit():
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value) == int(target_pid)
    target_hwnd = os.environ.get("XYNCLAIM_ROBLOX_HWND")
    if target_hwnd and target_hwnd.isdigit():
        return int(hwnd) == int(target_hwnd)
    return True


def _process_age_seconds(process_id: int) -> float | None:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, process_id)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return None
        now = wintypes.FILETIME()
        kernel32.GetSystemTimeAsFileTime(ctypes.byref(now))
    finally:
        kernel32.CloseHandle(handle)

    def ticks(filetime: wintypes.FILETIME) -> int:
        return (filetime.dwHighDateTime << 32) | filetime.dwLowDateTime

    return (ticks(now) - ticks(created)) / 10_000_000


def roblox_pids_with_visible_windows() -> set[int]:
    user32 = ctypes.windll.user32
    pids: set[int] = set()

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd: int, _lparam: int) -> bool:
        if user32.IsWindowVisible(hwnd) and os.path.basename(_process_image_name(hwnd)).lower() == ROBLOX_PROCESS:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            pids.add(int(pid.value))
        return True

    user32.EnumWindows(visit, 0)
    return pids


def stuck_roblox_pids(min_age_seconds: float = 20.0) -> list[int]:
    """Roblox processes with no visible window that are old enough to have drawn one.

    A Roblox someone is playing on (even minimized) or one that's still loading is
    left alone, so a second account on the same PC never gets closed.
    """
    result = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq RobloxPlayerBeta.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    pids = {
        int(match.group(1))
        for match in re.finditer(r'^"RobloxPlayerBeta\.exe","(\d+)"', result.stdout, re.IGNORECASE | re.MULTILINE)
    }
    windowed = roblox_pids_with_visible_windows()
    return sorted(
        pid
        for pid in pids - windowed
        if (age := _process_age_seconds(pid)) is not None and age >= min_age_seconds
    )


def find_roblox_window(target_pid: int | None = None, target_hwnd: int | None = None) -> RobloxGeometry | None:
    ensure_default_desktop()
    if target_pid is None:
        env_pid = os.environ.get("XYNCLAIM_ROBLOX_PID")
        if env_pid and env_pid.isdigit():
            target_pid = int(env_pid)
    if target_hwnd is None:
        env_hwnd = os.environ.get("XYNCLAIM_ROBLOX_HWND")
        if env_hwnd and env_hwnd.isdigit():
            target_hwnd = int(env_hwnd)

    candidates: list[RobloxGeometry] = []
    minimized: list[int] = []
    user32 = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if target_hwnd is not None and int(hwnd) != int(target_hwnd):
            return True
        if os.path.basename(_process_image_name(hwnd)).lower() != ROBLOX_PROCESS:
            return True
        if target_pid is not None:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) != int(target_pid):
                return True
        geometry = client_geometry(hwnd)
        if geometry is not None:
            candidates.append(geometry)
        elif user32.IsIconic(hwnd):
            minimized.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    if not candidates:
        # Without this a run would open DBOG a second time next to the minimized one.
        for hwnd in minimized:
            unminimize(hwnd)
        candidates = [geometry for geometry in map(client_geometry, minimized) if geometry is not None]
    if len(candidates) > 1:
        if target_pid is not None or target_hwnd is not None:
            candidates.sort(key=lambda g: g.width * g.height, reverse=True)
            return candidates[0]
        raise RuntimeError(
            "Multiple usable Roblox windows are open; close all but the DBOG client"
        )
    return candidates[0] if candidates else None


def ensure_default_desktop() -> None:
    try:
        user32 = ctypes.windll.user32
        hdesk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
        if hdesk:
            user32.SetThreadDesktop(hdesk)
    except Exception:
        pass


def focus_roblox(hwnd: int | None = None) -> bool:
    """Bring Roblox to the front. Attaching to both the current foreground thread
    and Roblox's thread allows Windows to reliably grant foreground activation."""
    ensure_default_desktop()
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if hwnd:
        unminimize(hwnd)
    geometry = client_geometry(hwnd) if hwnd else find_roblox_window()
    if geometry is None:
        return False

    hwnd = geometry.hwnd
    fore_hwnd = user32.GetForegroundWindow()
    if fore_hwnd == hwnd:
        return True

    user32.AllowSetForegroundWindow(0xFFFFFFFF)
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    fore_thread = user32.GetWindowThreadProcessId(fore_hwnd, None) if fore_hwnd else 0
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)
    this_thread = kernel32.GetCurrentThreadId()

    if fore_thread and fore_thread != this_thread:
        user32.AttachThreadInput(this_thread, fore_thread, True)
    if target_thread and target_thread != this_thread:
        user32.AttachThreadInput(this_thread, target_thread, True)
    try:
        user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU (Alt) down
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.keybd_event(0x12, 0, 2, 0)  # VK_MENU (Alt) up
        user32.SetActiveWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        if fore_thread and fore_thread != this_thread:
            user32.AttachThreadInput(this_thread, fore_thread, False)
        if target_thread and target_thread != this_thread:
            user32.AttachThreadInput(this_thread, target_thread, False)
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if user32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return user32.GetForegroundWindow() == hwnd
