import ctypes
from types import SimpleNamespace
from unittest import mock

import cv2

import numpy as np

import pytest

from xynclaim import engine as claimer
from xynclaim import bridge, errors, game_screen, menus, roblox_window, window_size
from test_core import bare_runner


REAL_WINDOW_PREPARE = window_size.prepare_roblox_window


def test_diagnostic_redacts_the_new_private_code_field_without_mutating_the_capture(engine_files, monkeypatch):
    geometry = roblox_window.RobloxGeometry(123, 0, 0, 1920, 1080)
    runner = bare_runner(geometry=geometry)
    runner.require_focus = mock.Mock()
    monkeypatch.setattr(roblox_window, "client_geometry", mock.Mock(return_value=geometry))
    screen = np.full((1080, 1920, 3), 173, dtype=np.uint8)

    path = runner.save_diagnostic(screen, "join_rejected")
    redacted = cv2.imread(str(path))

    assert redacted is not None
    x, y = menus.PRIVATE_CODE_FIELD
    assert not redacted[y - 25:y + 25, x - 250:x + 250].any()
    assert not redacted[405:605, 1375:1665].any()
    assert not redacted[0:115, 0:650].any()
    assert (redacted[900:1000, 900:1000] == 173).all()
    assert (screen == 173).all()
    assert path.parent == engine_files


def test_slot_points_follow_the_two_column_six_row_grid():
    assert [claimer.DBOGRunner.slot_point(slot) for slot in range(1, 13)] == [
        (715, 330), (1200, 330), (715, 452), (1200, 452),
        (715, 574), (1200, 574), (715, 696), (1200, 696),
        (715, 818), (1200, 818), (715, 940), (1200, 940),
    ]


def test_owner_private_join_retries_join_once_without_generating_or_typing_a_code(fake_clock):
    runner = bare_runner()
    runner.open_slot_select = mock.Mock()
    runner.click_transition = mock.Mock()
    runner.click = mock.Mock()
    runner.require_focus = mock.Mock()
    runner.input = mock.Mock()
    runner.tap = mock.Mock()
    runner.wait_until_gone = mock.Mock(side_effect=[TimeoutError("Enter dropped"), None, None])
    runner.screenshot = mock.Mock(return_value="join panel")
    runner.detector.matches.side_effect = lambda _screen, name: (name == "private_panel", 0.9)

    runner.open_private_slot(2)

    assert runner.click_transition.call_args_list == [
        mock.call(*runner.slot_point(2), "server_menu", 0.8, "slot_select"),
        mock.call(*menus.DESTINATION_NORTH_EARTH, "private_panel", 8.0, "server_menu"),
    ]
    field, join = mock.call(*menus.PRIVATE_CODE_FIELD, mock.ANY), mock.call(*menus.PRIVATE_JOIN_BUTTON, mock.ANY)
    assert runner.click.call_args_list == [field, join, join]
    runner.tap.assert_not_called()
    assert runner.wait_until_gone.call_args_list == [mock.call("private_panel", 15.0)] * 2 + [mock.call("private_panel", 1.0)]
    assert fake_clock[0] == pytest.approx(0.5 + 0.4 + 0.4 + 1.0)
    runner.input.type_letter.assert_not_called()


def test_slow_destination_list_after_the_last_slot_click_is_waited_for_without_clicking():
    runner = bare_runner()
    runner.open_slot_select = mock.Mock()
    runner.click_transition = mock.Mock(side_effect=[TimeoutError("blank while loading"), None])
    runner.wait_for = mock.Mock(return_value=("destinations", 0.9))
    runner.click = mock.Mock(side_effect=errors.RunStopped("stop after destination"))

    with pytest.raises(errors.RunStopped):
        runner.open_private_slot(9)

    runner.wait_for.assert_called_once_with("server_menu", game_screen.TRANSITION_GRACE_SECONDS)
    assert runner.click_transition.call_args_list[1] == mock.call(
        *menus.DESTINATION_NORTH_EARTH, "private_panel", 8.0, "server_menu"
    )


@pytest.mark.parametrize(
    ("on_slot_select", "expected"),
    [(True, errors.SlotUnavailable), (False, errors.UnsafeGameState)],
)
def test_slot_pick_still_fails_when_the_destination_list_never_loads(on_slot_select, expected):
    runner = bare_runner()
    runner.open_slot_select = mock.Mock()
    runner.click_transition = mock.Mock(side_effect=TimeoutError("no destinations"))
    runner.wait_for = mock.Mock(side_effect=TimeoutError("still nothing"))
    runner.screenshot = mock.Mock(return_value="frame")
    runner.detector.matches.return_value = (on_slot_select, 0.9)

    with pytest.raises(expected):
        runner.open_private_slot(9)

    assert runner.click_transition.call_count == 1


