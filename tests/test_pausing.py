"""Pausing a run and carrying on, against the pretend game in fake_game.py."""
from datetime import datetime, timezone

import pytest

from fake_game import OTHER_APP, ROBLOX, SECOND_ROBLOX, XYNCLAIM, Slot
from test_whole_runs import input_sent, outcomes, went_perfectly
from xynclaim import bridge


def pause(at, until):
    """Press PAUSE, and RESUME later."""

    def setup(game, runner):
        game.at(at, runner.pause_event.set)
        game.at(until, runner.pause_event.clear)

    return setup


def moments(game, words):
    return [when for when, kind, text in game.trace if kind == "log" and text.startswith(words)]


@pytest.mark.parametrize("second", range(0, 200, 5))
def test_a_run_paused_at_any_moment_still_claims_everything_once(play, second):
    game, report = play({1: Slot(streak=3), 2: Slot()}, pause(second, second + 300))

    went_perfectly(game, report)
    for paused, resumed in zip(moments(game, "Paused."), moments(game, "Carrying on"), strict=True):
        assert not input_sent(game, paused, resumed)


def test_a_pause_waits_for_the_slot_and_starts_at_the_next_one(play):
    game, report = play({1: Slot(streak=3), 2: Slot()}, pause(60, 400))

    went_perfectly(game, report)
    [paused] = moments(game, "Paused. Slot 2 is next, 1 to go")
    [claimed] = [when for when, kind, detail in game.trace if (kind, detail) == ("claimed", [1, 4])]
    assert claimed < paused < 400


def test_stop_while_paused_leaves_roblox_open(play):
    def setup(game, runner):
        game.at(60, runner.pause_event.set)
        game.at(300, runner.stop_event.set)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup, close_when_done=True)

    assert outcomes(report) == {1: "claimed_verified", 2: "not_attempted"}
    assert ROBLOX in game.windows


def test_the_daily_reset_ends_a_paused_run(play):
    def setup(game, runner):
        game.at(60, runner.pause_event.set)

    late = datetime(2026, 12, 25, 23, 50, tzinfo=timezone.utc)
    game, report = play({1: Slot(streak=3), 2: Slot()}, setup, game=dict(started=late))

    assert outcomes(report) == {1: "claimed_verified", 2: "not_attempted"}
    assert "daily reset passed" in report.errors[0]
    assert ROBLOX in game.windows


def night(second=0):
    """A run that starts one minute before the daily reset, on the main menu."""
    started = datetime(2026, 12, 25, 23, 59, second, tzinfo=timezone.utc)
    return dict(running=True, screen="main_menu", load_seconds=2.0, started=started)


@pytest.mark.parametrize("resumed", [55, 59.5, 59.9, 60.02, 60.1, 61, 90])
def test_slots_picked_before_the_reset_are_not_claimed_after_a_pause_across_it(play, resumed):
    game, report = play({1: Slot(streak=3), 2: Slot(streak=1)}, pause(12, resumed), game=night())

    late = [when for when, kind, detail in game.trace if kind == "claimed" and when >= 60]
    assert not late or resumed < 60  # it carried on before the reset, so that slot may end after it
    if resumed > 60:
        assert outcomes(report) == {1: "claimed_verified", 2: "not_attempted"}
        assert "daily reset passed" in report.errors[0]


def test_getting_ready_after_a_pause_can_take_past_the_reset(play):
    def setup(game, runner):
        pause(12, 50)(game, runner)
        real = runner.open_game

        def slow_open_game(*args, **options):
            if game.now - 1000.0 > 20:
                game.sleep(15)
            return real(*args, **options)

        runner.open_game = slow_open_game

    game, report = play({1: Slot(streak=3), 2: Slot(streak=1)}, setup, game=night())

    assert outcomes(report) == {1: "claimed_verified", 2: "not_attempted"}
    assert "daily reset passed" in report.errors[0]


