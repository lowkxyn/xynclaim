"""Whole runs, launch to finish, against the pretend game in fake_game.py."""
import json
from datetime import datetime, timezone

import pytest

from fake_game import OTHER_APP, PROCESS_NAMES, ROBLOX, SECOND_ROBLOX, TASKBAR, XYNCLAIM, Slot


def outcomes(report):
    return {result.slot: result.status for result in report.slots}


def input_sent(game, start=0.0, end=float("inf")):
    """Every click and key between two moments, wherever it went."""
    kinds = {"click", "click too early", "click outside Roblox", "key", "typed"}
    return [entry for entry in game.trace if entry[1] in kinds and start < entry[0] < end]


def went_perfectly(game, report):
    assert game.claims == [(1, 4), (2, 1)]
    assert report.errors == []
    assert not game.elsewhere and not game.forbidden
    assert not [entry for entry in game.trace if entry[1] == "click too early"]


def test_a_fresh_launch_claims_what_is_due_and_leaves_the_game_on_the_main_menu(play):
    game, report = play({1: Slot(streak=3), 2: Slot(daily=False), 3: Slot(streak=0, restore=True)})

    assert outcomes(report) == {1: "claimed_verified", 2: "no_daily", 3: "claimed_verified"}
    assert game.claims == [(1, 4), (3, 1)]
    assert report.errors == []
    assert game.screen == "main_menu"
    assert not game.forbidden and not game.elsewhere
    assert not game.awake


@pytest.mark.parametrize("screen", [
    "title", "main_menu", "slot_select", "server_menu", "private_panel", "world", "daily", "game_menu", "travel_menu",
])
def test_a_run_can_start_from_wherever_the_game_already_is(play, screen):
    game, report = play({1: Slot(streak=3), 2: Slot()}, game=dict(running=True, screen=screen, picked=2))

    went_perfectly(game, report)
    assert report.total_seconds < 400


@pytest.mark.parametrize("seconds", [2, 9, 30])
def test_a_run_can_start_while_a_server_is_still_loading(play, seconds):
    game, report = play({1: Slot(streak=3), 2: Slot()}, game=dict(running=True, picked=2),
                        setup=lambda game, _runner: game.at(seconds, game._enter_world))

    went_perfectly(game, report)


def test_a_closed_game_is_named_right_away(play):
    for running in (True, False):
        game, report = play({1: Slot()}, game=dict(running=running, screen="join_error"),
                            setup=lambda game, _runner: setattr(game, "shut", True))

        assert "Roblox won't let you into DBOG right now" in report.errors[0]
        assert report.total_seconds < 60
        assert not running or not input_sent(game)


@pytest.mark.parametrize("code", [277, 278])
def test_a_run_reconnects_first(play, code):
    game, report = play({1: Slot(streak=3), 2: Slot()}, game=dict(running=True, screen="disconnected", picked=2),
                        setup=lambda game, _runner: setattr(game, "disconnect_code", code))

    went_perfectly(game, report)
    assert game.reconnects == 1


@pytest.mark.parametrize("code", [264, 273])
def test_reconnect_is_left_alone_when_the_account_plays_somewhere_else(play, code):
    game, report = play({1: Slot(streak=3)}, game=dict(running=True, screen="disconnected"),
                        setup=lambda game, _runner: setattr(game, "disconnect_code", code))

    assert "This Roblox account is playing somewhere else" in report.errors[0]
    assert not input_sent(game)


@pytest.mark.parametrize("second", range(48, 175, 6))
def test_losing_the_connection_part_way_costs_nothing(play, second):
    game, report = play({1: Slot(streak=3), 2: Slot()},
                        setup=lambda game, _runner: game.at(second, lambda: game.loses_connection()))

    assert game.claims == [(1, 4), (2, 1)]
    assert report.errors == [] and not game.forbidden and not game.elsewhere