def test_first_click_waits_for_a_source_menu_that_is_still_fading_in():
    runner = bare_runner()
    runner.screenshot = mock.Mock(return_value="fading slot list")
    runner.detector.matches.return_value = (False, 0.4)
    runner.wait_for_either = mock.Mock(return_value=("slot_select", "slot list", 0.9))
    runner.wait_for = mock.Mock(return_value=("destinations", 0.9))
    runner.click = mock.Mock()

    assert runner.click_transition(715, 330, "server_menu", 0.8, "slot_select") == ("destinations", 0.9)

    runner.wait_for_either.assert_called_once_with("server_menu", "slot_select", game_screen.SOURCE_SETTLE_SECONDS)
    runner.click.assert_called_once_with(715, 330, mock.ANY)


def test_flash_after_the_preview_click_waits_for_the_slot_list_and_clicks_again(fake_clock):
    runner = bare_runner()
    frames = iter(["slot list", "flash", "flash", "slot list", "destinations"])
    runner.screenshot = mock.Mock(side_effect=lambda: next(frames))
    runner.detector.matches.side_effect = lambda frame, name: (
        (frame, name) in {("slot list", "slot_select"), ("destinations", "server_menu")}, 0.9
    )
    runner.wait_for = mock.Mock(side_effect=[TimeoutError("preview only"), ("destinations", 0.9)])
    runner.click = mock.Mock()
    runner.log = mock.Mock()

    assert runner.click_transition(715, 330, "server_menu", 0.8, "slot_select") == ("destinations", 0.9)

    assert runner.click.call_count == 2


def test_wait_for_either_returns_whichever_screen_appears_first(fake_clock):
    runner = bare_runner()
    frames = iter(["blank", "destinations"])
    runner.screenshot = mock.Mock(side_effect=lambda: next(frames))
    runner.detector.matches.side_effect = lambda frame, name: (frame == "destinations" and name == "server_menu", 0.9)

    assert runner.wait_for_either("slot_select", "server_menu", 2.0) == ("server_menu", "destinations", 0.9)


def test_wait_for_either_gives_up_without_a_frame(fake_clock):
    runner = bare_runner()
    runner.screenshot = mock.Mock(return_value="blank")
    runner.detector.matches.return_value = (False, 0.1)

    assert runner.wait_for_either("slot_select", "server_menu", 2.0) == (None, None, 0.0)


def test_first_click_is_still_refused_when_the_source_never_appears():
    runner = bare_runner()
    runner.screenshot = mock.Mock(return_value="unknown")
    runner.detector.matches.return_value = (False, 0.1)
    runner.wait_for_either = mock.Mock(return_value=(None, None, 0.0))
    runner.click = mock.Mock()

    with pytest.raises(errors.UnsafeGameState, match="before click 1"):
        runner.click_transition(715, 330, "server_menu", 0.8, "slot_select")

    runner.click.assert_not_called()


def test_daily_settling_gives_up_on_a_vanished_panel(fake_clock):
    runner = bare_runner()
    runner.detect_claim_day = mock.Mock(side_effect=lambda frame: 5 if frame == "daily" else 1)
    runner.read_streak = mock.Mock(return_value=None)
    runner.screenshot = mock.Mock(return_value="blank")
    runner.detector.matches.side_effect = lambda frame, _anchor: (frame == "daily", 0.9)

    with pytest.raises(TimeoutError, match="did not settle"):
        runner.settled_daily_screen("daily")


def test_daily_settling_never_accepts_an_unstable_timeout(fake_clock):
    runner = bare_runner()
    runner.detect_claim_day = mock.Mock(side_effect=lambda _frame: 1 + runner.detect_claim_day.call_count % 2)
    runner.read_streak = mock.Mock(return_value=None)
    runner.screenshot = mock.Mock(return_value="daily")
    runner.detector.matches.return_value = (True, 0.9)

    with pytest.raises(TimeoutError, match="settle"):
        runner.settled_daily_screen("daily")


def test_load_game_retry_polls_unknown_frames_without_clicking(fake_clock):
    runner = bare_runner()
    runner.screenshot = mock.Mock(side_effect=["main", "unknown", "unknown", "slots"])
    runner.click = mock.Mock()
    runner.detector.matches.side_effect = lambda frame, anchor: (
        (frame, anchor) in {("main", "main_menu"), ("slots", "slot_select")}, 0.9,
    )

    def wait(*_args):
        fake_clock[0] += 6
        raise TimeoutError("transition pending")

    runner.wait_for = mock.Mock(side_effect=wait)
    runner.open_slot_select()

    runner.click.assert_called_once_with(*menus.PLAY_BUTTON, mock.ANY)


