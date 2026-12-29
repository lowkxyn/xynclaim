import json
import subprocess
import time
from types import SimpleNamespace
from unittest import mock

import pytest

from xynclaim import engine as claimer
from xynclaim import errors, menus, paths, pc_settings, roblox_window
from test_core import bare_runner

def settings_with_level(level):
    return (
        '<roblox><int name="GraphicsQualityLevel">21</int>'
        f'<token name="SavedQualityLevel">{level}</token></roblox>'
    )


@pytest.mark.parametrize(
    ("xml", "expected"),
    [(settings_with_level(10), 10), (settings_with_level(0), 0), (settings_with_level(14), None),
     (settings_with_level("x"), None), ("<roblox/>", None), ("<broken", None)],
)
def test_read_saved_quality_level(tmp_path, xml, expected):
    path = tmp_path / "GlobalBasicSettings_13.xml"
    path.write_text(xml, encoding="utf-8")

    assert pc_settings.read_saved_quality_level(path) == expected


def test_missing_settings_file_reads_as_unknown(tmp_path):
    assert pc_settings.read_saved_quality_level(tmp_path / "missing.xml") is None


def graphics_run(run_environment, level, **attrs):
    paths.ROBLOX_SETTINGS_PATH.write_text(settings_with_level(level), encoding="utf-8")
    runner = run_environment(**{"low_graphics": True, **attrs})
    runner.tap = mock.Mock()
    runner.require_focus = mock.Mock()
    runner.process_running = mock.Mock(return_value=True)
    return runner


DOWN, UP = mock.call("f10", modifier="shift", any_screen=True), mock.call("f10", any_screen=True)


def presses(runner):
    return runner.tap.call_args_list


def test_low_graphics_presses_down_to_1_then_back_to_the_players_level(run_environment, fake_clock):
    runner = graphics_run(run_environment, 7)

    report = runner.run()

    assert not report.errors
    assert presses(runner) == [DOWN] * 9 + [UP] * 6
    assert not paths.GRAPHICS_RESTORE_PATH.exists()


def test_automatic_graphics_is_left_alone(run_environment):
    runner = graphics_run(run_environment, 0)

    runner.run()

    runner.tap.assert_not_called()


def test_a_failed_restore_leaves_a_note_and_the_next_run_raises_it_back(run_environment, fake_clock):
    runner = graphics_run(run_environment, 6)
    runner.tap.side_effect = [True] * 9 + [errors.FocusLost("focus denied")]

    report = runner.run()

    assert any("Graphics restore failed" in error for error in report.errors)
    assert pc_settings.load_graphics_note() == 6

    # Roblox saved bar 1 at shutdown; the note still knows the real level, even with low graphics off.
    retry = graphics_run(run_environment, 1, low_graphics=False)
    assert not retry.run().errors
    assert presses(retry) == [DOWN] * 9 + [UP] * 5
    assert not paths.GRAPHICS_RESTORE_PATH.exists()


@pytest.mark.parametrize("pressed_down", [0, 3, 8])
def test_graphics_stopped_on_the_way_down_still_end_at_the_players_level(run_environment, fake_clock, pressed_down):
    runner = graphics_run(run_environment, 7)
    bar, stop = 7, [errors.RunStopped()]

    def tap(_key, modifier=None, any_screen=False):
        nonlocal bar
        if runner.tap.call_count > pressed_down and stop:
            raise stop.pop()
        bar = max(1, bar - 1) if modifier else min(10, bar + 1)

    runner.tap.side_effect = tap

    runner.run()

    assert bar == 7
    assert not paths.GRAPHICS_RESTORE_PATH.exists()


def test_graphics_are_raised_before_roblox_closes(run_environment, fake_clock):
    runner = graphics_run(run_environment, 3, close_when_done=True)
    order = []
    runner.restore_graphics_in_game = mock.Mock(side_effect=lambda: order.append("restore"))
    runner.close_roblox = mock.Mock(side_effect=lambda: order.append("close"))

    runner.run()

    assert order == ["restore", "close"]


def test_stuck_roblox_pids_skips_windowed_and_still_loading_processes(monkeypatch):
    tasklist = (
        '"RobloxPlayerBeta.exe","101","Console","1","500,000 K"\n'
        '"RobloxPlayerBeta.exe","202","Console","1","400,000 K"\n'
        '"RobloxPlayerBeta.exe","303","Console","1","300,000 K"\n'
    )
    monkeypatch.setattr(subprocess, "run", mock.Mock(return_value=SimpleNamespace(stdout=tasklist)))
    monkeypatch.setattr(roblox_window, "roblox_pids_with_visible_windows", lambda: {101})
    monkeypatch.setattr(roblox_window, "_process_age_seconds", {202: 90.0, 303: 4.0}.get)

    assert roblox_window.stuck_roblox_pids() == [202]


