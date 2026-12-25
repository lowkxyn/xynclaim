"""Give Roblox an exact 1920x1080 picture for a run, then put its window back."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

from xynclaim import mouse_keyboard, roblox_window
from xynclaim.roblox_window import SCREEN_HEIGHT, SCREEN_WIDTH, RobloxGeometry


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


@dataclass(frozen=True)
class DisplayInfo:
    device: str
    left: int
    top: int
    width: int
    height: int
    work_left: int
    work_top: int
    work_width: int
    work_height: int
    is_primary: bool


@dataclass(frozen=True)
class WindowRestore:
    was_fullscreen: bool
    original_rect: tuple[int, int, int, int]


def monitor_info_for_window(hwnd: int) -> _MONITORINFOEXW:
    monitor = ctypes.windll.user32.MonitorFromWindow(hwnd, 2)
    info = _MONITORINFOEXW()
    info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
    if not monitor or not ctypes.windll.user32.GetMonitorInfoW(
        monitor, ctypes.byref(info)
    ):
        raise RuntimeError("Couldn't identify the display containing Roblox")
    return info


def list_displays() -> list[DisplayInfo]:
    """Return attached displays with the primary first and stable desktop order."""
    displays: list[DisplayInfo] = []
    monitor_callback = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )

    def collect(monitor: int, _dc: int, _rect: object, _data: int) -> bool:
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if ctypes.windll.user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            displays.append(
                DisplayInfo(
                    device=info.szDevice,
                    left=info.rcMonitor.left,
                    top=info.rcMonitor.top,
                    width=info.rcMonitor.right - info.rcMonitor.left,
                    height=info.rcMonitor.bottom - info.rcMonitor.top,
                    work_left=info.rcWork.left,
                    work_top=info.rcWork.top,
                    work_width=info.rcWork.right - info.rcWork.left,
                    work_height=info.rcWork.bottom - info.rcWork.top,
                    is_primary=bool(info.dwFlags & 1),
                )
            )
        return True

    callback = monitor_callback(collect)
    if not ctypes.windll.user32.EnumDisplayMonitors(None, None, callback, 0):
        raise RuntimeError("Windows couldn't enumerate attached displays")
    if not displays:
        raise RuntimeError("Windows reported no attached displays")
    return sorted(displays, key=lambda item: (not item.is_primary, item.left, item.top))


def display_for_window(hwnd: int) -> DisplayInfo:
    info = monitor_info_for_window(hwnd)
    return DisplayInfo(
        device=info.szDevice,
        left=info.rcMonitor.left,
        top=info.rcMonitor.top,
        width=info.rcMonitor.right - info.rcMonitor.left,
        height=info.rcMonitor.bottom - info.rcMonitor.top,
        work_left=info.rcWork.left,
        work_top=info.rcWork.top,
        work_width=info.rcWork.right - info.rcWork.left,
        work_height=info.rcWork.bottom - info.rcWork.top,
        is_primary=bool(info.dwFlags & 1),
    )


def resolve_run_display(hwnd: int, preference: str) -> DisplayInfo:
    if preference == "current":
        return display_for_window(hwnd)
    displays = list_displays()
    if preference == "primary":
        return next(display for display in displays if display.is_primary)
    if preference == "secondary":
        secondary = next((display for display in displays if not display.is_primary), None)
        if secondary is None:
            raise RuntimeError("Secondary display was selected, but none is attached")
        return secondary
    raise ValueError("Run display must be current, primary, or secondary")


def _window_restore_snapshot(geometry: RobloxGeometry) -> WindowRestore:
    user32 = ctypes.windll.user32
    monitor = monitor_info_for_window(geometry.hwnd)
    window_rect = wintypes.RECT()
    if not user32.GetWindowRect(geometry.hwnd, ctypes.byref(window_rect)):
        raise RuntimeError("Couldn't read the Roblox window bounds")
    monitor_width = monitor.rcMonitor.right - monitor.rcMonitor.left
    monitor_height = monitor.rcMonitor.bottom - monitor.rcMonitor.top
    return WindowRestore(
        geometry.width >= monitor_width and geometry.height >= monitor_height,
        (
            window_rect.left,
            window_rect.top,
            window_rect.right - window_rect.left,
            window_rect.bottom - window_rect.top,
        ),
    )


def _prepare_exact_fullscreen(
    geometry: RobloxGeometry,
    target_display: DisplayInfo,
    controls: mouse_keyboard.DirectInput,
    focus_guard: Callable[[], None],
) -> RobloxGeometry:
    """Move a framed client to an exact-size monitor, then enter fullscreen.

    A 1920x1080 framed window cannot fit on a 1920x1080 display because its
    title bar and borders make the outer rect larger. Fullscreen is the only
    exact-client fallback, and it is accepted only after both size and display
    are re-verified.
    """
    if (target_display.width, target_display.height) != (SCREEN_WIDTH, SCREEN_HEIGHT):
        raise RuntimeError("Fullscreen fallback requires an exact 1920x1080 display")
    focus_guard()
    user32 = ctypes.windll.user32
    window_rect = wintypes.RECT()
    if not user32.GetWindowRect(geometry.hwnd, ctypes.byref(window_rect)):
        raise RuntimeError("Couldn't read the Roblox window bounds for fullscreen")
    outer_width = window_rect.right - window_rect.left
    outer_height = window_rect.bottom - window_rect.top
    if not user32.SetWindowPos(
        geometry.hwnd,
        None,
        target_display.left,
        target_display.top,
        outer_width,
        outer_height,
        0x0004 | 0x0010,
    ):
        raise RuntimeError("Windows refused to move Roblox to the target display")
    time.sleep(0.25)
    if display_for_window(geometry.hwnd).device != target_display.device:
        raise RuntimeError("Roblox did not move to the selected display")
    controls.tap("f11", focus_guard)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        focus_guard()
        time.sleep(0.15)
        updated = roblox_window.client_geometry(geometry.hwnd)
        if (
            updated is not None
            and (updated.width, updated.height) == (SCREEN_WIDTH, SCREEN_HEIGHT)
            and display_for_window(geometry.hwnd).device == target_display.device
        ):
            return updated
    final = roblox_window.client_geometry(geometry.hwnd)
    size = f"{final.width}x{final.height}" if final else "unavailable"
    raise RuntimeError(
        f"Roblox fullscreen ended at {size} or on the wrong display"
    )


DEFAULT_FRAME_WIDTH = 16
DEFAULT_FRAME_HEIGHT = 39


def _windowed_target_bounds(
    target_display: DisplayInfo, frame_width: int, frame_height: int
) -> tuple[int, int, int, int] | None:
    work_width = target_display.work_width
    work_height = target_display.work_height
    outer_width = SCREEN_WIDTH + frame_width
    outer_height = SCREEN_HEIGHT + frame_height
    if SCREEN_WIDTH > work_width or outer_height > work_height:
        return None
    if outer_width <= work_width:
        x = target_display.work_left + (work_width - outer_width) // 2
    else:
        # Windows' side borders are invisible, so let them overhang and place the
        # 1920 px client area flush with the display's work-area left edge.
        x = target_display.work_left - frame_width // 2
    y = target_display.work_top + (work_height - outer_height) // 2
    return x, y, outer_width, outer_height


def display_fits_game(
    display: DisplayInfo,
    frame_width: int = DEFAULT_FRAME_WIDTH,
    frame_height: int = DEFAULT_FRAME_HEIGHT,
) -> bool:
    """Whether a display can hold a 1920x1080 client, either fullscreen or windowed."""
    if (display.width, display.height) == (SCREEN_WIDTH, SCREEN_HEIGHT):
        return True
    return _windowed_target_bounds(display, frame_width, frame_height) is not None


def _client_fits_display(geometry: RobloxGeometry, display: DisplayInfo) -> bool:
    if (geometry.left, geometry.top, geometry.width, geometry.height) == (
        display.left,
        display.top,
        display.width,
        display.height,
    ):
        return True
    return (
        display.work_left <= geometry.left
        and geometry.left + geometry.width <= display.work_left + display.work_width
        and display.work_top <= geometry.top
        and geometry.top + geometry.height <= display.work_top + display.work_height
    )


def _leave_roblox_fullscreen(
    geometry: RobloxGeometry,
    monitor_width: int,
    monitor_height: int,
    controls: mouse_keyboard.DirectInput,
    focus_guard: Callable[[], None],
) -> RobloxGeometry:
    for attempt in range(2):
        focus_guard()
        if not roblox_window.focus_roblox(geometry.hwnd):
            raise RuntimeError("Couldn't focus Roblox to leave fullscreen")
        controls.tap("f11", focus_guard)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            focus_guard()
            time.sleep(0.15)
            updated = roblox_window.client_geometry(geometry.hwnd)
            if updated and (updated.width < monitor_width or updated.height < monitor_height):
                time.sleep(0.5)
                return roblox_window.client_geometry(geometry.hwnd) or updated
        if attempt == 0:
            continue
    raise RuntimeError("Roblox didn't leave fullscreen after F11")


def _prepare_roblox_window_unchecked(
    geometry: RobloxGeometry,
    controls: mouse_keyboard.DirectInput,
    focus_guard: Callable[[], None],
    run_display: str = "current",
) -> tuple[RobloxGeometry, WindowRestore | None]:
    """Use XynMacro's measured-window approach to create an exact 1080p client."""
    focus_guard()
    target_display = resolve_run_display(geometry.hwnd, run_display)
    current_display = display_for_window(geometry.hwnd)
    if (
        (geometry.width, geometry.height) == (SCREEN_WIDTH, SCREEN_HEIGHT)
        and current_display.device == target_display.device
        and _client_fits_display(geometry, target_display)
    ):
        return geometry, None

    user32 = ctypes.windll.user32
    monitor = monitor_info_for_window(geometry.hwnd)
    window_rect = wintypes.RECT()
    if not user32.GetWindowRect(geometry.hwnd, ctypes.byref(window_rect)):
        raise RuntimeError("Couldn't read the Roblox window bounds")
    original_rect = (
        window_rect.left,
        window_rect.top,
        window_rect.right - window_rect.left,
        window_rect.bottom - window_rect.top,
    )
    monitor_width = monitor.rcMonitor.right - monitor.rcMonitor.left
    monitor_height = monitor.rcMonitor.bottom - monitor.rcMonitor.top
    was_fullscreen = geometry.width >= monitor_width and geometry.height >= monitor_height

    if was_fullscreen:
        geometry = _leave_roblox_fullscreen(
            geometry,
            monitor_width,
            monitor_height,
            controls,
            focus_guard,
        )

    if not user32.GetWindowRect(geometry.hwnd, ctypes.byref(window_rect)):
        raise RuntimeError("Couldn't measure the windowed Roblox frame")
    frame_width = (window_rect.right - window_rect.left) - geometry.width
    frame_height = (window_rect.bottom - window_rect.top) - geometry.height
    if frame_width < 0 or frame_height < 0:
        raise RuntimeError("Roblox reported invalid window-frame dimensions")

    bounds = _windowed_target_bounds(target_display, frame_width, frame_height)
    if (
        bounds is None
        and current_display.device != target_display.device
        and display_fits_game(target_display)
    ):
        # A window starting on a higher-DPI display can measure a thicker frame than
        # it will have after moving to target_display; try the usual frame once.
        bounds = _windowed_target_bounds(
            target_display, DEFAULT_FRAME_WIDTH, DEFAULT_FRAME_HEIGHT
        )
    if bounds is None:
        if display_fits_game(target_display, frame_width, frame_height):
            updated = _prepare_exact_fullscreen(
                geometry, target_display, controls, focus_guard
            )
            return updated, WindowRestore(was_fullscreen, original_rect)
        raise RuntimeError(
            f"The Roblox display work area ({target_display.work_width}"
            f"x{target_display.work_height}) can't fit a {SCREEN_WIDTH}x{SCREEN_HEIGHT} "
            f"client window with its title bar "
            f"(needs at least {SCREEN_WIDTH}x{SCREEN_HEIGHT + frame_height})"
        )
    x, y, outer_width, outer_height = bounds
    updated: RobloxGeometry | None = None
    for _attempt in range(3):
        focus_guard()
        if not user32.SetWindowPos(
            geometry.hwnd, None, x, y, outer_width, outer_height, 0x0004 | 0x0010
        ):
            raise RuntimeError("Windows refused to size the Roblox window")

        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            focus_guard()
            time.sleep(0.15)
            updated = roblox_window.client_geometry(geometry.hwnd)
            if (
                updated
                and (updated.width, updated.height) == (SCREEN_WIDTH, SCREEN_HEIGHT)
                and _client_fits_display(updated, target_display)
            ):
                return updated, WindowRestore(was_fullscreen, original_rect)
        if updated is None:
            break
        frame_width = outer_width - updated.width
        frame_height = outer_height - updated.height
        if frame_width < 0 or frame_height < 0:
            break
        bounds = _windowed_target_bounds(target_display, frame_width, frame_height)
        if bounds is None:
            break
        x, y, outer_width, outer_height = bounds
    final = roblox_window.client_geometry(geometry.hwnd)
    if (
        final is not None
        and (final.width, final.height) == (SCREEN_WIDTH, SCREEN_HEIGHT)
        and not _client_fits_display(final, target_display)
    ):
        raise RuntimeError(
            f"Roblox client ({final.left}, {final.top}) did not land inside the selected display"
        )
    size = f"{final.width}x{final.height}" if final else "unavailable"
    raise RuntimeError(
        f"Roblox window sizing ended at {size} instead of {SCREEN_WIDTH}x{SCREEN_HEIGHT}"
    )