@pytest.mark.parametrize("second", [5, 9, 12, 18, 25, 32, 40])
def test_losing_the_connection_while_dbog_loads_costs_nothing(play, second):
    game, report = play({1: Slot(streak=3), 2: Slot()}, close_when_done=True,
                        setup=lambda game, _runner: game.at(second, game.loses_connection))

    assert game.claims == [(1, 4), (2, 1)]
    assert report.errors == [] and game.reconnects == 1
    assert len([entry for entry in game.trace if entry[1] == "launch"]) == 2  # no second Roblox
    assert ROBLOX not in game.windows  # it's still the Roblox this run opened


def test_a_connection_that_drops_again_while_dbog_loads_ends_the_run(play):
    def setup(game, _runner):
        for second in range(12, 400, 9):
            game.at(second, game.loses_connection)

    game, report = play({1: Slot(streak=3)}, setup)

    assert outcomes(report) == {1: "not_attempted"} and game.now < 1000 + 300
    assert "Roblox lost the connection to DBOG" in report.errors[0]


def test_the_connection_that_keeps_dropping_ends_the_run(play):
    def drop_out_of_every_server(game, _runner):
        game._enter_world = game.loses_connection

    game, report = play({number: Slot(streak=3) for number in range(1, 6)}, setup=drop_out_of_every_server)

    assert outcomes(report) == {1: "failed", 2: "failed", 3: "not_attempted", 4: "not_attempted", 5: "not_attempted"}
    assert "Roblox lost the connection to DBOG (error 277)" in report.errors[0]


def test_a_roblox_window_you_moved_is_sized_again(play):
    def move(game):
        game.windows[ROBLOX] = (300, 200, 1296, 759)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=lambda game, _runner: game.at(60, lambda: move(game)))

    went_perfectly(game, report)


def test_stop_while_a_slot_is_tried_again(play):
    def setup(game, runner):
        game.at(60, game.loses_connection)
        game.at(75, runner.stop_event.set)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    assert report.errors == ["Run stopped by user"]
    assert outcomes(report) == {1: "not_attempted", 2: "not_attempted"}


def test_roblox_is_not_opened_again_when_you_close_it_during_a_second_try(play):
    def setup(game, _runner):
        game.at(60, game.loses_connection)
        game.at(70, game.close_roblox)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    assert len([entry for entry in game.trace if entry[1] == "launch"]) == 2  # only the start of the run
    assert ROBLOX not in game.windows
    assert report.errors


def test_a_join_that_is_refused_once_too_often_is_tried_again(play):
    game, report = play({1: Slot(streak=3, join_refusals=2), 2: Slot()})

    went_perfectly(game, report)


def test_something_else_in_the_roblox_window_is_named_after_one_wait(play):
    game, report = play({1: Slot()}, game=dict(running=True, screen="blank"))

    assert "Roblox is open, but DBOG's main menu didn't appear" in report.errors[0]
    assert report.total_seconds < 210


def test_twelve_slots_in_one_run(play):
    game, report = play({number: Slot(streak=number) for number in range(1, 13)})

    assert game.claims == [(number, number + 1) for number in range(1, 13)]
    assert set(outcomes(report).values()) == {"claimed_verified"}


@pytest.mark.parametrize("moment", range(0, 200, 7))
def test_switching_to_another_window_never_sends_a_click_or_key_to_it(play, moment):
    def tab_out(game, _runner):
        def switch():
            game.windows[OTHER_APP] = (0, 0, 2560, 1440)
            game.switch_to(OTHER_APP)

        game.at(moment, switch)

    game, _report = play({1: Slot(streak=3), 2: Slot()}, setup=tab_out)

    assert game.elsewhere == []


@pytest.mark.parametrize("moment", range(0, 120, 3))
def test_stopping_at_any_moment_never_claims_twice_or_loses_a_claim(play, tmp_path, moment):
    game, _report = play(
        {1: Slot(streak=3), 2: Slot()}, game=dict(running=True, screen="main_menu", load_seconds=5.0),
        setup=lambda game, runner: game.at(moment, runner.stop_event.set),
    )

    saved = tmp_path / "claim_state.json"
    state = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
    assert len(game.claims) == len(set(game.claims))
    for slot, day in game.claims:
        record = state[str(slot)]
        # Either the claim is written down, or the marker says it still has to be checked.
        assert record.get("claimed_day") == day or record["pending_claim"]["day"] == day