def test_a_pause_asked_for_before_the_reset_that_starts_after_it_ends_the_run(play):
    game, report = play({1: Slot(streak=3), 2: Slot(streak=1)}, pause(12, 300), game=night(45))

    assert outcomes(report) == {1: "claimed_verified", 2: "not_attempted"}
    assert "daily reset passed" in report.errors[0]


def test_a_run_across_the_reset_without_a_pause_claims_everything(play):
    game, report = play({1: Slot(streak=3), 2: Slot(streak=1)}, game=night(45))

    assert game.claims == [(1, 4), (2, 2)] and report.errors == []


@pytest.mark.parametrize("second", range(50, 200, 5))
def test_leaving_roblox_after_pressing_pause_does_that_slot_again(play, second):
    def setup(game, runner):
        game.at(second, runner.pause_event.set)
        game.at(second + 1, lambda: game.player_opens(OTHER_APP))
        game.at(second + 300, runner.pause_event.clear)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    assert sorted(game.claims) == [(1, 4), (2, 1)]
    assert report.errors == []
    assert not game.elsewhere and not game.forbidden


def at_pause(*steps):
    """Press PAUSE during slot 1, then do each (second, step). A step gets the game and the runner."""

    def setup(game, runner):
        game.at(20 if game.screen == "main_menu" else 60, runner.pause_event.set)
        for second, step in steps:
            game.at(second, lambda step=step: step(game, runner))

    return setup


def resume(_game, runner):
    runner.pause_event.clear()


def stop(_game, runner):
    runner.stop_event.set()


def close_roblox(game, _runner):
    game.close_roblox()


def open_roblox(game, _runner):
    game.open_roblox()


ALREADY_OPEN = dict(running=True, screen="main_menu")


def test_a_roblox_the_run_opened_is_opened_again_if_it_was_closed(play):
    game, report = play({1: Slot(streak=3), 2: Slot()}, at_pause((300, close_roblox), (400, resume)))

    went_perfectly(game, report)
    # Every launch asks Windows twice.
    assert len([entry for entry in game.trace if entry[1] == "launch"]) == 4


def test_a_roblox_you_opened_yourself_is_not_opened_by_resume(play):
    game, report = play(
        {1: Slot(streak=3), 2: Slot()},
        at_pause((300, close_roblox), (400, resume), (500, open_roblox), (600, resume)), game=ALREADY_OPEN,
    )

    went_perfectly(game, report)
    assert not [entry for entry in game.trace if entry[1] == "launch"]
    assert moments(game, "Roblox is closed. Open DBOG again on the same account, then press RESUME")


@pytest.mark.parametrize("game_was_open", [True, False])
def test_a_roblox_the_run_does_not_know_needs_a_second_resume(play, game_was_open):
    # It may be signed in to another account, and slots belong to an account.
    game, report = play(
        {1: Slot(streak=3), 2: Slot()},
        at_pause((300, close_roblox), (310, open_roblox), (400, resume), (500, resume)),
        game=ALREADY_OPEN if game_was_open else None,
    )

    went_perfectly(game, report)
    [asked] = moments(game, "This isn't the Roblox the run was using")
    assert not input_sent(game, 310, 500)
    assert 400 <= asked < 401


@pytest.mark.parametrize("game_was_open", [True, False])
def test_every_roblox_the_run_does_not_know_is_asked_about(play, game_was_open):
    game, report = play(
        {1: Slot(streak=3), 2: Slot()},
        at_pause((300, close_roblox), (310, open_roblox), (400, resume), (410, close_roblox), (420, open_roblox),
                 (500, resume), (600, resume)),
        game=ALREADY_OPEN if game_was_open else None,
    )

    went_perfectly(game, report)
    assert len(moments(game, "This isn't the Roblox the run was using")) == 2
    assert not input_sent(game, 310, 600)


