"""The mouse is moved in the last moment before a press. Restore costs Robux and sits on the same panel as
Claim, and Generate, next to the code field, replaces the owner's server code."""
import ctypes

import pytest

from fake_game import ROBLOX, Slot
from xynclaim import daily_panel, menus

RESTORE, GENERATE, NOWHERE = (1395, 269), (633, 615), (1700, 60)


def moved_away(game, aimed_at, to, seconds, times=3):
    """Whenever the app sends the cursor to one place, it's somewhere else that many seconds later."""
    user32 = ctypes.windll.user32
    real, left = user32.SetCursorPos, [times]

    def on_screen(spot):
        x, y, width, height = game.client(ROBLOX)
        return x + round(spot[0] * width / 1920), y + round(spot[1] * height / 1080)

    def set_cursor(x, y):
        done = real(x, y)
        if (x, y) == on_screen(aimed_at) and left[0]:
            left[0] -= 1
            game.after(seconds, lambda: setattr(game, "cursor", on_screen(to)))
        return done

    user32.SetCursorPos = set_cursor


@pytest.mark.parametrize("to", [RESTORE, NOWHERE])
@pytest.mark.parametrize("seconds", [0.001, 0.03, 0.045, 0.05, 0.054])
def test_claim_is_never_pressed_somewhere_else(play, to, seconds):
    slots = {1: Slot(streak=3, restore=True), 2: Slot()}
    game, report = play(
        slots, setup=lambda game, runner: moved_away(game, daily_panel.CLAIM_BUTTON, to, seconds),
    )

    assert game.forbidden == [] and not [spot for spot in game.stray if spot[0] == "daily"]
    assert game.claims == [(1, 4), (2, 1)] and report.errors == []


def test_generate_is_never_pressed_when_the_window_moves_during_the_last_look_at_the_code(play):
    def setup(game, runner):
        look = runner.check_code_field

        def look_while_the_window_moves(typed):
            look(typed)
            runner.check_code_field = look
            x, y, width, height = game.windows[ROBLOX]
            game.windows[ROBLOX] = (x, y + 71, width, height)  # where Join was is Generate now

        runner.check_code_field = look_while_the_window_moves

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup, access_mode="shared", server_code="Friend1")

    assert game.forbidden == [] and game.claims == [(1, 4), (2, 1)]


@pytest.mark.parametrize("seconds", [0.03, 0.05])
def test_generate_is_never_pressed_instead_of_the_code_field(play, seconds):
    game, report = play(
        {1: Slot(streak=3), 2: Slot()},
        setup=lambda game, runner: moved_away(game, menus.PRIVATE_CODE_FIELD, GENERATE, seconds),
    )

    assert game.forbidden == [] and game.claims == [(1, 4), (2, 1)] and report.errors == []


def test_a_mouse_that_keeps_moving_ends_the_run_without_a_press(play, tmp_path):
    game, report = play(
        {1: Slot(streak=3, restore=True), 2: Slot()},
        setup=lambda game, runner: moved_away(game, daily_panel.CLAIM_BUTTON, RESTORE, 0.05, times=10_000),
    )

    assert game.forbidden == [] and game.claims == []
    assert any("mouse kept being moved" in error for error in report.errors)
    saved = tmp_path / "claim_state.json"
    assert not saved.exists() or "pending_claim" not in saved.read_text(encoding="utf-8")


@pytest.mark.parametrize("window", [(-1920, 0, 1920, 1080), (1920, 40, 1920, 1080)])
def test_a_monitor_on_either_side_still_gets_its_clicks(play, window):
    game, report = play(
        {1: Slot(streak=3, restore=True), 2: Slot()},
        game={"running": True, "screen": "main_menu", "window": window,
              "displays": ((0, 0, 1920, 1080), (-1920, 0, 1920, 1080), (1920, 40, 1920, 1080))},
    )

    assert game.claims == [(1, 4), (2, 1)] and report.errors == [] and not game.forbidden