def test_settled_daily_screen_skips_unreadable_fade_in_frames(fake_clock):
    runner = bare_runner()
    runner.detector.matches.return_value = (True, 0.9)
    runner.detect_claim_day = mock.Mock(side_effect=[
        errors.UnsafeGameState("fading"), errors.UnsafeGameState("fading"), 2, 2, 2, 2,
    ])
    runner.read_streak = mock.Mock(return_value=1)
    runner.screenshot = mock.Mock(side_effect=["fade2", "readable1", "readable2", "readable3", "settled"])
    runner.click = mock.Mock()

    assert runner.settled_daily_screen("fade1") == "settled"

    assert runner.detect_claim_day.call_args_list == [
        mock.call(frame) for frame in ("fade1", "fade2", "readable1", "readable2", "readable3", "settled")
    ]
    assert fake_clock[0] >= 1.0
    runner.click.assert_not_called()


def test_daily_settling_times_out_when_every_frame_is_unreadable(fake_clock):
    runner = bare_runner()
    runner.detector.matches.return_value = (True, 0.9)
    runner.detect_claim_day = mock.Mock(side_effect=errors.UnsafeGameState("unreadable"))
    runner.screenshot = mock.Mock(return_value="fade")
    runner.click = mock.Mock()

    with pytest.raises(TimeoutError, match="settle"):
        runner.settled_daily_screen("fade")

    runner.click.assert_not_called()


def test_return_to_main_menu_closes_daily_before_opening_travel():
    runner = bare_runner()
    runner.screenshot = mock.Mock(side_effect=["daily", "world"])
    runner.detector.matches.side_effect = lambda frame, name: ((frame, name) == ("daily", "daily_rewards"), 0.9)
    calls = mock.Mock()
    for method in ("click_until_gone", "tap", "wait_for", "click_transition", "wait_for_main_menu"):
        setattr(runner, method, getattr(calls, method))

    runner.return_to_main_menu()

    assert calls.mock_calls == [
        mock.call.click_until_gone(*menus.DAILY_BACK_BUTTON, "daily_rewards", 5.0),
        mock.call.tap("m"),
        mock.call.wait_for("game_menu", 5.0),
        mock.call.click_transition(*menus.MENU_TRAVEL_TAB, "travel_menu", 5.0, "game_menu"),
        mock.call.click_until_gone(*menus.TRAVEL_MAIN_MENU, "travel_menu", 8.0),
        mock.call.wait_for_main_menu(menus.MAIN_MENU_TIMEOUT),
    ]


def test_prepare_menu_does_not_close_an_already_open_menu():
    runner = bare_runner()
    runner.screenshot = mock.Mock(return_value="menu")
    runner.detector.matches.side_effect = lambda _frame, name: (name == "game_menu", 0.9)
    runner.click_until_gone = mock.Mock()
    runner.tap = mock.Mock()
    runner.wait_for = mock.Mock()

    runner.prepare_menu()

    runner.click_until_gone.assert_not_called()
    runner.tap.assert_not_called()
    runner.wait_for.assert_called_once_with("game_menu", 5.0)


def test_originally_windowed_client_exits_fullscreen_before_restoring_bounds(run_environment, monkeypatch, fake_clock):
    runner = run_environment()
    fullscreen = runner.geometry
    windowed = roblox_window.RobloxGeometry(100, 108, 130, 1600, 900)
    current = [fullscreen]
    monitor = SimpleNamespace(rcMonitor=SimpleNamespace(left=0, top=0, right=1920, bottom=1080))
    monkeypatch.setattr(window_size, "monitor_info_for_window", mock.Mock(return_value=monitor))
    monkeypatch.setattr(roblox_window, "client_geometry", lambda _hwnd: current[0])
    controls = mock.Mock()
    controls.tap.side_effect = lambda *_args: current.__setitem__(0, windowed)
    user32 = ctypes.windll.user32
    user32.SetWindowPos.return_value = True

    def bounds(_hwnd, pointer):
        rect = pointer._obj
        rect.left, rect.top, rect.right, rect.bottom = 100, 100, 1716, 1038
        return True

    user32.GetWindowRect.side_effect = bounds
    restore = window_size.WindowRestore(False, (100, 100, 1616, 938))
    window_size.restore_roblox_window(restore, fullscreen, controls, runner.require_focus)

    controls.tap.assert_called_once_with("f11", runner.require_focus)
    user32.SetWindowPos.assert_called_once_with(100, None, 100, 100, 1616, 938, 0x0004 | 0x0010)