def test_a_roblox_that_is_swapped_right_after_the_answer_is_not_used(play):
    def swap_while_attaching(game, runner):
        real = runner.ensure_roblox_window

        def ensure(*args, **options):
            if runner.confirmed_roblox:
                game.close_roblox()
                game.open_roblox()
                runner.ensure_roblox_window = real
            return real(*args, **options)

        runner.ensure_roblox_window = ensure
        resume(game, runner)

    game, report = play(
        {1: Slot(streak=3), 2: Slot()},
        at_pause((300, close_roblox), (310, open_roblox), (400, resume), (500, swap_while_attaching),
                 (600, resume), (700, resume)), game=ALREADY_OPEN,
    )

    went_perfectly(game, report)
    assert not input_sent(game, 310, 600)
    assert len(moments(game, "This isn't the Roblox the run was using")) == 2


@pytest.mark.parametrize("own", [True, False])
def test_another_roblox_that_opens_while_the_window_settles_is_not_used(play, own):
    """Its own Roblox, or one you confirmed, is closed at the worst moment and another one opens."""
    def swap_while_settling(game, runner):
        real = runner.wait_until_window_settles

        def settle(*args):
            runner.wait_until_window_settles = real
            game.close_roblox()
            game.open_roblox()
            return real(*args)

        runner.wait_until_window_settles = settle
        resume(game, runner)

    before = [] if own else [(300, close_roblox), (310, open_roblox), (400, resume)]
    game, report = play({1: Slot(streak=3), 2: Slot()},
                        at_pause(*before, (500, swap_while_settling), (600, resume), (700, resume)), game=ALREADY_OPEN)

    went_perfectly(game, report)
    assert not input_sent(game, 520, 600)
    assert len(moments(game, "This isn't the Roblox the run was using")) == (1 if own else 2)


def test_resume_opens_roblox_again_after_you_closed_the_one_it_asked_about(play):
    game, report = play({1: Slot(streak=3), 2: Slot()},
                        at_pause((300, close_roblox), (310, open_roblox), (400, resume), (410, close_roblox), (500, resume)))

    went_perfectly(game, report)
    assert len(moments(game, "Launching Dragon Generations directly")) == 2


def left_at(screen):
    def leave(game, runner):
        game.show(screen)
        game.right_code = "changed"

    return leave


@pytest.mark.parametrize("screen", ["server_menu", "private_panel"])
def test_a_code_that_stopped_working_during_the_pause_uses_the_public_server_you_allowed(play, screen):
    def setup(game, runner):
        game.right_code = "Friend1"
        at_pause((300, left_at(screen)), (400, resume))(game, runner)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup, access_mode="shared", server_code="Friend1",
                        allow_public_fallback=True)

    assert game.claims == [(1, 4), (2, 1)] and report.errors == [] and not game.forbidden
    assert report.slots[1].server_route == "public_fallback"
    assert len(moments(game, "Paused.")) == 1


def test_a_code_that_stopped_working_during_the_pause_says_what_to_do(play):
    def join_by_hand(game, _runner):
        game.player_opens(ROBLOX)
        game.show("world")

    def setup(game, runner):
        game.right_code = "Friend1"
        at_pause((300, left_at("private_panel")), (400, resume), (600, join_by_hand), (700, resume))(game, runner)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup, access_mode="shared", server_code="Friend1")

    assert moments(game, "DBOG didn't let the run into the private server. Join any server in Roblox yourself")
    # It went on, and then slot 2 couldn't get in either.
    assert outcomes(report) == {1: "claimed_verified", 2: "server_code_invalid"}


def test_a_second_roblox_next_to_it_does_not_matter(play):
    def open_another(game, _runner):
        game.windows[SECOND_ROBLOX] = (50, 50, 1296, 759)
        game.switch_to(SECOND_ROBLOX)

    game, report = play({1: Slot(streak=3), 2: Slot()}, at_pause((300, open_another), (400, resume)))

    went_perfectly(game, report)