@pytest.mark.parametrize("seconds", [0.3, 3, 10])
def test_stopping_right_after_a_claim_is_a_stop_and_not_a_failure(play, seconds):
    def stop_soon_after_the_claim(game, runner):
        accept = game._accept_claim
        game._accept_claim = lambda: [accept(), game.after(seconds, runner.stop_event.set)]

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=stop_soon_after_the_claim)

    assert game.claims == [(1, 4)]
    assert outcomes(report) == {1: "claimed_verified", 2: "not_attempted"}
    assert report.errors == ["Run stopped by user"]


def test_roblox_closing_part_way_ends_the_run_and_says_so(play):
    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=lambda game, _runner: game.at(60, game.close_roblox))

    assert ROBLOX not in game.windows
    assert "Roblox closed during the run" in report.errors[0]
    assert outcomes(report) == {1: "failed", 2: "not_attempted"}


# A claim the game never confirmed


@pytest.mark.parametrize("trouble", [dict(dead_clicks=2), dict(dead_clicks=3)])
def test_a_claim_that_did_not_land_is_tried_again(play, trouble):
    game, report = play({1: Slot(streak=3, **trouble), 2: Slot()})

    went_perfectly(game, report)


@pytest.mark.parametrize("trouble", [dict(dead_clicks=99)])
def test_a_claim_that_did_not_land_is_made_by_the_next_run(play, trouble):
    first, report = play({1: Slot(streak=3, **trouble), 2: Slot(daily=False)})
    assert first.claims == [] and "never advanced" in report.errors[0]
    assert outcomes(report) == {1: "failed", 2: "no_daily"}

    second, report = play({1: Slot(streak=3), 2: Slot()})

    went_perfectly(second, report)


# Roblox closed by you while the run gets back on its feet


@pytest.mark.parametrize("another", [False, True])
@pytest.mark.parametrize("tenths", [1, 3, 5, 6, 8, 10, 12, 15, 25])
def test_a_roblox_you_close_during_the_clean_up_stays_closed(play, tenths, another):
    def setup(game, _runner):
        def close():
            game.close_roblox()
            if another:
                game.windows[SECOND_ROBLOX] = (100, 80, 1296, 759)
                game.player_opens(SECOND_ROBLOX)

        game.at(60, game.loses_connection)
        game.at(60 + tenths / 10, close)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    assert len([1 for _when, kind, _detail in game.trace if kind == "launch"]) == 2  # both at the start
    assert not game.elsewhere and outcomes(report) == {1: "failed", 2: "not_attempted"}


# The PC itself


@pytest.mark.parametrize("seconds", [0.5, 5, 9])
@pytest.mark.parametrize("covers_from", range(24, 60, 4))
def test_a_notification_over_a_button_is_waited_for(play, seconds, covers_from):
    def setup(game, _runner):
        def show():
            game.windows[OTHER_APP] = (0, 0, 2560, 1440)
            game.on_top.add(OTHER_APP)
            game.after(seconds, lambda: (game.on_top.discard(OTHER_APP), game.windows.pop(OTHER_APP, None)))

        game.at(covers_from, show)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    went_perfectly(game, report)


@pytest.mark.parametrize("program, words", [
    ("Notepad.exe", "Notepad.exe is over a button"), ("msedgewebview2.exe", "sign-in or web page"),
])
def test_a_window_that_stays_over_a_button_ends_the_run(play, monkeypatch, program, words):
    def setup(game, _runner):
        def show():
            game.windows[OTHER_APP] = (0, 0, 2560, 1440)
            game.on_top.add(OTHER_APP)

        monkeypatch.setitem(PROCESS_NAMES, 6060, program)
        game.at(30, show)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    assert words in report.errors[0] and not game.elsewhere


