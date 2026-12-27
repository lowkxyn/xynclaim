"""A friend's server code: what goes into DBOG's code field, and what XynClaim does if it's wrong."""
from pathlib import Path

import cv2
import numpy as np
import pytest

from fake_game import Slot
from xynclaim import vision

FIXTURES = Path(__file__).parent / "fixtures"
CODE = "Ab-12_z"


def join(play, setup=None, slots=None):
    def prepare(game, runner):
        game.right_code = CODE
        if setup:
            setup(game)

    return play(slots or {1: Slot(streak=3), 2: Slot()}, setup=prepare, access_mode="shared", server_code=CODE)


def both_claimed(game, report):
    assert game.claims == [(1, 4), (2, 1)] and report.errors == []
    assert not game.forbidden and not game.elsewhere
    assert CODE not in "\n".join(game.lines)


def fill_in(game, code, seconds=0.5):
    """DBOG puts the account's own code in the field when the panel opens, or a little later."""
    real = game._click_server_menu

    def click(x, y):
        worked = real(x, y)
        game.after(seconds, lambda: setattr(game, "typed", code))
        return worked

    game._click_server_menu = click


def test_the_code_joins_on_the_first_try(play):
    game, report = join(play)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE] and game.letters_typed == 2 * len(CODE)


@pytest.mark.parametrize("letter", range(1, len(CODE) + 1))
def test_a_missing_letter_is_seen_before_joining(play, letter):
    game, report = join(play, lambda game: setattr(game, "lost_letters", {letter}))

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]  # the short one was never sent
    assert "didn't show the whole shared code" in "\n".join(game.lines)


def test_a_letter_missing_on_both_tries_is_never_joined_with(play):
    def lose_both(game):
        game.lost_letters = {3, 6}  # the first try ends at its third letter
        game.right_code = None  # DBOG would take anything

    game, report = join(play, lose_both)

    both_claimed(game, report)  # after going back to the main menu
    assert set(game.codes) == {CODE}


def test_a_field_that_is_too_short_is_never_joined_with(play):
    def short(game):
        game.field_holds = len(CODE) - 1
        game.right_code = None

    game, report = join(play, short)

    assert game.codes == [] and game.claims == []
    assert "didn't take the whole shared code" in report.errors[0]


def test_the_accounts_own_code_never_passes_for_the_friends(play):
    def own_code(game):
        fill_in(game, "OWN4567")  # as many letters as the friend's
        game.right_code = None  # DBOG would take either

    game, report = join(play, own_code)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


@pytest.mark.parametrize("seconds", [round(0.6 + 0.05 * step, 2) for step in range(60)])
def test_the_accounts_own_code_filled_in_late_is_not_joined_with(play, seconds):
    def own_code(game):
        fill_in(game, "OWN4567", seconds)
        game.right_code = None

    game, report = join(play, own_code)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


def test_a_field_that_changes_before_joining_is_not_joined_with(play):
    def change(game):
        game.right_code = None
        real, changed = game.type_character, []

        def typed(letter):
            real(letter)
            if game.typed == CODE and not changed:
                changed.append(1)
                game.after(0.3, lambda: setattr(game, "typed", "Secret7"))

        game.type_character = typed

    game, report = join(play, change)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


def test_a_field_that_keeps_changing_is_not_called_a_refused_code(play):
    def change(game):
        real = game.type_character

        def typed(letter):
            real(letter)
            if game.typed == CODE:
                game.after(0.3, lambda: setattr(game, "typed", "Secret7"))

        game.type_character = typed

    game, report = join(play, change)

    assert game.codes == [] and game.claims == []
    assert report.slots[0].status == "failed" and "didn't take the whole shared code" in report.errors[0]


def test_letters_typed_by_someone_else_meanwhile_are_not_joined_with(play):
    def someone_types(game):
        game.right_code = None
        real, extra = game.type_character, []

        def typed(letter):
            real(letter)
            if game.letters_typed == 4 and not extra:
                extra.append(1)
                game._field_gets("w")

        game.type_character = typed

    game, report = join(play, someone_types)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