def test_a_resume_that_does_not_work_can_be_tried_again(play):
    def hold_on_to_another_app(game, _runner):
        game.player_opens(OTHER_APP)
        game.focus_allowed = False

    def let_go(game, _runner):
        game.focus_allowed = True

    game, report = play({1: Slot(streak=3), 2: Slot()},
                        at_pause((290, hold_on_to_another_app), (300, resume), (390, let_go), (400, resume)))

    went_perfectly(game, report)
    assert moments(game, "You left Roblox before the run could carry on. Press RESUME to try again")


def test_a_game_that_shut_during_the_pause_keeps_the_run_paused(play):
    def shut(game, _runner):
        game.close_roblox()
        game.shut = True

    game, report = play({1: Slot(streak=3), 2: Slot()}, at_pause((300, shut), (400, resume), (900, stop)))

    assert game.claims == [(1, 4)]
    assert moments(game, "Couldn't carry on: Roblox won't let you into DBOG right now")
    assert outcomes(report) == {1: "claimed_verified", 2: "not_attempted"}


@pytest.mark.parametrize("screen", [
    "title", "main_menu", "slot_select", "server_menu", "private_panel", "world", "daily", "game_menu", "travel_menu",
])
def test_you_can_leave_the_game_on_any_screen(play, screen):
    def play_a_bit(game, _runner):
        game.player_opens(ROBLOX, for_seconds=60)
        game.slot, game.screen = 1, screen

    game, report = play({1: Slot(streak=3), 2: Slot()}, at_pause((300, play_a_bit), (400, resume)))

    assert game.claims == [(1, 4), (2, 1)]
    assert report.errors == [] and not game.forbidden and not game.elsewhere


def test_closing_roblox_right_when_the_pause_starts_is_not_an_error(play):
    def setup(game, runner):
        game.at(60, runner.pause_event.set)
        said = game.log

        def log(line):
            said(line)
            if line == "Leaving Roblox open" and runner.pause_event.is_set():
                game.after(0.2, game.close_roblox)

        runner.log = log
        game.at(400, runner.pause_event.clear)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    assert moments(game, "Window restore failed")
    went_perfectly(game, report)


def test_five_hours_of_pause_do_not_count_as_run_time(play):
    game, report = play({1: Slot(streak=3), 2: Slot()}, at_pause((5 * 3600, resume)))

    went_perfectly(game, report)
    assert report.total_seconds < 400
    assert not any(result.seconds > 200 for result in report.slots)


def test_pressing_pause_and_resume_quickly_changes_nothing(play):
    def setup(game, runner):
        for second in range(5, 200, 2):
            game.at(second, runner.pause_event.set)
            game.at(second + 0.3, runner.pause_event.clear)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    went_perfectly(game, report)


def test_pause_again_right_after_resume(play):
    def again(game, runner):
        resume(game, runner)
        game.after(2, runner.pause_event.set)

    game, report = play({1: Slot(streak=3), 2: Slot()}, at_pause((300, again), (600, resume)))

    went_perfectly(game, report)
    assert len(moments(game, "Paused. Slot 2 is next")) == 2


def test_the_pc_is_back_to_normal_while_paused_and_set_up_again_after(play, monkeypatch):
    states = []

    def look(game, _runner):
        kinds = [(kind, detail) for _when, kind, detail in game.trace]
        priorities = [detail for kind, detail in kinds if kind == "priority"]
        sound = [kind for kind, _detail in kinds if kind in {"muted", "unmuted"}]
        states.append((priorities[-1], sound[-1], game.awake, game.windows[ROBLOX]))

    game, report = play(
        {1: Slot(streak=3), 2: Slot()}, at_pause((55, look), (300, look), (400, resume), (440, look)),
        mute_roblox=True, low_cpu_priority=True,
    )

    went_perfectly(game, report)
    (*_, small) = states[1]
    assert small == (100, 80, 1296, 759)
    assert states[1][:3] == (0x20, "unmuted", False)
    assert states[0][:3] == states[2][:3] == (0x4000, "muted", True)