def test_a_roblox_that_updates_itself_first_is_waited_for(play):
    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=lambda game, _runner: setattr(game, "launch_seconds", 150))

    went_perfectly(game, report)


def test_a_locked_pc_is_called_that(play):
    game, report = play({1: Slot(streak=3)}, setup=lambda game, _runner: setattr(game, "locked", True))

    assert "The PC is locked" in report.errors[0] and outcomes(report) == {1: "not_attempted"}
    assert not any(kind in {"click", "launch"} for _when, kind, _detail in game.trace)


@pytest.mark.parametrize("seconds", [0, 0.5, 3])
def test_a_roblox_that_takes_a_moment_to_close_is_no_problem(play, seconds):
    def setup(game, _runner):
        game.closes_politely, game.exit_seconds = False, seconds

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup, close_when_done=True)

    went_perfectly(game, report)
    assert ROBLOX not in game.windows


# Odd panels, joins and slots


@pytest.mark.parametrize("day", [4, 14])
def test_a_panel_that_shuts_itself_after_the_claim_counts_as_claimed(play, day):
    game, report = play({1: Slot(streak=day - 1, closes_panel=True), 2: Slot(streak=3)})

    assert game.claims == [(1, day), (2, 4)] and report.errors == []
    assert outcomes(report) == {1: "claimed_unverified", 2: "claimed_verified"}
    assert report.slots[0].day == day and "most likely landed" in report.slots[0].detail

    # The next daily settles it.
    game, report = play({1: Slot(streak=day), 2: Slot(streak=4)})
    assert game.claims == [(1, day % 14 + 1), (2, 5)] and report.errors == []


@pytest.mark.parametrize("seconds", [2, 9, 12, 18])
def test_a_panel_that_opens_late_is_still_found(play, seconds):
    game, report = play({1: Slot(streak=3, panel_delay=seconds), 2: Slot()})

    went_perfectly(game, report)


def test_one_picture_without_the_panel_is_skipped(play):
    def setup(game, _runner):
        def missing_for_a_moment():
            game.screen = "blank"
            game.after(0.15, lambda: setattr(game, "screen", "daily"))

        normal = game.show
        game.show = lambda screen, after=0.0: (normal(screen, after), screen == "daily" and game.after(after + 0.3, missing_for_a_moment))

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    went_perfectly(game, report)
    assert not any("trying again" in line for line in game.lines)


@pytest.mark.parametrize("trouble", [dict(join_refusals=1), dict(field_eats_a_click=True)])
@pytest.mark.parametrize("blinks", [False, True])
def test_the_second_join_click_goes_through(play, trouble, blinks):
    game, report = play({1: Slot(streak=3, panel_blinks=blinks, **trouble), 2: Slot()}, access_mode="shared", server_code="Ab-12_z")

    went_perfectly(game, report)
    assert set(game.codes) == {"Ab-12_z"}


@pytest.mark.parametrize("blinks", [False, True])
def test_a_refused_code_is_called_that_even_if_the_panel_blinks(play, blinks):
    game, report = play({1: Slot(join_refusals=99, panel_blinks=blinks), 2: Slot()})

    assert outcomes(report) == {1: "server_code_invalid", 2: "not_attempted"} and game.claims == []


def test_a_refused_code_uses_the_public_server_when_that_is_allowed(play):
    refuses = dict(join_refusals=99, panel_blinks=True)
    game, report = play({1: Slot(streak=3, **refuses), 2: Slot(**refuses)}, allow_public_fallback=True)

    went_perfectly(game, report)


@pytest.mark.parametrize("empty", [1, 3])
def test_waiting_for_day_one_does_not_count_an_empty_slot(play, empty):
    slots = {n: Slot(missing=n == empty) for n in (1, 2, 3)}
    game, report = play(slots, slot_mismatch_policies=dict.fromkeys(slots, "sync"))

    assert {slot for slot, _day in game.claims} == set(slots) - {empty}