def test_ghost_recovery_closes_only_stuck_processes(run_environment, monkeypatch, fake_clock):
    runner = run_environment()
    runner.ensure_roblox_window = claimer.DBOGRunner.ensure_roblox_window.__get__(runner)
    runner.roblox_running = mock.Mock(return_value=True)
    monkeypatch.delenv("XYNCLAIM_ROBLOX_PID", raising=False)
    launch = mock.Mock()
    # No window until the fresh launch, like a ghost process that never drew one.
    monkeypatch.setattr(roblox_window, "find_roblox_window", lambda *_: runner.geometry if launch.called else None)
    monkeypatch.setattr(roblox_window, "stuck_roblox_pids", lambda: [202])
    monkeypatch.setattr(roblox_window, "launch_roblox_on_default_desktop", launch)
    kill = mock.Mock()
    monkeypatch.setattr(subprocess, "run", kill)

    assert runner.ensure_roblox_window() is False

    assert [call.args[0] for call in kill.call_args_list] == [["taskkill", "/F", "/PID", "202"]]


@pytest.mark.parametrize("already_running", [False, True])
def test_main_menu_timeout_mentions_sign_in_only_for_a_fresh_launch(already_running):
    runner = bare_runner()
    runner.wait_for = mock.Mock(side_effect=TimeoutError("main_menu"))
    runner.screenshot = mock.Mock(return_value="screen")
    runner.prepare_menu = mock.Mock(side_effect=TimeoutError("game_menu"))

    with pytest.raises(RuntimeError, match="main menu") as raised:
        runner.finish_launch(already_running)

    assert ("sign in" in str(raised.value)) is not already_running


def _already_running_runner(visible_state):
    runner = bare_runner()
    runner.screenshot = mock.Mock(return_value="screen")
    runner.detector.matches.side_effect = lambda _screen, name: (name == visible_state, 0.9)
    runner.prepare_menu = mock.Mock()
    runner.click_transition = mock.Mock()
    runner.click_until_gone = mock.Mock()
    runner.wait_for = mock.Mock(return_value=("screen", 0.9))
    runner.click = mock.Mock()
    return runner


@pytest.mark.parametrize("visible_state", ["world", "daily_rewards", "game_menu", "travel_menu", None])
def test_already_open_off_main_menu_goes_there_through_travel(visible_state):
    runner = _already_running_runner(visible_state)

    runner.finish_launch(already_running=True)

    runner.prepare_menu.assert_called_once()
    assert runner.click_transition.call_args.args[:2] == menus.MENU_TRAVEL_TAB
    assert runner.click_until_gone.call_args.args[:2] == menus.TRAVEL_MAIN_MENU
    runner.wait_for.assert_called_once()


@pytest.mark.parametrize("visible_state", ["main_menu", "slot_select"])
def test_already_open_on_a_menu_the_run_can_start_from_skips_the_menu_route(visible_state):
    runner = _already_running_runner(visible_state)

    runner.finish_launch(already_running=True)

    runner.prepare_menu.assert_not_called()
    runner.click_transition.assert_not_called()
    runner.wait_for.assert_called_once()


def test_already_open_on_a_loading_screen_falls_back_to_waiting():
    runner = _already_running_runner(None)
    runner.prepare_menu.side_effect = TimeoutError("game_menu")

    runner.finish_launch(already_running=True)

    runner.click_transition.assert_not_called()
    runner.click_until_gone.assert_not_called()
    waits = [call.args[0] for call in runner.wait_for.call_args_list]
    assert waits[0] == ("main_menu", "slot_select", "server_menu", "private_panel", "world")
    assert waits[-1] == ("main_menu", "slot_select")


def test_fresh_launch_never_presses_m():
    runner = _already_running_runner(None)
    runner.check_stopped = mock.Mock()

    with mock.patch.object(time, "sleep"), mock.patch.object(time, "monotonic", side_effect=range(0, 300, 30)):
        runner.finish_launch(already_running=False)

    runner.prepare_menu.assert_not_called()


@pytest.mark.parametrize("ask", ["program name", "how long it has run", "hold it for a run"])
def test_never_asks_for_access_to_another_programs_memory(monkeypatch, ask):
    asked_for = []

    def open_process(access, _inherit, _pid):
        asked_for.append(access)
        return 0

    monkeypatch.setattr(roblox_window.ctypes.windll.kernel32, "OpenProcess", open_process)
    monkeypatch.setattr(roblox_window, "process_id", lambda _hwnd: 4321)
    if ask == "program name":
        assert roblox_window._process_image_name(0) == ""
    elif ask == "how long it has run":
        assert roblox_window._process_age_seconds(4321) is None
    else:
        with pytest.raises(RuntimeError, match="safe handle"):
            bare_runner().attach_roblox_process(SimpleNamespace(hwnd=1))

    # Start a thread in it, change its memory, read it, write it, copy its handles.
    memory_rights = 0x0002 | 0x0008 | 0x0010 | 0x0020 | 0x0040
    assert asked_for and not any(access & memory_rights for access in asked_for)