@pytest.mark.parametrize("second", range(60, 300, 10))
def test_a_pause_does_not_disturb_the_second_visit_of_a_day_1_slot(play, second):
    # Slot 1 is on Day 1 already, so it's held until slot 2 got there and then visited again.
    game, report = play({1: Slot(streak=0), 2: Slot(streak=0)}, pause(second, second + 300),
                        slot_mismatch_policies={1: "sync", 2: "sync"})

    assert game.claims == [(2, 1), (1, 1)]
    assert outcomes(report) == {1: "claimed_verified", 2: "claimed_verified"}
    assert report.errors == []


def test_pause_pressed_in_the_app_only_waits_a_moment(play):
    def setup(game, runner):
        game.at(60, lambda: game.player_opens(XYNCLAIM))
        game.at(61, runner.pause_event.set)
        game.at(400, runner.pause_event.clear)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    went_perfectly(game, report)
    assert [entry for entry in game.trace if entry[1:] == ("front window", "RobloxPlayerBeta.exe") and 61 < entry[0] < 63]


@pytest.mark.parametrize(("second", "words"), [
    (20, "Pausing as soon as the game is ready"),
    (60, "Finishing slot 1, then pausing. If you leave Roblox now, slot 1 starts over later"),
    (250, "Paused. Slot 2 is next, 1 to go. Roblox is yours to use. RESUME before the daily reset at "),
])
def test_what_the_window_says(play, second, words):
    said = []

    def setup(game, runner):
        game.at(min(second, 60) - 1, runner.pause_event.set)
        game.at(second, lambda: said.append(runner.what_next()))
        game.at(300, runner.pause_event.clear)

    play({1: Slot(streak=3), 2: Slot()}, setup)

    assert said[0].startswith(words)


def test_the_last_slot_ends_the_run_instead_of_pausing(play):
    said = []

    def setup(game, runner):
        game.at(60, runner.pause_event.set)
        game.at(61, lambda: said.append(runner.what_next()))

    game, report = play({1: Slot(streak=3)}, setup)

    assert said == ["Slot 1 is the last one, so the run ends after it"]
    assert game.claims == [(1, 4)] and report.errors == []
    assert not moments(game, "Paused.")


# With the app's window around the run


def test_the_window_comes_back_for_a_pause_and_makes_room_after_it(app):
    seen = []

    def setup(game, api):
        game.at(60, api.pause_run)
        for second in (59, 61, 300, 440):
            game.at(second, lambda: seen.append((api.get_state(), XYNCLAIM in game.minimized)))
        game.at(400, api.resume_run)

    game, api = app({1: Slot(streak=3), 2: Slot(streak=3)}, setup)

    before, pausing, paused, after = [state for state, _minimized in seen]
    assert [state["status"] for state in (pausing, paused)] == ["pausing", "paused"]
    assert [minimized for _state, minimized in seen] == [True, True, False, True]
    assert before["what_next"] == after["what_next"] == ""
    assert pausing["what_next"].startswith("Finishing slot 1, then pausing")
    assert paused["what_next"].startswith("Paused. Slot 2 is next")
    assert (pausing["current_slot"], paused["current_slot"], after["current_slot"]) == (1, None, 2)
    assert (pausing["progress"], paused["progress"], after["progress"]) == (0, 50, 50)
    assert paused["elapsed_seconds"] < 120 and after["elapsed_seconds"] < 170
    assert api.get_state()["status"] == "complete"
    assert game.claims == [(1, 4), (2, 4)]


@pytest.mark.parametrize("button", ["stop_run", "close"])
def test_stop_or_close_while_paused(app, button):
    def setup(game, api):
        api._bind_window(FakeWindow())
        game.at(60, api.pause_run)
        game.at(300, api.stop_run if button == "stop_run" else lambda: api.window_action("close"))

    game, api = app({1: Slot(streak=3), 2: Slot(streak=3)}, setup, close_when_done=True)

    assert ROBLOX in game.windows
    assert [slot["status"] for slot in api.get_state()["report"]["slots"]] == ["claimed_verified", "not_attempted"]