def test_waiting_for_day_one_does_count_a_slot_that_was_claimed_before(play):
    slots = {n: Slot(streak=5) for n in (1, 2, 3)}
    play(slots, slot_mismatch_policies=dict.fromkeys(slots, "sync"))

    # Slot 3 has a character, it just won't open today.
    slots = {1: Slot(), 2: Slot(), 3: Slot(missing=True)}
    game, report = play(slots, slot_mismatch_policies=dict.fromkeys(slots, "sync"))

    assert game.claims == [] and outcomes(report) == {1: "held", 2: "held", 3: "slot_missing"}


@pytest.mark.parametrize("last", [3, 1])
def test_a_locked_day_one_reward_still_brings_the_others_along(play, last):
    slots = {n: Slot(locked=n == last) for n in (1, 2, 3)}
    game, report = play(slots, slot_mismatch_policies=dict.fromkeys(slots, "sync"))

    assert {slot for slot, _day in game.claims} == {1, 2, 3} and report.errors == []


@pytest.mark.parametrize("ends", ["stop", "switch away", "refused"])
def test_a_line_up_that_was_cut_off_is_finished_by_the_next_run(play, ends):
    slots = {1: Slot(), 2: Slot(), 3: Slot()}

    def cut_off_after_the_first(game, runner):
        accept = game._accept_claim
        leave = {
            "stop": runner.stop_event.set,
            "switch away": lambda: game.player_opens(OTHER_APP),
            "refused": lambda: [setattr(slots[n], "refusals", 99) for n in (1, 2)],
        }[ends]
        game._accept_claim = lambda: [accept(), game.after(1 if ends == "refused" else 30, leave)]

    first, report = play(slots, cut_off_after_the_first, slot_mismatch_policies=dict.fromkeys(slots, "sync"))
    assert first.claims == [(3, 1)]
    slots[1].refusals = slots[2].refusals = 0
    later = dict(started=datetime(2026, 12, 25, 2, 0, tzinfo=timezone.utc))
    second, report = play(slots, slot_mismatch_policies=dict.fromkeys(slots, "sync"), game=later)

    assert {slot for slot, _day in second.claims} == {1, 2} and report.errors == []


def test_a_slot_that_was_only_seen_before_is_not_empty(play):
    slots = {1: Slot(streak=13), 2: Slot(streak=13), 3: Slot()}
    play(slots, slot_mismatch_policies=dict.fromkeys(slots, "sync"))  # 3 is held on Day 1

    slots = {1: Slot(), 2: Slot(), 3: Slot(missing=True)}
    game, report = play(slots, slot_mismatch_policies=dict.fromkeys(slots, "sync"),
                        game=dict(started=datetime(2026, 12, 26, 0, 30, tzinfo=timezone.utc)))

    assert game.claims == [] and outcomes(report)[1] == "held"


@pytest.mark.parametrize("day, status", [(4, "claimed_verified"), (7, "held")])
def test_lining_up_with_a_refused_slot_goes_by_the_day_it_showed(play, day, status):
    game, report = play({1: Slot(streak=3, refusals=99), 2: Slot(streak=day - 1)},
                        slot_mismatch_policies={1: "always", 2: "align"}, sequence_align_targets={2: 1})

    assert outcomes(report) == {1: "failed", 2: status}


@pytest.mark.parametrize("middle", ["held", "refused", "missing"])
def test_only_two_bad_slots_in_a_row_end_the_run(play, middle):
    bad = dict(streak=3, dead_clicks=99)
    slots = {1: Slot(streak=3), 2: Slot(**bad), 3: Slot(streak=6), 4: Slot(**bad), 5: Slot(streak=3)}
    slots[3].refusals = 99 if middle == "refused" else 0
    slots[3].missing = middle == "missing"
    rules = dict.fromkeys(slots, "always") | ({3: "hold"} if middle == "held" else {})
    game, report = play(slots, slot_mismatch_policies=rules)

    assert game.claims == [(1, 4), (5, 4)]


# What a run says about a claim it couldn't see land