def test_already_restored_fullscreen_client_needs_no_toggle(run_environment, monkeypatch):
    runner = run_environment()
    monitor = SimpleNamespace(rcMonitor=SimpleNamespace(left=0, top=0, right=1920, bottom=1080))
    monkeypatch.setattr(window_size, "monitor_info_for_window", mock.Mock(return_value=monitor))
    monkeypatch.setattr(roblox_window, "client_geometry", mock.Mock(return_value=runner.geometry))
    controls = mock.Mock()

    window_size.restore_roblox_window(
        window_size.WindowRestore(True, (0, 0, 1920, 1080)), runner.geometry, controls, runner.require_focus,
    )

    controls.tap.assert_not_called()
    ctypes.windll.user32.SetWindowPos.assert_not_called()


def test_fullscreen_restore_moves_back_to_the_original_monitor(run_environment, monkeypatch, fake_clock):
    runner = run_environment()
    current = [roblox_window.RobloxGeometry(100, 2560, 0, 1920, 1080)]
    controls = mock.Mock()

    def monitor_info(_hwnd):
        left, width, height = (2560, 1920, 1080) if current[0].left >= 2560 else (0, 2560, 1440)
        return SimpleNamespace(rcMonitor=SimpleNamespace(left=left, top=0, right=left + width, bottom=height))

    def toggle(*_args):
        monitor = monitor_info(100).rcMonitor
        if current[0].width == monitor.right - monitor.left:
            current[0] = roblox_window.RobloxGeometry(100, monitor.left + 8, 30, 1600, 900)
        else:
            current[0] = roblox_window.RobloxGeometry(100, monitor.left, 0, monitor.right - monitor.left, monitor.bottom)

    def set_bounds(_hwnd, _after, x, y, width, height, _flags):
        current[0] = roblox_window.RobloxGeometry(100, x + 8, y + 30, width - 16, height - 38)
        return True

    monkeypatch.setattr(window_size, "monitor_info_for_window", monitor_info)
    monkeypatch.setattr(roblox_window, "client_geometry", lambda _hwnd: current[0])
    ctypes.windll.user32.SetWindowPos.side_effect = set_bounds
    controls.tap.side_effect = toggle

    window_size.restore_roblox_window(
        window_size.WindowRestore(True, (0, 0, 2560, 1440)), current[0], controls, runner.require_focus,
    )

    assert current[0] == roblox_window.RobloxGeometry(100, 0, 0, 2560, 1440)
    assert controls.tap.call_count == 2


def test_cancelled_window_setup_uses_a_focus_only_rollback_guard(run_environment, monkeypatch):
    runner = run_environment()
    restore = window_size.WindowRestore(False, (100, 100, 1616, 938))
    monkeypatch.setattr(window_size, "_window_restore_snapshot", mock.Mock(return_value=restore))
    rollback = mock.Mock()
    monkeypatch.setattr(window_size, "restore_roblox_window", rollback)
    normal_guard = mock.Mock(side_effect=errors.RunStopped())
    cleanup_guard = mock.Mock()

    with pytest.raises(errors.RunStopped):
        REAL_WINDOW_PREPARE(runner.geometry, runner.input, normal_guard, rollback_guard=cleanup_guard)

    rollback.assert_called_once_with(restore, runner.geometry, runner.input, cleanup_guard)


def test_ctrl_c_during_window_setup_still_rolls_back(run_environment, monkeypatch):
    runner = run_environment()
    restore = window_size.WindowRestore(False, (100, 100, 1616, 938))
    monkeypatch.setattr(window_size, "_window_restore_snapshot", mock.Mock(return_value=restore))
    monkeypatch.setattr(window_size, "_prepare_roblox_window_unchecked", mock.Mock(side_effect=KeyboardInterrupt()))
    rollback = mock.Mock()
    monkeypatch.setattr(window_size, "restore_roblox_window", rollback)
    cleanup_guard = mock.Mock()

    with pytest.raises(KeyboardInterrupt):
        REAL_WINDOW_PREPARE(runner.geometry, runner.input, mock.Mock(), rollback_guard=cleanup_guard)

    rollback.assert_called_once_with(restore, runner.geometry, runner.input, cleanup_guard)


def _display(
    device: str,
    left: int,
    top: int,
    width: int,
    height: int,
    *,
    taskbar: int = 48,
    taskbar_edge: str = "bottom",
    primary: bool = True,
) -> window_size.DisplayInfo:
    work_left, work_top, work_width, work_height = left, top, width, height
    if taskbar_edge == "bottom":
        work_height -= taskbar
    elif taskbar_edge == "top":
        work_top += taskbar
        work_height -= taskbar
    elif taskbar_edge == "left":
        work_left += taskbar
        work_width -= taskbar
    elif taskbar_edge == "right":
        work_width -= taskbar
    return window_size.DisplayInfo(
        device, left, top, width, height, work_left, work_top, work_width, work_height, primary
    )