class FakeWindow:
    def restore(self):
        pass


def test_resume_wins_over_nothing_and_pause_needs_a_run(app):
    game, api = app({1: Slot(streak=3)})

    assert api.pause_run() == {"pausing": False}
    api.resume_run()
    assert api.get_state()["status"] == "complete"


def test_a_pause_does_not_carry_over_to_the_next_run(app):
    game, api = app({1: Slot(streak=3)}, lambda game, api: game.at(60, api.pause_run))
    assert api._pause_event.is_set()

    api.start_run({"slot_count": 12, "slots": [1], "access_mode": "owner"})
    api._worker.join(60)

    assert "Paused" not in " ".join(api.get_state()["logs"])


class FakeListener:
    """Stands in for HotkeyListener. The test presses the key itself."""

    taken = ()

    def __init__(self, on_press):
        self.press, self.label = on_press, ""

    def change(self, key):
        if key in self.taken:
            return False
        self.label = key
        return True


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setattr(bridge, "HotkeyListener", FakeListener)
    monkeypatch.setattr(FakeListener, "taken", ())


@pytest.mark.parametrize(("start_stop", "pause_key"), [("F6", "F7"), ("F7", "F6"), ("Ctrl+F7", "F7"), ("", "")])
def test_the_pause_key_only_exists_during_a_run(app, keys, start_stop, pause_key):
    seen = []

    def setup(game, api):
        api.save_hotkey(start_stop)
        seen.append(api.get_state()["pause_hotkey"])
        game.at(60, lambda: seen.append(api.get_state()["pause_hotkey"]))

    _game, api = app({1: Slot(streak=3)}, setup)

    assert [*seen, api.get_state()["pause_hotkey"]] == ["", pause_key, ""]


def test_the_pause_key_pauses_and_resumes(app, keys):
    seen = []

    def setup(game, api):
        api.save_hotkey("F6")
        press = lambda: api._pause_listener.press()
        for second in (60, 60.4, 300):  # a double press is one press
            game.at(second, press)
        game.at(200, lambda: seen.append(api.get_state()["status"]))

    game, _api = app({1: Slot(streak=3), 2: Slot(streak=3)}, setup)

    assert seen == ["paused"]
    assert game.claims == [(1, 4), (2, 4)]


def test_a_double_press_right_when_the_pause_starts_does_not_resume(app, keys):
    seen = []

    def setup(game, api):
        api.save_hotkey("F6")

        def press_twice():
            api._pause_listener.press()
            game.after(0.5, api._pause_listener.press)

        def once_paused():
            if api.get_state()["status"] == "paused":
                press_twice()
                game.after(30, lambda: seen.append(api.get_state()["status"]))
            else:
                game.after(0.3, once_paused)

        game.at(60, api.pause_run)
        game.at(60, once_paused)
        game.at(900, api.resume_run)

    app({1: Slot(streak=3), 2: Slot(streak=3)}, setup)

    assert seen == ["paused"]


def test_choosing_the_pause_key_for_start_and_stop_swaps_them(app, keys):
    seen = []

    def setup(game, api):
        api.save_hotkey("F6")

        def swap():
            api.save_hotkey("F7")
            seen.append((api.get_state()["hotkey"], api.get_state()["pause_hotkey"]))

        game.at(60, swap)

    app({1: Slot(streak=3)}, setup)

    assert seen == [("F7", "F6")]


def test_a_pause_key_another_program_uses_is_mentioned(app, keys, monkeypatch):
    monkeypatch.setattr(FakeListener, "taken", ("F7",))

    _game, api = app({1: Slot(streak=3)}, lambda _game, api: api.save_hotkey("F6"))

    assert "Another program uses F7, so pause with the PAUSE button here" in api.get_state()["logs"]
    assert api.get_state()["status"] == "complete"