@pytest.mark.parametrize("seconds", [0.1, 0.5, 0.9])
@pytest.mark.parametrize("ends", ["stop", "switch away"])
def test_a_run_that_ends_right_after_the_click_says_so(play, seconds, ends):
    def end_after_the_click(game, runner):
        click = game._click_daily
        leave = runner.stop_event.set if ends == "stop" else lambda: game.player_opens(OTHER_APP)

        def clicked(x, y):
            game.after(seconds, leave) if 712 <= y < 765 else None
            return click(x, y)

        game._click_daily = clicked

    game, report = play({1: Slot(streak=3), 2: Slot()}, end_after_the_click)

    if not outcomes(report)[1].startswith("claimed"):
        assert outcomes(report)[1] == "failed" and "Claim was clicked for Day 4" in report.slots[0].detail


def test_a_refused_claim_is_never_called_claimed(play):
    play({1: Slot(streak=3, refusals=99)})
    game, report = play({1: Slot(streak=3, panel_delay=40)})  # longer than the run waits for a panel

    assert game.claims == [] and outcomes(report) == {1: "no_daily"}


def test_an_unsure_claim_is_counted_once(play):
    slots = {1: Slot(streak=3, closes_panel=True)}
    _game, first = play(slots)
    _game, second = play(slots)

    assert outcomes(first) == {1: "claimed_unverified"} and outcomes(second) == {1: "no_daily"}


# "Try Again"


@pytest.mark.parametrize("trouble", ["connection", "pause"])
def test_a_slot_that_starts_over_gets_no_more_presses(play, trouble):
    def setup(game, runner):
        click, presses = game._click_daily, []

        def clicked(x, y):
            presses.append(1) if game.button == "refused" and 712 <= y < 765 else None
            if len(presses) == 2:
                presses.append("trouble")
                if trouble == "connection":
                    game.after(6, game.loses_connection)
                else:
                    game.after(3, runner.pause_event.set)
                    game.after(4, lambda: game.player_opens(OTHER_APP))
                    game.after(60, runner.pause_event.clear)
            return click(x, y)

        game._click_daily = clicked

    game, report = play({1: Slot(streak=3, refusals=99), 2: Slot()}, setup)

    # Claim on both visits, and three times Try Again. The last one is slot 2.
    assert len(presses_of_the_claim_button(game)) == 2 + 3 + 1
    assert outcomes(report) == {1: "failed", 2: "claimed_verified"}


def presses_of_the_claim_button(game):
    return [when for when, kind, detail in game.trace if kind == "click" and detail == ["daily", 960, 738]]


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("refusals", [1, 2, 3])
def test_try_again_is_pressed_until_the_claim_lands(play, refusals, restore):
    game, report = play({1: Slot(streak=3, refusals=refusals, restore=restore), 2: Slot()})

    went_perfectly(game, report)
    presses = presses_of_the_claim_button(game)[:refusals + 1]
    waits = [after - before for before, after in zip(presses, presses[1:])]
    assert waits == sorted(waits) and waits[0] > 3


def test_try_again_is_given_up_after_three_presses_and_the_other_slots_go_on(play, tmp_path):
    game, report = play({1: Slot(streak=3, refusals=99, restore=True), 2: Slot()})

    assert len(presses_of_the_claim_button(game)) == 4 + 1  # Claim and three times Try Again, then slot 2
    assert outcomes(report) == {1: "failed", 2: "claimed_verified"}
    assert report.slots[0].day == 4
    assert "DBOG refused Day 4 4 times" in report.errors[0] and "run this slot again later" in report.errors[0]
    assert not game.forbidden

    again, report = play({1: Slot(streak=3), 2: Slot(daily=False)})
    assert again.claims == [(1, 4)] and report.errors == []


@pytest.mark.parametrize("seconds", [0.7, 1, 2.2, 5])
def test_a_mouse_you_moved_away_is_put_back_on_the_button(play, seconds):
    def setup(game, _runner):
        def move():
            game.cursor = (0, 0)
            game.after(seconds, move)

        game.at(76, move)

    game, report = play({1: Slot(streak=3, refusals=2), 2: Slot()}, setup)

    assert game.claims == [(1, 4), (2, 1)] and report.errors == []