def _install_fake_desktop(
    monkeypatch,
    displays: list[window_size.DisplayInfo],
    initial_rect: tuple[int, int, int, int],
    *,
    frames: tuple[int, int] | dict[str, tuple[int, int]] = (16, 39),
    fullscreen: bool = False,
    on_move=None,
):
    state = {"rect": initial_rect, "fullscreen": fullscreen}

    def monitor_from_window(_hwnd, _flags):
        wx, wy, ww, wh = state["rect"]
        best_index, best_area = 0, -1
        for index, display in enumerate(displays):
            overlap_x = max(0, min(wx + ww, display.left + display.width) - max(wx, display.left))
            overlap_y = max(0, min(wy + wh, display.top + display.height) - max(wy, display.top))
            area = overlap_x * overlap_y
            if area > best_area:
                best_index, best_area = index, area
        return best_index + 1

    def get_monitor_info(monitor, pointer):
        display = displays[monitor - 1]
        info = pointer._obj
        info.rcMonitor.left = display.left
        info.rcMonitor.top = display.top
        info.rcMonitor.right = display.left + display.width
        info.rcMonitor.bottom = display.top + display.height
        info.rcWork.left = display.work_left
        info.rcWork.top = display.work_top
        info.rcWork.right = display.work_left + display.work_width
        info.rcWork.bottom = display.work_top + display.work_height
        info.dwFlags = 1 if display.is_primary else 0
        info.szDevice = display.device
        return 1

    def enum_display_monitors(_dc, _clip, callback, data):
        for index in range(len(displays)):
            callback(index + 1, 0, None, data)
        return 1

    def client_rect():
        left, top, width, height = state["rect"]
        if state["fullscreen"]:
            return left, top, width, height
        display = displays[monitor_from_window(100, 2) - 1]
        frame_w, frame_h = frames[display.device] if isinstance(frames, dict) else frames
        return left + frame_w // 2, top + frame_h - frame_w // 2, width - frame_w, height - frame_h

    def get_window_rect(_hwnd, pointer):
        left, top, width, height = state["rect"]
        rect = pointer._obj
        rect.left, rect.top, rect.right, rect.bottom = left, top, left + width, top + height
        return 1

    def get_client_rect(_hwnd, pointer):
        _left, _top, width, height = client_rect()
        rect = pointer._obj
        rect.left, rect.top, rect.right, rect.bottom = 0, 0, width, height
        return 1

    def client_to_screen(_hwnd, pointer):
        left, top, _width, _height = client_rect()
        point = pointer._obj
        point.x += left
        point.y += top
        return 1

    def set_window_pos(_hwnd, _after, x, y, width, height, _flags):
        if on_move is not None:
            on_move(state, (x, y, width, height))
        else:
            state["rect"] = (x, y, width, height)
        return 1

    user32 = mock.Mock()
    user32.MonitorFromWindow.side_effect = monitor_from_window
    user32.GetMonitorInfoW.side_effect = get_monitor_info
    user32.EnumDisplayMonitors.side_effect = enum_display_monitors
    user32.GetWindowRect.side_effect = get_window_rect
    user32.GetClientRect.side_effect = get_client_rect
    user32.ClientToScreen.side_effect = client_to_screen
    user32.SetWindowPos.side_effect = set_window_pos
    user32.IsIconic.return_value = 0
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32, kernel32=mock.Mock()))
    monkeypatch.setattr(roblox_window, "focus_roblox", mock.Mock(return_value=True))
    return user32, state


def _display_setup_check(tmp_path, monkeypatch, displays):
    monkeypatch.setattr(window_size, "list_displays", lambda: displays)
    checks = bridge.XynClaimAPI(tmp_path / "settings.json").setup_checks()
    return next(check for check in checks if check["id"] == "display")


NO_DISPLAY_DETAIL = (
    "No display has room for a 1920x1080 game window with its title bar. "
    "Use 1920x1080, 1920x1200 or anything larger"
)


def test_1920x1200_with_48px_taskbar_places_client_at_display_left_edge(
    tmp_path, monkeypatch, fake_clock
):
    display = _display("DISPLAY1", 0, 0, 1920, 1200, taskbar=48)
    assert window_size.display_fits_game(display)
    assert _display_setup_check(tmp_path, monkeypatch, [display])["state"] == "ok"

    user32, _state = _install_fake_desktop(monkeypatch, [display], (100, 80, 1296, 759))
    geometry = roblox_window.client_geometry(100)
    updated, restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "current"
    )

    user32.SetWindowPos.assert_called_once_with(100, None, -8, 16, 1936, 1119, 0x0004 | 0x0010)
    assert updated == roblox_window.RobloxGeometry(100, 0, 47, 1920, 1080)
    assert updated.left == display.left
    assert restore == window_size.WindowRestore(False, (100, 80, 1296, 759))


