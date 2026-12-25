"""Whole runs, launch to finish, against the pretend game in fake_game.py."""
import json

import pytest

from fake_game import OTHER_APP, ROBLOX, FakeGame, Slot
from xynclaim import engine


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
    for pretend in games:
        pretend.uninstall()


def outcomes(report):
    return {result.slot: result.status for result in report.slots}


def test_a_fresh_launch_claims_what_is_due_and_leaves_the_game_on_the_main_menu(play):
    game, report = play({1: Slot(streak=3), 2: Slot(daily=False), 3: Slot(streak=0, restore=True)})

    assert outcomes(report) == {1: "claimed_verified", 2: "no_daily", 3: "claimed_verified"}
    assert game.claims == [(1, 4), (3, 1)]
    assert report.errors == []
    assert game.screen == "main_menu"
    assert not game.forbidden and not game.elsewhere
    assert not game.awake


@pytest.mark.parametrize("screen", ["main_menu", "world", "game_menu", "travel_menu"])
def test_a_run_can_start_from_wherever_the_game_already_is(play, screen):
    game, report = play({1: Slot(streak=3), 2: Slot()}, game=dict(running=True, screen=screen))

    assert game.claims == [(1, 4), (2, 1)]
    assert report.errors == []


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


def test_roblox_closing_part_way_ends_the_run_without_hanging(play):
    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=lambda game, _runner: game.at(60, game.close_roblox))

    assert ROBLOX not in game.windows
    assert report.errors
    assert outcomes(report) == {1: "failed", 2: "not_attempted"}
