from dataclasses import replace
import threading
from unittest import mock

import pytest

from fake_game import SECOND_ROBLOX, FakeGame, Slot
from xynclaim import engine
from xynclaim import app, bridge, paths, roblox_window
from xynclaim.history import read_history
from xynclaim.settings import default_settings, load_settings, save_settings
from xynclaim.bridge import XynClaimAPI


@pytest.fixture
def scheduled_api(tmp_path, engine_files, monkeypatch):
    monkeypatch.setattr(app, "UNUSED_WINDOW_SECONDS", 0)
    api = XynClaimAPI(tmp_path / "settings.json")
    save_settings(api.settings_path, replace(default_settings(), schedule_enabled=True))
    api._bind_window(mock.MagicMock())
    return api


def test_scheduled_wait_is_cancelled_when_window_closes(scheduled_api):
    api = scheduled_api

    def close_during_wait(_seconds):
        api.window_action("close")
        return True

    with mock.patch.object(app, "roblox_in_use", side_effect=[True, False]), mock.patch.object(
        api._stop_event, "wait", side_effect=close_during_wait
    ), mock.patch.object(
        api, "start_run"
    ) as start, mock.patch.object(api, "_safe_log"):
        app.scheduled_start(api)
    start.assert_not_called()
    assert api._scheduled_waiting is False


def test_scheduled_wait_can_be_stopped(scheduled_api):
    api = scheduled_api

    def stop_during_wait(_seconds):
        assert api.get_state()["running"] is True
        assert api.get_state()["status"] == "waiting"
        assert api.stop_run()["stopping"] is True
        return True

    with mock.patch.object(app, "roblox_in_use", side_effect=[True, False]), mock.patch.object(
        api._stop_event, "wait", side_effect=stop_during_wait
    ), mock.patch.object(
        api, "start_run"
    ) as start, mock.patch.object(api, "_safe_log"):
        app.scheduled_start(api)
    start.assert_not_called()
    assert api.get_state()["running"] is False


def test_scheduled_wait_timeout_is_bounded_and_closes(scheduled_api):
    api = scheduled_api
    with mock.patch.object(app, "roblox_in_use", return_value=True), mock.patch.object(
        api._stop_event, "wait", return_value=False
    ) as wait, mock.patch.object(
        api, "start_run"
    ) as start, mock.patch.object(api, "_safe_log"):
        app.scheduled_start(api)
    assert wait.call_count == 24
    assert sum(call.args[0] for call in wait.call_args_list) == 7200
    start.assert_not_called()
    api._window.destroy.assert_called_once()


def test_scheduled_busy_skip_does_not_wait(scheduled_api):
    api = scheduled_api
    save_settings(api.settings_path, replace(default_settings(), schedule_enabled=True, schedule_roblox_busy="skip"))
    with mock.patch.object(app, "roblox_in_use", return_value=True), mock.patch.object(
        api._stop_event, "wait"
    ) as wait, mock.patch.object(
        api, "start_run"
    ) as start, mock.patch.object(api, "_safe_log"):
        app.scheduled_start(api)
    wait.assert_not_called()
    start.assert_not_called()
    api._window.destroy.assert_called_once()


def test_scheduled_wait_reloads_preferences_before_starting(scheduled_api):
    api = scheduled_api

    def edit_during_wait(_seconds):
        save_settings(api.settings_path, replace(default_settings(), schedule_enabled=True,
                                                slot_count=2, slots=(2,), close_when_done=True))
        return False

    with mock.patch.object(app, "roblox_in_use", side_effect=[True, False]), mock.patch.object(
        api._stop_event, "wait", side_effect=edit_during_wait
    ), mock.patch.object(
        api, "start_run", return_value={"started": True}
    ) as start, mock.patch.object(api, "_safe_log"):
        app.scheduled_start(api)
    assert start.call_args.args[0]["slots"] == [2]
    assert start.call_args.args[0]["close_when_done"] is True


def test_scheduled_start_reports_settings_corruption(scheduled_api):
    api = scheduled_api
    api.settings_path.write_text("{broken", encoding="utf-8")
    with mock.patch.object(api, "_safe_log") as log, mock.patch.object(api, "start_run") as start:
        app.scheduled_start(api)
    start.assert_not_called()
    assert "unreadable" in log.call_args.args[0]


def test_scheduled_start_refuses_closed_window(scheduled_api):
    api = scheduled_api
    api.window_action("close")
    with mock.patch.object(app, "roblox_in_use", return_value=False), mock.patch.object(
        api, "start_run"
    ) as start, mock.patch.object(api, "_safe_log"):
        app.scheduled_start(api)
    start.assert_not_called()