def prepare_roblox_window(
    geometry: RobloxGeometry,
    controls: mouse_keyboard.DirectInput,
    focus_guard: Callable[[], None],
    run_display: str = "current",
    rollback_guard: Callable[[], None] | None = None,
) -> tuple[RobloxGeometry, WindowRestore | None]:
    """Resize Roblox, rolling back immediately if setup fails partway through."""
    restore = _window_restore_snapshot(geometry)
    try:
        return _prepare_roblox_window_unchecked(
            geometry, controls, focus_guard, run_display
        )
    except (Exception, KeyboardInterrupt) as setup_error:
        try:
            restore_roblox_window(restore, geometry, controls, rollback_guard or focus_guard)
        except Exception as restore_error:
            raise RuntimeError(
                f"Roblox window setup failed ({setup_error}); immediate rollback also "
                f"failed ({restore_error})"
            ) from setup_error
        raise


def restore_roblox_window(
    restore: WindowRestore,
    geometry: RobloxGeometry,
    controls: mouse_keyboard.DirectInput,
    focus_guard: Callable[[], None],
) -> None:
    x, y, width, height = restore.original_rect
    roblox_window.unminimize(geometry.hwnd)
    current = roblox_window.client_geometry(geometry.hwnd)
    if current is None:
        raise RuntimeError("Roblox geometry is unavailable during window restore")
    monitor = monitor_info_for_window(geometry.hwnd)
    monitor_width = monitor.rcMonitor.right - monitor.rcMonitor.left
    monitor_height = monitor.rcMonitor.bottom - monitor.rcMonitor.top
    if current.width >= monitor_width and current.height >= monitor_height:
        if (
            restore.was_fullscreen
            and (current.left, current.top, current.width, current.height) == restore.original_rect
        ):
            return
        # Move/size a framed window first; fullscreen sizing is controlled by Roblox.
        _leave_roblox_fullscreen(current, monitor_width, monitor_height, controls, focus_guard)
    if not ctypes.windll.user32.SetWindowPos(
        geometry.hwnd, None, x, y, width, height, 0x0004 | 0x0010
    ):
        raise RuntimeError("Windows refused to restore the Roblox window bounds")
    time.sleep(0.5)
    if restore.was_fullscreen:
        current = roblox_window.client_geometry(geometry.hwnd)
        monitor = monitor_info_for_window(geometry.hwnd)
        monitor_width = monitor.rcMonitor.right - monitor.rcMonitor.left
        monitor_height = monitor.rcMonitor.bottom - monitor.rcMonitor.top
        if current and current.width >= monitor_width and current.height >= monitor_height:
            if (current.left, current.top, current.width, current.height) == restore.original_rect:
                return
            raise RuntimeError("Roblox fullscreen bounds were not restored during cleanup")
        if not roblox_window.focus_roblox(geometry.hwnd):
            raise RuntimeError("Couldn't focus Roblox to restore fullscreen")
        controls.tap("f11", focus_guard)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            time.sleep(0.15)
            current = roblox_window.client_geometry(geometry.hwnd)
            if (
                current and current.width >= monitor_width and current.height >= monitor_height
                and (current.left, current.top, current.width, current.height) == restore.original_rect
            ):
                return
        raise RuntimeError("Roblox didn't return to fullscreen during cleanup")
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        current = roblox_window.client_geometry(geometry.hwnd)
        monitor = monitor_info_for_window(geometry.hwnd)
        monitor_width = monitor.rcMonitor.right - monitor.rcMonitor.left
        monitor_height = monitor.rcMonitor.bottom - monitor.rcMonitor.top
        rect = wintypes.RECT()
        if ctypes.windll.user32.GetWindowRect(geometry.hwnd, ctypes.byref(rect)):
            bounds = (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
            if (
                current is not None
                and (current.width < monitor_width or current.height < monitor_height)
                and bounds == restore.original_rect
            ):
                return
        time.sleep(0.15)
    raise RuntimeError("Roblox window mode or bounds were not restored during cleanup")
