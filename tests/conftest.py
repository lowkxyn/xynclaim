import atexit
import ctypes
import json
import os
import shutil
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import mock

import pytest

# The app works out its folders when it's imported, so this has to come first. A test can leave a
# background thread behind, and that would otherwise write to the real log after the test is over.
TEST_APP_DATA = tempfile.mkdtemp(prefix="xynclaim-tests-")
os.environ["LOCALAPPDATA"] = TEST_APP_DATA
atexit.register(shutil.rmtree, TEST_APP_DATA, ignore_errors=True)

from fake_game import FakeGame
from test_core import bare_runner
from xynclaim import bridge, engine, paths, pc_settings, reports, roblox_window, vision, window_size


@pytest.fixture
def fake_clock(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return clock


@pytest.fixture
def engine_files(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "REPORT_DIR", tmp_path)
    monkeypatch.setattr(paths, "HISTORY_PATH", tmp_path / "history.jsonl")
    monkeypatch.setattr(paths, "HISTORY_LOCK_PATH", tmp_path / ".history.lock")
    monkeypatch.setattr(paths, "CLAIM_STATE_PATH", tmp_path / "claim_state.json")
    monkeypatch.setattr(paths, "STATE_LOCK_PATH", tmp_path / ".claim_state.lock")
    monkeypatch.setattr(paths, "LIVE_LOG_PATH", tmp_path / "live_run.log")
    return tmp_path


@pytest.fixture
def run_environment(monkeypatch, engine_files):
    geometry = roblox_window.RobloxGeometry(100, 0, 0, 1920, 1080)
    winapi = SimpleNamespace(user32=mock.Mock(), kernel32=mock.Mock())
    winapi.user32.GetForegroundWindow.return_value = geometry.hwnd
    monkeypatch.setattr(ctypes, "windll", winapi)
    monkeypatch.setattr(roblox_window, "ensure_default_desktop", mock.Mock())
    monkeypatch.setattr(roblox_window, "pc_is_locked", lambda: False)
    monkeypatch.setattr(pc_settings, "keep_display_awake", mock.Mock())
    monkeypatch.setattr(pc_settings, "release_display_awake", mock.Mock())
    monkeypatch.setattr(paths, "GRAPHICS_RESTORE_PATH", engine_files / "graphics_restore.json")
    monkeypatch.setattr(paths, "ROBLOX_SETTINGS_PATH", engine_files / "GlobalBasicSettings_13.xml")
    monkeypatch.setattr(roblox_window, "wait_for_stable_geometry", mock.Mock(return_value=geometry))
    monkeypatch.setattr(roblox_window, "focus_roblox", mock.Mock(return_value=True))
    monkeypatch.setattr(window_size, "prepare_roblox_window", mock.Mock(return_value=(geometry, None)))
    monkeypatch.setattr(vision, "ScreenCapture", mock.Mock(side_effect=lambda _geometry: mock.Mock()))
    monkeypatch.setattr(reports, "save_report", mock.Mock())

    def make_runner(**attrs):
        runner = bare_runner(
            slots=[1, 2], geometry=geometry, server_profile="My private server",
            close_when_done=False, roblox_pid=42, roblox_handle=200, run_mutex=300,
            capture=None, _window_restore=None, _audio_restore=[], _original_priority=None,
            stop_event=threading.Event(), input=mock.Mock(),
        )
        runner.acquire_run_mutex = mock.Mock()
        runner.ensure_roblox_window = mock.Mock(return_value=True)
        runner.attach_roblox_process = mock.Mock()
        runner.finish_launch = mock.Mock()
        runner.process_running = mock.Mock(return_value=False)
        runner.process_slot = mock.Mock(side_effect=lambda slot: reports.SlotResult(slot, "no_daily", None, 0.1))
        runner.return_to_main_menu = mock.Mock()
        runner.screenshot = mock.Mock(return_value="screen")
        runner.save_diagnostic = mock.Mock(return_value=engine_files / "diagnostic.png")
        for name, value in attrs.items():
            setattr(runner, name, value)
        return runner

    return make_runner


@pytest.fixture(autouse=True)
def isolated_live_log(tmp_path, monkeypatch):
    # The real live log is what a running app writes and watches; tests must never append to it.
    monkeypatch.setattr(paths, "LIVE_LOG_PATH", tmp_path / "live_run.log")
    monkeypatch.setattr(paths, "WINDOW_STATE_PATH", tmp_path / "window.json")


@pytest.fixture
def play(tmp_path):
    games = []

    def start(slots, setup=None, saved=None, game=None, **options):
        pretend = FakeGame(slots, **(game or {}))
        games.append(pretend)
        pretend.install(tmp_path)
        if saved is not None:
            (tmp_path / "claim_state.json").write_text(json.dumps(saved), encoding="utf-8")
        runner = engine.DBOGRunner(list(slots), pretend.log, **options)
        if setup:
            setup(pretend, runner)
        return pretend, runner.run()

    yield start
    for pretend in reversed(games):  # the last one in saw the first one's stand-ins
        pretend.uninstall()


@pytest.fixture
def app(tmp_path):
    games = []

    def start(slots, setup=None, game=None, **config):
        pretend = FakeGame(slots, **(game or {}))
        games.append(pretend)
        pretend.install(tmp_path)
        api = bridge.XynClaimAPI(tmp_path / "settings.json")
        if setup:
            setup(pretend, api)
        api.start_run({"slot_count": 12, "slots": list(slots), "access_mode": "owner"} | config)
        api._worker.join(60)
        assert not api._worker.is_alive()
        return pretend, api

    yield start
    for pretend in reversed(games):  # the last one in saw the first one's stand-ins
        pretend.uninstall()