def test_scheduled_start_does_not_claim_when_automatic_runs_are_off(scheduled_api):
    api = scheduled_api
    save_settings(api.settings_path, default_settings())
    with mock.patch.object(app, "roblox_in_use", return_value=False), mock.patch.object(
        api, "start_run"
    ) as start, mock.patch.object(api, "_safe_log"):
        app.scheduled_start(api)
    start.assert_not_called()


def test_schedule_disabled_during_wait_cancels_the_run(scheduled_api):
    api = scheduled_api

    def disable_during_wait(_seconds):
        save_settings(api.settings_path, default_settings())
        return False

    with mock.patch.object(app, "roblox_in_use", side_effect=[True, False]), mock.patch.object(
        api._stop_event, "wait", side_effect=disable_during_wait
    ), mock.patch.object(api, "start_run") as start, mock.patch.object(api, "_safe_log"):
        app.scheduled_start(api)
    start.assert_not_called()


@pytest.mark.parametrize("open_, windows, stuck, idle, in_use", [
    (False, set(), [], 5, False),
    (True, {101}, [], 5, True),  # you may be playing
    (True, {101}, [], 25 * 60, False),  # left open by last night's run
    (True, set(), [], 5, True),  # just starting
    (True, set(), [102], 5, False),  # a leftover without a window
    (True, {101}, [102], 5, True),
])
def test_only_a_roblox_someone_may_be_playing_holds_up_the_run(monkeypatch, open_, windows, stuck, idle, in_use):
    monkeypatch.setattr(engine.DBOGRunner, "roblox_running", lambda: open_)
    monkeypatch.setattr(roblox_window, "roblox_pids_with_visible_windows", lambda: windows)
    monkeypatch.setattr(roblox_window, "stuck_roblox_pids", lambda: stuck)
    monkeypatch.setattr(roblox_window, "seconds_since_last_input", lambda: idle)
    assert app.roblox_in_use() is in_use


@pytest.mark.parametrize("why, words", [
    ("skip", "skipped because Roblox was in use"),
    ("wait", "in use for 2 hours"),
    ("shared", "need your own server"),
])
def test_a_run_that_did_not_start_is_in_history_and_on_discord(scheduled_api, engine_files, why, words):
    api = scheduled_api
    settings = load_settings(api.settings_path)
    settings = replace(settings, access_mode="shared") if why == "shared" else replace(settings, schedule_roblox_busy=why)
    save_settings(api.settings_path, replace(settings, slots=(1, 2), webhook_enabled=True, webhook_blob="blob"))
    with mock.patch.object(app, "roblox_in_use", return_value=True), mock.patch.object(
        api._stop_event, "wait", return_value=False
    ), mock.patch.object(api, "start_run") as start, mock.patch.object(bridge, "send_webhook") as send, mock.patch.object(
        bridge, "unprotect_secret", return_value="url"
    ):
        app.scheduled_start(api)
    start.assert_not_called()
    [record] = read_history(engine_files / "history.jsonl")
    assert words in record["errors"][0] and [slot["status"] for slot in record["slots"]] == ["not_attempted"] * 2
    assert words in str(send.call_args.args[1])
    assert words in api.get_state()["report"]["problem"]


@pytest.fixture
def after_the_run(scheduled_api, monkeypatch):
    """close_when_unused with a run that has just ended, on a clock that only moves when it waits."""
    clock = [0.0]
    events = []

    def sleep(seconds):
        clock[0] += seconds
        while events and events[0][0] <= clock[0]:
            events.pop(0)[1]()

    monkeypatch.setattr(app, "UNUSED_WINDOW_SECONDS", 600)
    monkeypatch.setattr(app, "time", mock.Mock(monotonic=lambda: clock[0], sleep=sleep))
    scheduled_api._worker = threading.Thread(target=lambda: None)
    scheduled_api._worker.start()
    return scheduled_api, events, clock


def test_the_window_closes_some_time_after_an_automatic_run(after_the_run):
    api, _events, clock = after_the_run
    app.close_when_unused(api)
    api._window.destroy.assert_called_once()
    assert clock[0] == 600


@pytest.mark.parametrize("use", ["click", "another run", "already closing"])
def test_the_window_stays_if_you_used_it(after_the_run, use):
    api, events, _clock = after_the_run
    events.append((300, {
        "click": api.window_used,
        "another run": lambda: setattr(api, "_worker", mock.Mock()),
        "already closing": lambda: setattr(api, "_close_requested", True),
    }[use]))
    app.close_when_unused(api)
    api._window.destroy.assert_not_called()