@pytest.mark.parametrize("seconds", [0.5, 2, 5, 12, 30])
def test_stop_while_waiting_to_try_again(play, seconds):
    def setup(game, runner):
        refuse = game._click_daily
        first = []

        def click(x, y):
            if not first and 712 <= y <= 765:
                first.append(1)
                game.after(seconds, runner.stop_event.set)
            return refuse(x, y)

        game._click_daily = click

    game, report = play({1: Slot(streak=3, refusals=99), 2: Slot()}, setup)

    assert game.claims == [] and report.errors == ["Run stopped by user"]


def test_a_claim_that_lands_late_is_not_pressed_again(play):
    def setup(game, _runner):
        def refuse_but_accept_later(_x, _y):
            game.button = "refused"
            game.after(4, game._accept_claim)
            return True

        normal = game._click_daily
        game._click_daily = lambda x, y: (
            refuse_but_accept_later(x, y) if game.slot == 1 and game.button == "claim" and 712 <= y <= 765 else normal(x, y))

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    assert game.claims.count((1, 4)) >= 1 and report.errors == []


def test_a_streak_that_broke_after_an_unsure_claim_starts_again_at_day_one(play):
    play({1: Slot(streak=3, dead_clicks=99)})

    game, report = play({1: Slot(streak=0, restore=True), 2: Slot()}, slot_mismatch_policies={1: "always"})

    assert game.claims == [(1, 1), (2, 1)] and report.errors == []
    assert not game.forbidden


def test_an_unsure_claim_that_did_land_is_written_down_by_the_next_daily(play, tmp_path):
    play({1: Slot(streak=3)}, setup=lambda game, _runner: setattr(game, "_accept_claim", lambda: None))
    noted = json.loads((tmp_path / "claim_state.json").read_text(encoding="utf-8"))["1"]["pending_claim"]

    game, report = play({1: Slot(streak=4)}, max_claim_day=4)

    saved = json.loads((tmp_path / "claim_state.json").read_text(encoding="utf-8"))["1"]
    assert (saved["claimed_day"], saved["claimed_utc"]) == (4, noted["started_utc"])
    assert game.claims == [] and outcomes(report) == {1: "held"}  # Day 5 is over this run's limit


# Another window in front


@pytest.mark.parametrize("moment", range(20, 175, 5))
def test_opening_xynclaim_mid_run_only_makes_the_run_wait(play, moment):
    game, report = play({1: Slot(streak=3), 2: Slot()},
                        setup=lambda game, _runner: game.at(moment, lambda: game.player_opens(XYNCLAIM)))

    went_perfectly(game, report)
    assert not input_sent(game, moment, moment + 10)


def test_the_run_waits_for_as_long_as_you_use_xynclaim(play):
    game, report = play({1: Slot(streak=3), 2: Slot()},
                        setup=lambda game, _runner: game.at(100, lambda: game.player_opens(XYNCLAIM, for_seconds=400)))

    went_perfectly(game, report)
    assert not input_sent(game, 100, 510)
    assert report.total_seconds < 300  # the time you spent there doesn't count, so nothing timed out


def test_clicking_back_into_roblox_carries_on_at_once(play):
    def look_quickly(game, _runner):
        game.at(100, lambda: game.player_opens(XYNCLAIM, for_seconds=3))
        game.at(103, lambda: game.player_opens(ROBLOX))

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=look_quickly)

    went_perfectly(game, report)
    assert input_sent(game, 103, 109)


def test_a_minimized_roblox_is_brought_back(play):
    def minimize(game, _runner):
        game.at(100, lambda: [game.minimize(ROBLOX), game.player_opens(XYNCLAIM)])

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=minimize)

    went_perfectly(game, report)


