"""Pausing a run and carrying on, against the pretend game in fake_game.py."""
from datetime import datetime, timezone

import pytest

from fake_game import OTHER_APP, ROBLOX, Slot
from test_whole_runs import input_sent, outcomes, went_perfectly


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