def test_the_schedule_cannot_be_switched_on_with_a_friends_code(scheduled_api):
    api = scheduled_api
    config = {"enabled": True, "catch_up": True, "offset_minutes": 30, "day1": "claim", "roblox_busy": "wait"}
    save_settings(api.settings_path, replace(default_settings(), access_mode="shared"))
    with mock.patch.object(bridge.schedule, "sync_task") as sync, mock.patch.object(
        bridge.schedule, "task_present", return_value=False
    ):
        with pytest.raises(ValueError, match="your own server"):
            api.save_schedule(config)
        sync.assert_not_called()
        # It can always be switched off.
        api.save_schedule(config | {"enabled": False})
        sync.assert_called_once()


def test_giving_up_keeps_the_window_if_you_clicked_in_it(scheduled_api, engine_files):
    api = scheduled_api
    with mock.patch.object(app, "roblox_in_use", return_value=True), mock.patch.object(
        api._stop_event, "wait", side_effect=lambda _seconds: api.window_used()
    ):
        app.scheduled_start(api)
    api._window.destroy.assert_not_called()


def test_a_night_with_nothing_due_is_in_history(scheduled_api, engine_files):
    api = scheduled_api
    save_settings(api.settings_path, replace(
        load_settings(api.settings_path), slots=(1,), sequence_modes={1: "hold"}))
    with mock.patch.object(app, "roblox_in_use", return_value=False):
        app.scheduled_start(api)
    [record] = read_history(engine_files / "history.jsonl")
    assert "No selected slots are due" in record["errors"][0]
    api._window.destroy.assert_called_once()


# A night that goes wrong is in History with the reason, and its window doesn't stay behind


@pytest.fixture
def night(tmp_path, monkeypatch):
    games = []
    monkeypatch.setattr(app, "UNUSED_WINDOW_SECONDS", 0)

    def run(setup=None, **settings):
        game = FakeGame({1: Slot(streak=3)}, running=True, screen="main_menu")
        games.append(game)
        game.last_touched = -5000  # nobody has touched the PC for hours
        game.install(tmp_path)
        api = XynClaimAPI(tmp_path / "settings.json")
        api._bind_window(mock.MagicMock())
        save_settings(api.settings_path, replace(
            default_settings(), schedule_enabled=True, slots=(1,), sequence_modes={1: "always"},
            sequence_align_targets={}, webhook_enabled=True, webhook_blob="saved", **settings))
        if setup:
            setup(game, api)
        with mock.patch.object(bridge, "send_webhook") as send, mock.patch.object(bridge, "unprotect_secret"):
            app.scheduled_start(api)
        return game, api, send, read_history(paths.HISTORY_PATH)

    yield run
    for game in games:
        game.uninstall()


def test_two_roblox_windows_at_night_are_in_history(night):
    game, api, send, history = night(lambda game, _api: game.windows.update({SECOND_ROBLOX: (50, 50, 1000, 700)}))

    assert game.claims == [] and len(history) == 1 and "Roblox" in history[0]["errors"][0]
    send.assert_called_once()
    assert api.get_state()["status"] == "needs_attention"
    api._window.destroy.assert_called_once()


def test_a_damaged_claim_file_does_not_cost_the_night(night):
    game, _api, _send, history = night(
        lambda _game, api: (api.settings_path.parent / "claim_state.json").write_text('{"1": {"claimed_d'))

    assert game.claims == [(1, 4)] and history[0]["errors"] == []


def test_a_friends_code_at_night_closes_its_window(night):
    _game, api, _send, history = night(access_mode="shared")

    assert "your own server" in history[0]["errors"][0]
    api._window.destroy.assert_called_once()


def test_damaged_settings_at_night_are_in_history(tmp_path, engine_files, monkeypatch):
    monkeypatch.setattr(app, "UNUSED_WINDOW_SECONDS", 0)
    settings_path = tmp_path / "settings.json"
    settings_path.write_text("{")
    monkeypatch.setattr(app.paths, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(app.paths, "migrate_legacy_data", lambda: None)
    api = XynClaimAPI(settings_path)
    api._bind_window(mock.MagicMock())
    monkeypatch.setattr(app, "launch_webview", lambda scheduled, on_ready: on_ready(api))

    app.main(["--scheduled"])

    history = read_history(tmp_path / "history.jsonl")
    assert len(history) == 1 and "Automatic run not started" in history[0]["errors"][0]
    assert settings_path.read_text() == "{"  # it's still there for you to look at
    api._window.destroy.assert_called_once()


def test_a_run_you_started_first_is_left_alone(night):
    def busy(_game, api):
        api._worker = mock.Mock(is_alive=lambda: True)

    _game, api, _send, history = night(busy)

    assert history == [] and api._final_report is None
    api._window.destroy.assert_not_called()