def test_1920x1200_second_screen_at_x_2560_places_client_at_display_left_edge(
    monkeypatch, fake_clock
):
    primary = _display("DISPLAY1", 0, 0, 2560, 1440, taskbar=48, primary=True)
    secondary = _display("DISPLAY2", 2560, 0, 1920, 1200, taskbar=48, primary=False)
    user32, _state = _install_fake_desktop(
        monkeypatch, [primary, secondary], (100, 80, 1296, 759)
    )
    geometry = roblox_window.client_geometry(100)
    updated, restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "secondary"
    )

    user32.SetWindowPos.assert_called_once_with(100, None, 2552, 16, 1936, 1119, 0x0004 | 0x0010)
    assert updated == roblox_window.RobloxGeometry(100, 2560, 47, 1920, 1080)
    assert window_size.display_for_window(100) == secondary
    assert restore == window_size.WindowRestore(False, (100, 80, 1296, 759))


def test_1920x1200_second_screen_at_negative_x_works(monkeypatch, fake_clock):
    primary = _display("DISPLAY1", 0, 0, 2560, 1440, taskbar=48, primary=True)
    secondary = _display("DISPLAY2", -1920, 120, 1920, 1200, taskbar=48, primary=False)
    user32, _state = _install_fake_desktop(
        monkeypatch, [primary, secondary], (100, 80, 1296, 759)
    )
    geometry = roblox_window.client_geometry(100)
    updated, _restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "secondary"
    )

    user32.SetWindowPos.assert_called_once_with(100, None, -1928, 136, 1936, 1119, 0x0004 | 0x0010)
    assert updated == roblox_window.RobloxGeometry(100, -1920, 167, 1920, 1080)


def test_1920x1200_with_top_taskbar_places_window_below_taskbar(monkeypatch, fake_clock):
    display = _display("DISPLAY1", 0, 0, 1920, 1200, taskbar=48, taskbar_edge="top")
    user32, _state = _install_fake_desktop(monkeypatch, [display], (100, 80, 1296, 759))
    geometry = roblox_window.client_geometry(100)
    updated, _restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "current"
    )

    user32.SetWindowPos.assert_called_once_with(100, None, -8, 64, 1936, 1119, 0x0004 | 0x0010)
    assert updated == roblox_window.RobloxGeometry(100, 0, 95, 1920, 1080)


def test_2560x1440_is_placed_exactly_as_before(monkeypatch, fake_clock):
    display = _display("DISPLAY1", 0, 0, 2560, 1440, taskbar=48)
    user32, _state = _install_fake_desktop(monkeypatch, [display], (100, 80, 1296, 759))
    geometry = roblox_window.client_geometry(100)
    updated, _restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "current"
    )

    user32.SetWindowPos.assert_called_once_with(100, None, 312, 136, 1936, 1119, 0x0004 | 0x0010)
    assert updated == roblox_window.RobloxGeometry(100, 320, 167, 1920, 1080)


@pytest.mark.parametrize("taskbar", [48, 0])
def test_2560x1080_is_refused_and_setup_checks_reports_bad(
    taskbar, tmp_path, monkeypatch, fake_clock
):
    display = _display("DISPLAY1", 0, 0, 2560, 1080, taskbar=taskbar)
    assert not window_size.display_fits_game(display)
    check = _display_setup_check(tmp_path, monkeypatch, [display])
    assert check["state"] == "bad"
    assert check["detail"] == NO_DISPLAY_DETAIL

    user32, _state = _install_fake_desktop(monkeypatch, [display], (100, 80, 1296, 759))
    geometry = roblox_window.client_geometry(100)
    with pytest.raises(RuntimeError, match="title bar"):
        window_size._prepare_roblox_window_unchecked(geometry, mock.Mock(), mock.Mock(), "current")

    user32.SetWindowPos.assert_not_called()


def test_1920x1080_setup_checks_ok_and_keeps_exact_fullscreen_path(
    tmp_path, monkeypatch, fake_clock
):
    display = _display("DISPLAY1", 0, 0, 1920, 1080, taskbar=48)
    assert window_size.display_fits_game(display)
    assert _display_setup_check(tmp_path, monkeypatch, [display])["state"] == "ok"

    _user32, state = _install_fake_desktop(monkeypatch, [display], (100, 80, 1296, 759))
    controls = mock.Mock()

    def enter_fullscreen(key, _guard):
        assert key == "f11"
        state["fullscreen"] = True
        state["rect"] = (0, 0, 1920, 1080)

    controls.tap.side_effect = enter_fullscreen
    geometry = roblox_window.client_geometry(100)
    updated, restore = window_size._prepare_roblox_window_unchecked(
        geometry, controls, mock.Mock(), "current"
    )

    assert updated == roblox_window.RobloxGeometry(100, 0, 0, 1920, 1080)
    assert restore == window_size.WindowRestore(False, (100, 80, 1296, 759))
    controls.tap.assert_called_once_with("f11", mock.ANY)