def test_a_wrong_letter_is_refused_and_the_code_entered_again(play):
    game, report = join(play, lambda game: setattr(game, "garbled_entries", 1))

    both_claimed(game, report)
    assert game.codes == ["?" + CODE[1:], CODE, CODE]
    assert "DBOG didn't accept the shared code" in "\n".join(game.lines)


@pytest.mark.parametrize("delay", [0.3, 1.0, 2.5])
def test_a_slow_code_field_gets_the_time_it_needs(play, delay):
    game, report = join(play, lambda game: setattr(game, "field_delay", delay))

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


def test_a_dead_code_is_reported_as_refused_and_never_claims(play):
    game, report = join(play, lambda game: setattr(game, "right_code", "another"))

    assert [slot.status for slot in report.slots] == ["server_code_invalid", "not_attempted"]
    assert game.claims == [] and not game.forbidden
    assert set(game.codes) == {CODE} and len(game.codes) == 4  # twice before and twice after the main menu
    assert game.typed == ""


def test_a_field_that_takes_nothing_is_not_called_a_refused_code(play):
    game, report = join(play, lambda game: setattr(game, "lost_letters", range(1, 1000)))

    assert game.codes == [] and game.claims == []
    assert report.slots[0].status == "failed" and "didn't take the whole shared code" in report.errors[0]


def test_letters_that_touch_still_count(play):
    game, report = join(play, lambda game: setattr(game, "touching_letters", {2, 5, 6}))

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


@pytest.mark.parametrize("letter", range(1, len(CODE) + 1))
def test_a_missing_letter_is_seen_among_letters_that_touch(play, letter):
    def setup(game):
        game.touching_letters = {2, 3, 5, 6}
        game.lost_letters = {letter}
        game.right_code = None  # DBOG would take the short one

    game, report = join(play, setup)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


def test_your_own_server_is_joined_without_typing(play):
    game, report = play({1: Slot(streak=3), 2: Slot()})

    assert game.claims == [(1, 4), (2, 1)] and report.errors == [] and game.letters_typed == 0
    assert not [entry for entry in game.trace if entry[1] == "key" and entry[2] in {"ctrl", "a", "backspace"}]


@pytest.mark.parametrize("deaf", [False, True])
def test_a_stopped_run_only_calls_the_field_clear_when_it_is(play, deaf):
    def stop_while_typing(game, runner):
        real = game.type_character

        def typed(letter):
            real(letter)
            if game.letters_typed == 4:
                game.deaf_to_backspace = deaf
                runner.stop_event.set()

        game.type_character = typed

    game, report = play({1: Slot()}, setup=stop_while_typing, access_mode="shared", server_code=CODE)

    lines = "\n".join(game.lines)
    assert ("Cleared the shared-code field" in lines) is (game.typed == "") is not deaf
    assert any("may still be on DBOG's join panel" in error for error in report.errors) is deaf


def field(name=None):
    screen = np.zeros((1080, 1920, 4), dtype=np.uint8)
    if name:
        top, bottom, left, right = vision.CODE_FIELD_AREA
        screen[top:bottom, left:right] = cv2.cvtColor(cv2.imread(str(FIXTURES / name)), cv2.COLOR_BGR2BGRA)
    return screen


def test_letters_are_counted_and_dbogs_own_words_are_not():
    assert len(vision.letters_in_code_field(field("code_field_three_letters.png"))) == 3
    assert vision.letters_in_code_field(field("code_field_invalid_code.png")) == []
    assert vision.letters_in_code_field(field()) == []


def test_the_text_cursor_and_the_dot_of_an_i_are_not_letters():
    screen = field()
    yellow = (60, 200, 250, 255)
    screen[530:552, 600:612] = yellow
    screen[525:555, 620:622] = yellow  # the text cursor
    screen[536:552, 630:636] = yellow
    screen[528:532, 631:635] = yellow  # an i's dot
    assert vision.letters_in_code_field(screen) == [(160, 172), (190, 196)]


def test_a_letter_drawn_in_two_parts_is_one_letter():
    screen = field()
    for left, right in ((600, 612), (616, 621), (622, 636), (639, 650)):  # a K comes apart like that
        screen[530:552, left:right] = (60, 200, 250, 255)
    assert vision.letters_in_code_field(screen) == [(160, 172), (176, 196), (199, 210)]
