"""A friend's server code: what goes into DBOG's code field, and what XynClaim does if it's wrong."""
import contextlib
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
    assert game.clipboard in {"", None}


def test_the_code_is_pasted_and_joins_on_the_first_try(play):
    game, report = join(play)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE] and game.letters_typed == 0


def test_it_is_typed_when_the_clipboard_holds_something_else(play):
    game, report = join(play, lambda game: setattr(game, "clipboard", None))

    both_claimed(game, report)
    assert game.codes == [CODE, CODE] and game.letters_typed == 2 * len(CODE)


@pytest.mark.parametrize("letter", range(1, len(CODE) + 1))
def test_a_missing_letter_is_seen_before_joining(play, letter):
    def lose_one(game):
        game.clipboard = None
        game.lost_letters = {letter}

    game, report = join(play, lose_one)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]  # the short one was never sent
    assert f"The code field shows {len(CODE) - 1} of {len(CODE)} letters" in "\n".join(game.lines)


def test_a_paste_that_does_nothing_is_followed_by_typing(play):
    def no_paste(game):
        @contextlib.contextmanager
        def lend(_text):
            yield lambda: True  # but the game finds nothing on it

        game.lend_clipboard = lend

    game, report = join(play, no_paste)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


def fill_in(game, code):
    """DBOG puts the account's own code in the field when the panel opens."""
    real = game._click_server_menu

    def click(x, y):
        worked = real(x, y)
        game.typed = code
        return worked

    game._click_server_menu = click


def test_the_accounts_own_code_never_passes_for_the_friends(play):
    def own_code_and_a_dead_paste(game):
        fill_in(game, "OWN4567")  # as many letters as the friend's
        game.right_code = None  # DBOG would take either
        real = game.lend_clipboard

        @contextlib.contextmanager
        def lend(text):
            with real(text) as still_there:
                game.clipboard = ""
                yield still_there

        game.lend_clipboard = lend

    game, report = join(play, own_code_and_a_dead_paste)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


@pytest.mark.parametrize("key, copies", [("a", 1), ("v", 1), ("a", 2)])
def test_something_copied_just_before_or_after_pasting_is_never_joined_with(play, key, copies):
    copied = "Secret7"  # as many letters as the code

    def copy_something(game):
        game.right_code = None  # DBOG would take it
        real, seen = game.key_down, []

        def key_down(name):
            worked = real(name)
            if name == key and game.screen == "private_panel":
                seen.append(name)
                if len(seen) == copies:
                    game.player_copies(copied)
            return worked

        game.key_down = key_down

    game, report = join(play, copy_something)

    assert game.claims == [(1, 4), (2, 1)] and report.errors == []
    assert set(game.codes) == {CODE}
    assert "Something else was copied" in "\n".join(game.lines)
    assert copied not in "\n".join(game.lines)


def test_what_was_copied_meanwhile_stays_on_the_clipboard(play):
    left = []

    def copy_something(game):
        real = game.lend_clipboard

        @contextlib.contextmanager
        def lend(text):
            with real(text) as still_there:
                game.player_copies("newer")
                yield still_there
            left.append(game.clipboard)

        game.lend_clipboard = lend

    game, report = join(play, copy_something)

    assert game.claims == [(1, 4), (2, 1)] and report.errors == []
    assert set(left) == {"newer"} and set(game.codes) == {CODE}


@pytest.mark.parametrize("pasting", [True, False])
def test_a_wrong_letter_is_refused_and_the_code_entered_again(play, pasting):
    def garble(game):
        game.garbled_entries = 1
        game.clipboard = "" if pasting else None

    game, report = join(play, garble)

    both_claimed(game, report)
    assert game.codes == ["?" + CODE[1:], CODE, CODE]
    assert "DBOG didn't accept the shared code" in "\n".join(game.lines)


@pytest.mark.parametrize("pasting", [True, False])
@pytest.mark.parametrize("delay", [0.3, 1.0, 1.4])
def test_a_slow_code_field_gets_the_time_it_needs(play, pasting, delay):
    def slow(game):
        game.field_delay = delay
        game.clipboard = "" if pasting else None

    game, report = join(play, slow)

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


def test_the_old_code_in_the_field_is_replaced(play):
    game, report = join(play, lambda game: fill_in(game, "OLD123"))

    both_claimed(game, report)
    assert game.codes == [CODE, CODE]


def test_a_dead_code_is_reported_as_refused_and_never_claims(play):
    game, report = join(play, lambda game: setattr(game, "right_code", "another"))

    assert [slot.status for slot in report.slots] == ["server_code_invalid", "not_attempted"]
    assert game.claims == [] and not game.forbidden
    assert set(game.codes) == {CODE} and len(game.codes) == 4  # pasted and typed, before and after the main menu
    assert game.typed == "" and game.clipboard == ""


def test_a_field_that_takes_nothing_is_not_called_a_refused_code(play):
    def deaf(game):
        game.clipboard = None
        game.lost_letters = range(1, 1000)

    game, report = join(play, deaf)

    assert game.codes == [] and game.claims == []
    assert report.slots[0].status == "failed" and "didn't take the whole shared code" in report.errors[0]


def test_letters_that_count_as_fewer_both_ways_are_left_to_dbog(play):
    def touching(game):
        real = game.shot_of

        class Fewer:
            def __init__(self, shot):
                self.shot = shot

            def __getattr__(self, name):
                value = getattr(self.shot, name)
                return max(0, value - 1) if name == "letters" else value

        game.shot_of = lambda image: Fewer(real(image))

    game, report = join(play, touching)

    both_claimed(game, report)


def test_your_own_server_is_joined_without_typing_or_the_clipboard(play):
    def full(game, _runner):
        game.clipboard = None

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup=full)

    assert game.claims == [(1, 4), (2, 1)] and report.errors == [] and game.letters_typed == 0
    assert not [entry for entry in game.trace if entry[1] == "key" and entry[2] in {"ctrl", "a", "v"}]


def field(name=None):
    screen = np.zeros((1080, 1920, 4), dtype=np.uint8)
    if name:
        top, bottom, left, right = vision.CODE_FIELD_AREA
        screen[top:bottom, left:right] = cv2.cvtColor(cv2.imread(str(FIXTURES / name)), cv2.COLOR_BGR2BGRA)
    return screen


def test_real_letters_are_counted_and_dbogs_own_words_are_not():
    assert vision.letters_in_code_field(field("code_field_three_letters.png")) == 3
    assert vision.letters_in_code_field(field("code_field_invalid_code.png")) == 0
    assert vision.letters_in_code_field(field()) == 0


def test_the_text_cursor_and_the_dot_of_an_i_are_not_letters():
    screen = field()
    yellow = (60, 200, 250, 255)
    screen[530:552, 600:612] = yellow
    screen[525:555, 620:622] = yellow  # the text cursor
    screen[536:552, 630:636] = yellow
    screen[528:532, 631:635] = yellow  # an i's dot
    assert vision.letters_in_code_field(screen) == 2