@pytest.mark.parametrize("moment", range(20, 175, 5))
def test_a_pop_up_that_goes_away_by_itself_does_not_end_the_run(play, moment):
    game, report = play({1: Slot(streak=3), 2: Slot()},
                        setup=lambda game, _runner: game.at(moment, lambda: game.pops_up(1.0)))

    went_perfectly(game, report)


@pytest.mark.parametrize("seconds, finishes", [(5, True), (12, False)])
def test_the_taskbar_is_only_on_the_way_to_another_window(play, seconds, finishes):
    def by_the_taskbar(game, _runner):
        game.at(100, lambda: game.player_opens(TASKBAR))
        game.at(100 + seconds, lambda: game.player_opens(XYNCLAIM))

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=by_the_taskbar)

    assert (report.errors == []) is finishes
    assert not game.elsewhere


def test_roblox_that_will_not_come_back_ends_the_run(play):
    def stuck(game, _runner):
        game.at(100, lambda: [game.player_opens(XYNCLAIM), setattr(game, "focus_allowed", False)])

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=stuck)

    assert "Roblox didn't come back to the front" in report.errors[0]
    assert not game.elsewhere


@pytest.mark.parametrize("letters", range(1, 8))
def test_a_friends_code_that_was_cut_short_is_typed_again_in_full(play, letters):
    def pop_up_while_typing(game, _runner):
        game.clipboard = None
        real = game.type_character

        def type_character(character):
            real(character)
            if sum(kind == "typed" for _when, kind, _detail in game.trace) == letters:
                game.pops_up(1.0)

        game.type_character = type_character

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=pop_up_while_typing,
                        access_mode="shared", server_code="Ab-12_z")

    went_perfectly(game, report)
    assert game.codes == ["Ab-12_z", "Ab-12_z"]


def test_a_pop_up_during_the_second_claim_click_does_not_lock_the_slot(play):
    def pop_up_right_after_that_line(game, runner):
        real, popped_up = game.log, []

        def log(message):
            real(message)
            if "clicking it once more" in message and not popped_up:
                popped_up.append(True)
                game.after(0.05, lambda: game.pops_up(0.6))

        runner._log = log

    game, report = play({1: Slot(streak=3, dead_clicks=1), 2: Slot()}, setup=pop_up_right_after_that_line)

    went_perfectly(game, report)


def test_stop_still_puts_low_graphics_back(play, tmp_path):
    def with_graphics(game, runner):
        (tmp_path / "GlobalBasicSettings_13.xml").write_text(
            '<r><Item><token name="SavedQualityLevel">7</token></Item></r>', encoding="utf-8"
        )
        game.at(100, runner.stop_event.set)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=with_graphics, low_graphics=True)

    f10_presses = [when for when, kind, detail in game.trace if kind == "key" and detail == "f10"]
    assert len(f10_presses) == 9 + 6  # down to 1, then back up to 7
    assert report.errors == ["Run stopped by user"]


# Through the app's own window


def test_the_window_makes_room_and_comes_back_when_the_run_is_over(app):
    game, api = app({1: Slot(streak=3), 2: Slot(streak=3)},
                    setup=lambda game, _api: game.at(100, lambda: game.player_opens(XYNCLAIM)))

    assert game.claims == [(1, 4), (2, 4)] and api._final_report["errors"] == []
    assert sum(line.startswith("Minimized XynClaim") for line in api._logs) == 1
    assert XYNCLAIM not in game.minimized


def test_the_small_window_left_over_a_button_is_moved_away(app):
    def leave_it_over_play(game, _api):
        def drag():
            game.on_top.add(XYNCLAIM)
            game.player_opens(XYNCLAIM)
            game.windows[XYNCLAIM] = (1000, 900, 520, 64)  # over Play, which is there on this display

        game.at(26, drag)

    game, api = app({1: Slot(streak=3), 2: Slot(streak=3)}, setup=leave_it_over_play,
                    game=dict(displays=((0, 0, 2560, 1440), (2560, 0, 1920, 1080))))

    assert game.claims == [(1, 4), (2, 4)] and api._final_report["errors"] == []
    assert game.windows[XYNCLAIM][0] >= 2560