def test_1920x1200_with_double_height_taskbar_is_refused(tmp_path, monkeypatch, fake_clock):
    display = _display("DISPLAY1", 0, 0, 1920, 1200, taskbar=96)
    assert not window_size.display_fits_game(display)
    check = _display_setup_check(tmp_path, monkeypatch, [display])
    assert check["state"] == "bad"
    assert check["detail"] == NO_DISPLAY_DETAIL

    user32, _state = _install_fake_desktop(monkeypatch, [display], (100, 80, 1296, 759))
    geometry = roblox_window.client_geometry(100)
    with pytest.raises(RuntimeError, match="1920x1104"):
        window_size._prepare_roblox_window_unchecked(geometry, mock.Mock(), mock.Mock(), "current")

    user32.SetWindowPos.assert_not_called()


def test_1920x1200_with_vertical_side_taskbar_is_refused(tmp_path, monkeypatch, fake_clock):
    display = _display("DISPLAY1", 0, 0, 1920, 1200, taskbar=60, taskbar_edge="left")
    assert not window_size.display_fits_game(display)
    assert _display_setup_check(tmp_path, monkeypatch, [display])["state"] == "bad"

    user32, _state = _install_fake_desktop(monkeypatch, [display], (100, 80, 1296, 759))
    geometry = roblox_window.client_geometry(100)
    with pytest.raises(RuntimeError, match="1860x1200"):
        window_size._prepare_roblox_window_unchecked(geometry, mock.Mock(), mock.Mock(), "current")

    user32.SetWindowPos.assert_not_called()


def test_1920x1100_without_taskbar_is_refused(tmp_path, monkeypatch, fake_clock):
    display = _display("DISPLAY1", 0, 0, 1920, 1100, taskbar=0)
    assert not window_size.display_fits_game(display)
    assert _display_setup_check(tmp_path, monkeypatch, [display])["state"] == "bad"

    user32, _state = _install_fake_desktop(monkeypatch, [display], (100, 80, 1296, 759))
    geometry = roblox_window.client_geometry(100)
    with pytest.raises(RuntimeError, match="1920x1100"):
        window_size._prepare_roblox_window_unchecked(geometry, mock.Mock(), mock.Mock(), "current")

    user32.SetWindowPos.assert_not_called()


def test_setup_checks_multi_monitor_accepts_when_any_display_fits(tmp_path, monkeypatch):
    ultrawide = _display("DISPLAY1", 0, 0, 2560, 1080, taskbar=48, primary=True)
    tall = _display("DISPLAY2", 2560, 0, 1920, 1200, taskbar=48, primary=False)
    small = _display("DISPLAY2", 2560, 0, 1600, 900, taskbar=48, primary=False)

    assert _display_setup_check(tmp_path, monkeypatch, [ultrawide, tall])["state"] == "ok"
    bad = _display_setup_check(tmp_path, monkeypatch, [ultrawide, small])
    assert bad["state"] == "bad"
    assert bad["detail"] == NO_DISPLAY_DETAIL


def test_1920x1200_retry_realigns_after_cross_monitor_dpi_frame_change(monkeypatch, fake_clock):
    primary = _display("DISPLAY1", 0, 0, 2560, 1440, taskbar=48, primary=True)
    secondary = _display("DISPLAY2", 2560, 0, 1920, 1200, taskbar=60, primary=False)
    frames = {"DISPLAY1": (16, 39), "DISPLAY2": (20, 47)}
    user32, _state = _install_fake_desktop(
        monkeypatch, [primary, secondary], (100, 80, 1296, 759), frames=frames
    )
    geometry = roblox_window.client_geometry(100)
    updated, _restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "secondary"
    )

    assert user32.SetWindowPos.call_args_list == [
        mock.call(100, None, 2552, 10, 1936, 1119, 0x0004 | 0x0010),
        mock.call(100, None, 2550, 6, 1940, 1127, 0x0004 | 0x0010),
    ]
    assert updated == roblox_window.RobloxGeometry(100, 2560, 43, 1920, 1080)


def test_high_dpi_primary_moves_to_100pct_1920x1200_secondary(monkeypatch, fake_clock):
    primary = _display("DISPLAY1", 0, 0, 3840, 2160, taskbar=96, primary=True)
    secondary = _display("DISPLAY2", 3840, 0, 1920, 1200, taskbar=48, primary=False)
    frames = {"DISPLAY1": (32, 78), "DISPLAY2": (16, 39)}
    user32, _state = _install_fake_desktop(
        monkeypatch, [primary, secondary], (100, 80, 1312, 798), frames=frames
    )
    geometry = roblox_window.client_geometry(100)
    updated, _restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "secondary"
    )

    user32.SetWindowPos.assert_called_once_with(100, None, 3832, 16, 1936, 1119, 0x0004 | 0x0010)
    assert updated == roblox_window.RobloxGeometry(100, 3840, 47, 1920, 1080)


def test_late_move_of_already_1080p_window_waits_for_target_1920x1200_display(
    monkeypatch, fake_clock
):
    primary = _display("DISPLAY1", 0, 0, 2560, 1440, taskbar=48, primary=True)
    secondary = _display("DISPLAY2", 2560, 0, 1920, 1200, taskbar=48, primary=False)
    pending = []
    polls_after_move = [0]

    user32, state = _install_fake_desktop(
        monkeypatch,
        [primary, secondary],
        (312, 136, 1936, 1119),
        on_move=lambda _state, rect: pending.append(rect),
    )
    original_get_client = user32.GetClientRect.side_effect

    def delayed_client_rect(hwnd, pointer):
        if pending:
            polls_after_move[0] += 1
            if polls_after_move[0] >= 2:
                state["rect"] = pending.pop()
        return original_get_client(hwnd, pointer)

    user32.GetClientRect.side_effect = delayed_client_rect
    geometry = roblox_window.client_geometry(100)
    updated, _restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "secondary"
    )

    assert polls_after_move[0] == 2
    assert updated == roblox_window.RobloxGeometry(100, 2560, 47, 1920, 1080)


def test_fullscreen_1920x1200_exits_fullscreen_and_places_overhanging_window(
    monkeypatch, fake_clock
):
    display = _display("DISPLAY1", 0, 0, 1920, 1200, taskbar=48)
    _user32, state = _install_fake_desktop(
        monkeypatch, [display], (0, 0, 1920, 1200), fullscreen=True
    )
    controls = mock.Mock()

    def leave_fullscreen(key, _guard):
        assert key == "f11"
        state["fullscreen"] = False
        state["rect"] = (100, 80, 1296, 759)

    controls.tap.side_effect = leave_fullscreen
    geometry = roblox_window.client_geometry(100)
    updated, restore = window_size._prepare_roblox_window_unchecked(
        geometry, controls, mock.Mock(), "current"
    )

    controls.tap.assert_called_once_with("f11", mock.ANY)
    assert updated == roblox_window.RobloxGeometry(100, 0, 47, 1920, 1080)
    assert restore == window_size.WindowRestore(True, (0, 0, 1920, 1200))


def test_restart_reuses_already_placed_overhanging_1920x1200_window(monkeypatch, fake_clock):
    display = _display("DISPLAY1", 0, 0, 1920, 1200, taskbar=48)
    user32, _state = _install_fake_desktop(monkeypatch, [display], (-8, 16, 1936, 1119))
    geometry = roblox_window.client_geometry(100)
    updated, restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "current"
    )

    assert updated == geometry
    assert restore is None
    user32.SetWindowPos.assert_not_called()


def test_restart_repositions_1920x1080_window_dragged_off_1920x1200_edge(monkeypatch, fake_clock):
    display = _display("DISPLAY1", 0, 0, 1920, 1200, taskbar=48)
    user32, _state = _install_fake_desktop(monkeypatch, [display], (92, 16, 1936, 1119))
    geometry = roblox_window.client_geometry(100)
    updated, restore = window_size._prepare_roblox_window_unchecked(
        geometry, mock.Mock(), mock.Mock(), "current"
    )

    user32.SetWindowPos.assert_called_once_with(100, None, -8, 16, 1936, 1119, 0x0004 | 0x0010)
    assert updated == roblox_window.RobloxGeometry(100, 0, 47, 1920, 1080)
    assert restore == window_size.WindowRestore(False, (92, 16, 1936, 1119))


def test_restore_from_overhanging_1920x1200_window_does_not_toggle_fullscreen(
    monkeypatch, fake_clock
):
    display = _display("DISPLAY1", 0, 0, 1920, 1200, taskbar=48)
    _user32, state = _install_fake_desktop(monkeypatch, [display], (-8, 16, 1936, 1119))
    geometry = roblox_window.client_geometry(100)
    controls = mock.Mock()
    window_size.restore_roblox_window(
        window_size.WindowRestore(False, (100, 80, 1296, 759)), geometry, controls, mock.Mock()
    )

    controls.tap.assert_not_called()
    assert state["rect"] == (100, 80, 1296, 759)
