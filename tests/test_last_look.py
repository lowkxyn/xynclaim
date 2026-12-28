"""The game changes in the last moment before a click or a key, with the mouse left alone or not."""
import ast
import ctypes
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np
import pytest

from fake_game import ROBLOX, Slot
from test_core import bare_runner
from test_pausing import ALREADY_OPEN, at_pause, close_roblox, input_sent, moments, resume, stop
from xynclaim import claim_state, errors, game_screen, menus, mouse_keyboard, ocr, paths, roblox_window, vision
from xynclaim.daily_panel import CLAIM_BUTTON, DailyPanel, Offer
from xynclaim.slot_claimer import Visit

FIELD, JOIN, RESTORE = menus.PRIVATE_CODE_FIELD, menus.PRIVATE_JOIN_BUTTON, (1395, 269)
SHARED = {"access_mode": "shared", "server_code": "Friend1"}
OFFERED = {"open": True, "streak": 3, "button": 4}
CLAIMED = {"open": True, "streak": 4, "button": None}
REFUSED = {"open": True, "streak": 3, "button": None, "try_again": True}


class Windows:
    """Keeps the cursor and notes where and when the button went down, and what the game showed then."""

    def __init__(self, clock):
        self.clock = clock
        self.window = roblox_window.RobloxGeometry(100, 0, 0, 1920, 1080)
        self.cursor = (0, 0)
        self.aims = self.packets = self.mouse_moves = 0
        self.takes = 3
        self.pressed, self.times, self.seen = [], [], []

    def GetForegroundWindow(self):
        return 100

    def GetSystemMetrics(self, number):
        return {76: 0, 77: 0, 78: 1920, 79: 1080}[number]

    def SetCursorPos(self, x, y):
        assert self.aims < 3000, "it keeps trying without an end"
        self.cursor = (x, y)
        self.aims += 1
        self.packets = 0
        return True

    def GetCursorPos(self, pointer):
        pointer._obj.x, pointer._obj.y = self.cursor
        return True

    def SendInput(self, count, events, _size):
        taken = self.takes if count == 3 else count
        for event in list(events)[:taken]:
            if event.mi.dwFlags & mouse_keyboard.DirectInput.MOUSEEVENTF_LEFTDOWN:
                self.pressed.append(self.cursor)
                self.times.append(self.clock[0])
                self.seen.append(self.showing())
        self.packets += 1
        if self.packets == 4 and self.mouse_moves:  # right after the cursor was put on the button
            self.mouse_moves -= 1
            self.cursor = RESTORE
        return taken


@pytest.fixture
def rig(monkeypatch, engine_files, fake_clock):
    windows = Windows(fake_clock)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=windows))
    monkeypatch.setattr(roblox_window, "roblox_focused", lambda: True)
    monkeypatch.setattr(roblox_window, "client_geometry", lambda _hwnd: windows.window)
    monkeypatch.setattr(roblox_window, "process_name_at_screen_point", lambda _x, _y: roblox_window.ROBLOX_PROCESS)
    monkeypatch.setattr(game_screen, "roblox_box", lambda _screen: None)
    runner = bare_runner(
        geometry=windows.window, input=mouse_keyboard.DirectInput(windows.window),
        mark_pending_claim=claim_state.mark_pending_claim, _focus_stop_armed=True,
    )
    runner.frame = lambda: OFFERED
    runner.pictures = []

    def grab():
        assert len(runner.pictures) < 5000, "it keeps looking without an end"
        runner.pictures.append(runner.frame())
        return runner.pictures[-1]

    def matches(screen, name):
        if isinstance(screen, str):
            return screen == name, 0.95
        return screen["open"] if name == "daily_rewards" else screen.get(name, False), 0.95

    windows.showing = lambda: runner.frame()
    runner.capture = SimpleNamespace(grab=grab)
    runner.detector.matches.side_effect = matches
    runner.read_streak = lambda screen: screen["streak"]
    runner.read_claim_button = lambda screen: screen["button"]
    runner.says_claimed = lambda _screen: False
    runner.open_slot_select = mock.Mock()
    runner.click_transition = mock.Mock()
    runner.save_diagnostic = mock.Mock(return_value=Path("diagnostic.png"))
    runner.claim = lambda: runner.click_claim_button(1, 4, lambda screen: runner.confirm_claim_day(screen, 4))
    return runner, windows, fake_clock


def pending():
    note = claim_state.read_pending_claim(claim_state.load_claim_state().get("1", {}))
    return note and note.day


# Claim


def panel_picture(name):
    return cv2.imread(str(Path(__file__).parent / "fixtures" / f"daily_panel_2026_{name}.png"))


def test_a_claimed_button_is_known_by_its_colour():
    """The cursor is on the word in this picture, so it can't be read."""
    assert DailyPanel.read_claim_button(panel_picture("claimed")) is None
    assert DailyPanel.says_claimed(panel_picture("claimed"))
    assert not DailyPanel.says_claimed(panel_picture("claim_day1"))


@pytest.mark.parametrize("brighter", [-15, 0, 7, 15, 16, 30, 60])
def test_a_grey_button_counts_as_claimed_on_any_background(brighter):
    def picture(name):
        return np.clip(panel_picture(name).astype(int) + brighter, 0, 255).astype(np.uint8)

    assert DailyPanel.says_claimed(picture("claimed"))
    assert not DailyPanel.says_claimed(picture("claim_day1"))


def test_a_day_that_does_not_follow_the_streak_is_not_claimed(rig):
    runner, windows, _clock = rig
    runner.frame = lambda: dict(OFFERED, streak=4)

    with pytest.raises(errors.UnsafeGameState):
        runner.claim()

    assert windows.pressed == [] and pending() is None


@pytest.mark.parametrize("later", [None, 3])
@pytest.mark.parametrize("wrong_picture", [1, 2])
def test_a_streak_that_once_did_not_fit_the_day_stops_the_claim(rig, wrong_picture, later):
    """The next picture can't be read, or fits again."""
    runner, windows, _clock = rig
    runner.mark_pending_claim = mock.Mock(side_effect=claim_state.mark_pending_claim)
    before = dict(OFFERED, streak=None)
    wrong = dict(OFFERED, streak=4 if wrong_picture == 1 else 6)
    runner.frame = lambda: (
        dict(CLAIMED, streak=5) if windows.pressed
        else before if len(runner.pictures) + 1 < wrong_picture
        else wrong if len(runner.pictures) + 1 == wrong_picture
        else dict(OFFERED, streak=later))

    with pytest.raises(errors.UnsafeGameState, match="doesn't go with Day 4"):
        runner.claim()

    assert windows.pressed == [] and pending() is None and runner.day_misread
    assert runner.mark_pending_claim.call_count == wrong_picture - 1


@pytest.mark.parametrize("then, day", [(dict(OFFERED), 4), (dict(OFFERED, streak=None, button=9), None)])
def test_a_misread_day_is_read_again_on_the_open_panel(rig, then, day):
    """So one bad reading costs neither the claim nor the slot's second try."""
    runner, windows, _clock = rig
    runner.detect_claim_day = lambda screen: screen["button"]
    runner.frame = lambda: dict(OFFERED, button=9) if len(runner.pictures) < 4 else then

    if day is None:
        with pytest.raises(TimeoutError, match="did not settle"):
            runner.settled_daily_screen(runner.frame())
    else:
        assert runner.detect_claim_day(runner.settled_daily_screen(runner.frame())) == day
    assert windows.pressed == []


@pytest.fixture
def misread_run(play, tmp_path, monkeypatch):
    """A whole run on a slot where Day 4 is there to claim, with a click on Day 4 from yesterday that was
    never seen to land. Each reading is what the button and the streak say; the last one stays."""
    monkeypatch.setattr(DailyPanel, "says_claimed", lambda *_: False)  # the pretend game doesn't draw its button

    def start(readings, streak=3, **options):
        def setup(game, _runner):
            real, seen = game.labels, []

            def labels():
                if game.screen != "daily" or game.claims:
                    return real()
                seen.append(1)
                button, shown = readings[min(len(seen), len(readings)) - 1]
                return [(960, 738, f"Claim Day {button}")] * bool(button) + [(490, 740, f"Streak {shown} / 14")] * bool(shown)

            game.labels = labels

        note = {"day": streak + 1, "started_utc": "2026-12-24T00:31:00+00:00"}
        game, report = play({1: Slot(streak=streak)}, setup, saved={"1": {"pending_claim": note}}, **options)
        saved = json.loads((tmp_path / "claim_state.json").read_text(encoding="utf-8")).get("1", {})
        return game, report, saved
    return start


@pytest.mark.parametrize("readings", [
    [(4, 4), (None, 4)],
    [(4, None), (None, 4)],  # the two are never in one picture
    [(4, 3), (4, 3), (None, 4)],
    [(None, 4), (None, 4), (4, None), (None, 4)],
    [(4, 4), (None, 4), (4, 4), (4, None), (None, 4)],
])
@pytest.mark.parametrize("options", [{}, {"max_claim_day": 4}])
def test_a_misread_streak_is_no_proof_that_a_claim_landed(misread_run, readings, options):
    game, report, saved = misread_run(readings, **options)

    assert game.claims == [] and report.slots[0].status == "failed"
    assert saved.keys() == {"pending_claim"} and saved["pending_claim"]["day"] == 4


@pytest.mark.parametrize("settled", [3, 4, 5])
def test_a_streak_that_is_misread_after_the_day_was_known_claims_nothing(misread_run, settled):
    game, _report, saved = misread_run([(4, 3)] * settled + [(None, 4)])

    assert game.claims == [] and "claimed_day" not in saved


@pytest.mark.parametrize("readings", [
    [(4, 4), (4, 3)],
    [(9, 3), (None, 3), (4, None), (4, 3)],
    [(4, 4), (None, 4), (4, 3)],
])
def test_a_day_is_claimed_once_both_can_be_read_again(misread_run, readings):
    game, _report, saved = misread_run(readings)

    assert game.claims == [(1, 4)] and saved["claimed_day"] == 4 and saved["verification"] == "ocr"


@pytest.mark.parametrize("streak", [1, 8])
def test_a_button_that_can_never_be_read_is_still_claimed(misread_run, streak):
    game, _report, saved = misread_run([(None, streak)], streak=streak)

    assert game.claims == [(1, streak + 1)] and saved["claimed_day"] == streak + 1


def test_the_count_starts_again_after_a_misread_day(rig):
    runner, _windows, clock = rig
    runner.frame = lambda: dict(OFFERED, streak=4) if len(runner.pictures) == 2 else OFFERED

    runner.settled_daily_screen(runner.frame())

    assert clock[0] >= 1.4 and runner.day_misread  # misread at 0.6, and then 0.6 seconds from the next picture


def test_a_misread_day_in_one_slot_says_nothing_about_the_next(play, monkeypatch):
    monkeypatch.setattr(DailyPanel, "says_claimed", lambda *_: False)

    def setup(game, runner):
        real = game.labels
        game.labels = lambda: (
            [(960, 738, "Claim Day 4"), (490, 740, "Streak 4 / 14")] if game.screen == "daily" and game.slot == 1
            else [label for label in real() if game.screen != "daily" or "Claim Day" not in label[2]])

    game, _report = play({1: Slot(streak=3), 2: Slot(streak=1)}, setup)

    assert game.claims == [(2, 2)]


@pytest.mark.parametrize("streak, day", [(0, 1), (13, 14), (14, 1), (None, 4)])
def test_a_day_that_follows_the_streak_is_claimed(rig, streak, day):
    runner, windows, _clock = rig
    offered, landed = dict(OFFERED, streak=streak, button=day), dict(CLAIMED, streak=day)
    runner.frame = lambda: landed if windows.pressed else offered

    assert runner.click_claim_button(1, day, lambda screen: runner.confirm_claim_day(screen, day)) is landed
    assert len(windows.pressed) == 1


def test_a_claim_that_was_seen_to_land_stays_landed(rig):
    runner, windows, _clock = rig
    runner.frame = lambda: CLAIMED if len(runner.pictures) == 1 else OFFERED

    with pytest.raises(errors.UnsafeGameState):
        runner.claim()

    assert windows.pressed == [] and pending() is None


@pytest.mark.parametrize("hidden", [False, True])
def test_a_button_that_says_claimed_is_not_pressed_even_if_the_streak_is_old(rig, hidden):
    """The button changes a moment before the streak does."""
    runner, windows, _clock = rig
    offered = panel_picture("claim_day1")
    claimed = offered.copy()
    claimed[700:780, 830:1090] = panel_picture("claimed")[700:780, 830:1090]
    hovered = offered.copy()
    hovered[722:756, 985:1070] = (64, 72, 75)  # still offered, but the cursor hides the day
    runner.detector = vision.VisualDetector()
    for name in ("read_claim_button", "says_claimed", "read_streak"):
        setattr(runner, name, getattr(DailyPanel, name))
    advanced = panel_picture("claimed")

    def frame():
        if windows.pressed or windows.aims > 3:
            return advanced
        return (hovered if hidden else claimed) if windows.aims else offered

    runner.frame = frame

    def claim():
        return runner.click_claim_button(1, 1, lambda screen: runner.confirm_claim_day(screen, 1))

    if hidden:
        assert claim() is advanced and len(windows.pressed) == 1
    else:
        with pytest.raises(errors.UnsafeGameState):
            claim()
        assert windows.pressed == [] and pending() is None


def test_a_streak_that_went_up_beats_a_button_that_still_offers_the_day(rig):
    runner, windows, clock = rig
    landed = dict(CLAIMED, button=4)
    runner.frame = lambda: landed if clock[0] >= 5.3 else OFFERED

    assert runner.claim() is landed
    assert len(windows.pressed) == 1


@pytest.mark.parametrize("changed", [CLAIMED, dict(CLAIMED, button=4), dict(OFFERED, streak=6), dict(OFFERED, open=False), dict(OFFERED, streak=None, button=None)])
@pytest.mark.parametrize("mouse_moves", [0, 1])
def test_the_first_click_needs_the_offer_it_started_with(rig, changed, mouse_moves):
    runner, windows, _clock = rig
    windows.mouse_moves = mouse_moves
    runner.frame = lambda: changed if windows.aims else OFFERED

    with pytest.raises((errors.UnsafeGameState, errors.FocusLost)):
        runner.claim()

    assert windows.pressed == [] and pending() is None
    assert runner.day_misread == (changed["streak"] in {4, 6} and changed["open"])


@pytest.mark.parametrize("mouse_moves", [0, 60])
def test_a_claim_that_lands_while_the_note_is_saved_is_not_pressed(rig, mouse_moves):
    runner, windows, clock = rig
    windows.mouse_moves = mouse_moves
    lands = []

    def slow_save(*args):
        claim_state.mark_pending_claim(*args)
        clock[0] += 2
        lands.append(clock[0]) if not windows.mouse_moves else None

    runner.mark_pending_claim = slow_save
    runner.frame = lambda: CLAIMED if lands else OFFERED

    with pytest.raises((errors.UnsafeGameState, errors.FocusLost)):
        runner.claim()

    assert windows.pressed == [] and pending() is None


def test_a_claim_that_lands_while_a_line_is_logged_is_not_pressed_again(rig):
    runner, windows, clock = rig

    def slow_log(message):
        if "still offered" in message:
            clock[0] += 1

    runner.log = slow_log
    runner.frame = lambda: CLAIMED if clock[0] >= 6.1 else OFFERED

    assert runner.claim() is CLAIMED
    assert len(windows.pressed) == 1


@pytest.mark.parametrize("lands", [4.8, 5.3, 5.5, 5.8, 5.9, 6.0, 6.15, 6.4])
@pytest.mark.parametrize("mouse_moves", [0, 8])
def test_a_claim_that_lands_late_counts_and_is_not_pressed_again(rig, lands, mouse_moves):
    runner, windows, clock = rig

    def frame():
        if clock[0] >= 5.7 and mouse_moves and len(windows.pressed) == 1 and not windows.times[1:]:
            windows.mouse_moves = mouse_moves if clock[0] < lands else 0
        return CLAIMED if clock[0] >= lands else OFFERED

    runner.frame = frame

    assert runner.claim() is CLAIMED
    assert len(windows.pressed) == 1 or windows.times[1] < lands


@pytest.mark.parametrize("glitch", [dict(OFFERED, open=False), dict(OFFERED, button=None), dict(OFFERED, streak=None, button=None)])
@pytest.mark.parametrize("since", [5.0, 5.6, 5.8, 5.95])
def test_one_bad_picture_does_not_lose_the_second_click(rig, glitch, since):
    runner, windows, clock = rig
    shown = []

    def frame():
        if len(windows.pressed) == 2:
            return CLAIMED
        if clock[0] >= since and not shown:
            shown.append(True)
            return glitch
        return OFFERED

    runner.frame = frame

    assert runner.claim() is CLAIMED
    assert len(windows.pressed) == 2


def test_a_claim_that_never_lands_ends_after_two_clicks(rig):
    runner, windows, clock = rig

    with pytest.raises(errors.UnsafeGameState, match="never advanced"):
        runner.claim()

    assert len(windows.pressed) == 2 and pending() == 4 and clock[0] < 30


@pytest.mark.parametrize("moves", [75, 10_000])
@pytest.mark.parametrize("save_takes", [0, 2])
def test_nothing_is_pressed_once_the_mouse_was_moved_for_too_long(rig, moves, save_takes):
    runner, windows, clock = rig
    windows.mouse_moves = moves
    runner.mark_pending_claim = lambda *args: (
        claim_state.mark_pending_claim(*args), clock.__setitem__(0, clock[0] + (save_takes if clock[0] > 29 else 0)))

    try:
        runner.frame = lambda: CLAIMED if windows.pressed else OFFERED
        runner.claim()
    except errors.FocusLost as error:
        assert "kept being moved" in str(error) and pending() is None

    assert all(when < 30.5 for when in windows.times)


def test_a_mouse_moved_while_the_picture_is_looked_at_is_aimed_again(rig):
    runner, windows, _clock = rig

    def frame():
        if windows.aims == 1:
            windows.cursor = RESTORE
        return CLAIMED if windows.pressed else OFFERED

    runner.frame = frame

    runner.claim()

    assert windows.pressed == [CLAIM_BUTTON] and windows.aims == 2


def test_nothing_is_pressed_under_a_message_from_roblox(rig, monkeypatch):
    runner, windows, _clock = rig
    monkeypatch.setattr(game_screen, "roblox_box", lambda _screen: "Disconnected")

    assert not runner.click(*CLAIM_BUTTON, lambda _screen: True)
    assert windows.pressed == []


def test_a_window_that_moves_in_the_last_moment_leaves_no_note_of_a_claim(rig):
    runner, windows, _clock = rig

    def frame():
        if windows.aims:
            windows.window = roblox_window.RobloxGeometry(100, -435, 469, 1920, 1080)
        return OFFERED

    runner.frame = frame

    with pytest.raises(RuntimeError, match="geometry"):
        runner.claim()

    assert windows.pressed == [] and pending() is None


@pytest.mark.parametrize("taken, note", [(0, None), (1, None), (2, 4)])
def test_a_claim_is_only_noted_if_the_button_went_down(rig, taken, note):
    runner, windows, _clock = rig
    windows.takes = taken

    with pytest.raises(RuntimeError, match="accepted only"):
        runner.claim()

    assert pending() == note


def test_a_picture_that_took_too_long_is_not_trusted(rig):
    runner, windows, clock = rig
    read = runner.read_claim_button

    def slow(screen):
        clock[0] += 2 if windows.aims else 0
        return read(screen)

    runner.read_claim_button = slow

    with pytest.raises(errors.UnsafeGameState, match="something else"):
        runner.claim()

    assert windows.pressed == [] and pending() is None


@pytest.mark.parametrize("every_time", [False, True])
def test_the_time_for_one_claim_does_not_start_over(rig, every_time):
    """Saving the note takes longer than a pause between two different clicks."""
    runner, windows, clock = rig
    windows.mouse_moves = 10_000 if every_time else 50

    def slow_save(*args):
        claim_state.mark_pending_claim(*args)
        clock[0] += 13 if every_time or windows.aims == 50 else 0

    runner.mark_pending_claim = slow_save
    runner.frame = lambda: CLAIMED if windows.pressed else OFFERED

    with pytest.raises((errors.UnsafeGameState, errors.FocusLost)):
        runner.claim()

    assert windows.pressed == [] and pending() is None and clock[0] < 60


@pytest.mark.parametrize("save_takes, clicks", [(20, 2), (24.5, 1), (29, 1)])
@pytest.mark.parametrize("lands", [False, True])
def test_the_second_click_has_the_same_time_limit(rig, save_takes, clicks, lands):
    """The claim is still watched after that, because the first click may have worked."""
    runner, windows, clock = rig

    def slow_save(*args):
        claim_state.mark_pending_claim(*args)
        clock[0] += save_takes

    runner.mark_pending_claim = slow_save
    runner.frame = lambda: CLAIMED if lands and windows.times and clock[0] > windows.times[0] + 8 else OFFERED

    if lands:
        assert runner.claim() is CLAIMED
    else:
        with pytest.raises(errors.UnsafeGameState, match="never advanced"):
            runner.claim()

    assert len(windows.pressed) == clicks and all(when < 30 for when in windows.times)


def test_the_second_click_is_too_late_on_its_own_last_picture(rig):
    runner, windows, clock = rig
    runner.log = mock.Mock()
    began = []

    def slow_save(*args):
        claim_state.mark_pending_claim(*args)
        clock[0] += 23.3

    runner.mark_pending_claim = slow_save

    def frame():
        if windows.aims == 5:  # the first click, three looks for Try Again, and now the second click
            began.append(clock[0])
            clock[0] = max(clock[0], 30.1)
        return OFFERED

    runner.frame = frame

    with pytest.raises(errors.UnsafeGameState, match="never advanced"):
        runner.claim()

    assert 29 < began[0] < 30 and len(windows.pressed) == 1
    assert windows.aims == 5 and runner.log.call_count == 1  # it isn't aimed again once the time is up


def test_a_slot_that_ran_out_of_time_gets_no_click(rig):
    runner, windows, clock = rig
    runner._slot_ends_at = 600
    clock[0] = 599.95

    with pytest.raises(errors.TookTooLong):
        runner.claim()

    assert windows.pressed == [] and pending() is None


# Try Again


@pytest.mark.parametrize("streak", [None, 4, 6])
def test_try_again_needs_the_old_streak(rig, streak):
    runner, windows, _clock = rig
    runner.frame = lambda: dict(REFUSED, streak=streak)

    runner.press_try_again(Offer(1, 4, 3), 0)

    assert windows.pressed == []


def test_try_again_needs_the_daily_panel(rig):
    runner, windows, _clock = rig
    runner.frame = lambda: dict(REFUSED, open=False) if windows.pressed else OFFERED

    with pytest.raises(errors.UnsafeGameState):
        runner.claim()

    assert len(windows.pressed) == 1


def test_words_that_come_and_go_do_not_keep_a_slot_busy(rig):
    runner, windows, clock = rig

    def frame():
        if not windows.pressed:
            return OFFERED
        return REFUSED if len(runner.pictures) % 5 < 2 else dict(REFUSED, try_again=False)

    runner.frame = frame

    with pytest.raises((errors.ClaimRefused, errors.UnsafeGameState)):
        runner.claim()

    assert clock[0] < 120 and set(windows.pressed) == {CLAIM_BUTTON}


def test_a_claim_that_lands_while_try_again_is_looked_for_counts(rig):
    runner, windows, _clock = rig
    offer = Offer(1, 4, 3)
    runner.frame = lambda: CLAIMED

    assert runner.offers_try_again(offer) is False
    assert offer.landed is CLAIMED and windows.pressed == []


def test_try_again_is_not_pressed_once_the_claim_landed(rig):
    runner, windows, _clock = rig
    offer = Offer(1, 4, 3)
    runner.frame = lambda: REFUSED if not runner.pictures else CLAIMED

    runner.press_try_again(offer, 0)

    assert offer.landed is CLAIMED and windows.pressed == []


# The private server panel


@pytest.mark.parametrize("clicks_before", [0, 1])
def test_a_panel_that_closes_gets_no_click(rig, clicks_before):
    runner, windows, _clock = rig
    runner.frame = lambda: "world" if len(windows.pressed) == clicks_before and windows.aims > clicks_before else "private_panel"

    with pytest.raises((errors.UnsafeGameState, TimeoutError)):
        runner.join_private_server()

    assert len(windows.pressed) == clicks_before


def test_a_join_that_works_late_is_seen_at_once(rig):
    runner, windows, clock = rig
    runner.frame = lambda: "private_panel" if clock[0] <= 15.8 else "world"

    assert runner.press_join(runner.wait_for_the_join) is True
    assert len(windows.pressed) == 1 and clock[0] < 18


def test_a_panel_that_comes_and_goes_ends_the_join(rig):
    runner, windows, clock = rig
    runner.frame = lambda: "private_panel" if len(runner.pictures) % 2 else "blank"

    with pytest.raises(errors.UnsafeGameState):
        runner.press_join(runner.wait_for_the_join)

    assert windows.pressed == [] and clock[0] < 60


@pytest.fixture
def typing(rig, monkeypatch):
    runner, windows, clock = rig
    keys, shown = [], []
    for name, value in SHARED.items():
        setattr(runner, name, value)
    monkeypatch.setattr(mouse_keyboard, "pydirectinput", mock.Mock(press=lambda key: keys.append(key) or shown.clear()))
    runner.input._send_unicode_character = lambda letter: (
        keys.append(letter), shown.append((20 * len(shown), 20 * len(shown) + 12)))
    monkeypatch.setattr(vision, "letters_in_code_field", lambda _screen: list(shown))
    return runner, windows, clock, keys


@pytest.mark.parametrize("keys_before", range(9))
def test_no_key_is_sent_once_the_panel_is_gone(typing, keys_before):
    """Ctrl+A, Backspace and then the seven letters."""
    runner, windows, _clock, keys = typing
    runner.frame = lambda: "world" if windows.pressed and len(keys) >= keys_before else "private_panel"

    with pytest.raises((errors.UnsafeGameState, errors.JoinCodeRejected, TimeoutError)):
        runner.join_private_server()

    assert len(keys) == keys_before and windows.pressed == [FIELD]


@pytest.mark.parametrize("change", ["slow picture", "moved window", "stop"])
def test_no_letter_is_typed_when_something_changed_during_its_picture(typing, monkeypatch, change):
    runner, windows, clock, keys = typing

    def look(_screen):
        if change == "slow picture":
            clock[0] += 2
        elif change == "moved window":
            windows.window = roblox_window.RobloxGeometry(100, 40, 40, 1920, 1080)
        else:
            runner.stop_event.set()
        return True

    try:
        assert not runner.type_letter("X", look)
    except RuntimeError as error:
        assert "geometry" in str(error)
    except errors.RunStopped:
        pass

    assert keys == []


def test_a_code_field_that_comes_and_goes_ends_the_typing(typing):
    runner, windows, clock, _keys = typing
    runner.frame = lambda: "private_panel" if len(runner.pictures) % 7 else "blank"

    with pytest.raises((RuntimeError, TimeoutError)):
        runner.join_private_server()

    assert clock[0] < 300 and JOIN not in windows.pressed


@pytest.mark.parametrize("fallback", [True, False])
@pytest.mark.parametrize("moves", [1, 100])
def test_no_public_server_while_the_code_may_still_be_in_the_field(typing, fallback, moves):
    runner, windows, _clock, keys = typing
    runner.allow_public_fallback, runner._shared_code_may_be_visible = fallback, True
    windows.mouse_moves = moves
    runner.frame = lambda: "world" if (960, 910) in windows.pressed else "private_panel"
    runner.open_private_slot = mock.Mock(side_effect=lambda _slot: (_ for _ in ()).throw(runner.join_rejected()))
    visit = Visit(1, 0)

    if moves == 1 and fallback:  # only delayed, so the field is empty by now
        runner.enter_server(visit)
        assert windows.pressed == [FIELD, (960, 910)] and keys == ["a", "backspace"]
        assert visit.server_route == "public_fallback" and not runner._shared_code_may_be_visible
    else:
        with pytest.raises((errors.JoinCodeRejected, errors.FocusLost)):
            runner.enter_server(visit)
        assert (960, 910) not in windows.pressed and runner._shared_code_may_be_visible is (moves == 100)


def test_no_public_server_when_the_code_field_cannot_be_emptied(typing, monkeypatch):
    runner, windows, _clock, _keys = typing
    runner.allow_public_fallback, runner._shared_code_may_be_visible = True, True
    monkeypatch.setattr(vision, "letters_in_code_field", lambda _screen: [(0, 12)])
    runner.frame = lambda: "private_panel"
    runner.open_private_slot = mock.Mock(side_effect=lambda _slot: (_ for _ in ()).throw(runner.join_rejected()))

    with pytest.raises(errors.JoinCodeRejected):
        runner.enter_server(Visit(1, 0))

    assert set(windows.pressed) == {FIELD}


def test_one_odd_picture_does_not_mean_the_code_field_is_gone(typing):
    runner, windows, _clock, _keys = typing
    runner._shared_code_may_be_visible = True
    runner.frame = lambda: "blank" if len(runner.pictures) == 0 else "private_panel"

    runner.clear_visible_shared_code()

    assert windows.pressed == [FIELD] and not runner._shared_code_may_be_visible


# Other screens


@pytest.mark.parametrize("menu", menus.EVERY_SCREEN)
@pytest.mark.parametrize("mouse_moves", [0, 1])
def test_the_title_click_never_lands_on_a_menu(rig, menu, mouse_moves):
    runner, windows, _clock = rig
    windows.mouse_moves = mouse_moves
    runner.frame = lambda: menu if windows.aims else "title"

    if menu == "main_menu":
        runner.wait_for_main_menu(4)
    else:
        with pytest.raises(TimeoutError):
            runner.wait_for_main_menu(4)

    assert windows.pressed == []


@pytest.mark.parametrize("then", ["world", "blank"])
def test_a_menu_that_comes_and_goes_ends_the_click(rig, then):
    runner, windows, clock = rig
    runner.frame = lambda: "travel_menu" if len(runner.pictures) % 2 == 0 else then

    with pytest.raises(errors.UnsafeGameState, match="something else"):
        runner.click_until_gone(*menus.TRAVEL_MAIN_MENU, "travel_menu", 1)

    assert windows.pressed == [] and clock[0] < 40


def test_clicks_left_out_long_ago_do_not_count(rig):
    runner, windows, clock = rig
    runner.frame = lambda: "travel_menu"
    for _ in range(8):
        windows.mouse_moves = 1
        assert runner.click(*JOIN, runner.showing("travel_menu")) is False
        clock[0] += 13  # the run found what it wanted and went on

    assert runner.click(*JOIN, runner.showing("travel_menu")) is True


# Whole runs


@pytest.mark.parametrize("lands", [4.8, 5.3, 5.7, 5.85, 6.0, 6.15, 7.0])
def test_a_late_claim_is_counted_in_a_whole_run(play, tmp_path, lands):
    def setup(game, _runner):
        click, presses = game._click_daily, []

        def clicked(x, y):
            if (x, y) == CLAIM_BUTTON:
                presses.append(game.button)
                if len(presses) == 1:
                    game.after(lands, game._accept_claim)
                assert game.button != "claimed"
            return click(x, y)

        game._click_daily = clicked

    game, report = play({1: Slot(streak=3, dead_clicks=1)}, setup, game=ALREADY_OPEN)

    assert game.claims == [(1, 4)] and report.errors == []
    assert report.slots[0].status == "claimed_verified"
    assert "pending_claim" not in (tmp_path / "claim_state.json").read_text(encoding="utf-8")


def test_a_slot_ends_when_its_time_is_up_and_the_next_one_goes_on(play):
    """Every small wait is fine by itself, but together they'd go on forever."""
    def setup(game, runner):
        matches = runner.detector.matches

        def flicker(screen, name):
            if name == "world" and game.slot == 1 and runner._slot_ends_at is not None:
                return False, 0.0
            return matches(screen, name)

        runner.detector.matches = flicker
        real = runner.find_daily_panel
        runner.find_daily_panel = lambda patience: endless(runner) if game.slot == 1 else real(patience)

    def endless(runner):
        while True:
            runner.screenshot()
            game_screen.time.sleep(1)

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup, game=ALREADY_OPEN)

    assert [slot.status for slot in report.slots] == ["failed", "claimed_verified"]
    assert "took more than" in report.slots[0].detail
    assert report.total_seconds < game_screen.SLOT_SECONDS + 200


@pytest.mark.parametrize("when", ["before", "while it opens", "while the window settles"])
def test_a_roblox_you_opened_yourself_needs_your_yes(play, when):
    """The run opened its Roblox itself, and RESUME would open it again. But another one is there by then."""
    def swap(game, runner):
        name = "wait_until_window_settles" if when == "while the window settles" else "ensure_roblox_window"
        real = getattr(runner, name)

        def step(*args, **options):
            setattr(runner, name, real)
            if when == "while the window settles":
                game.close_roblox()
            if when == "while it opens":
                launching = runner.roblox_running
                runner.roblox_running = lambda: game.open_roblox() or setattr(runner, "roblox_running", launching) or launching()
            else:
                game.open_roblox()
            return real(*args, **options)

        setattr(runner, name, step)
        resume(game, runner)

    game, report = play({1: Slot(streak=3), 2: Slot()}, at_pause((300, close_roblox), (400, swap), (800, resume)))

    assert not input_sent(game, 460, 800)
    assert len(moments(game, "This isn't the Roblox the run was using")) == 1
    assert game.claims == [(1, 4), (2, 1)] and report.errors == []


@pytest.mark.parametrize("later", [0, 20])
def test_the_roblox_you_said_yes_to_is_not_replaced_while_it_opens(play, monkeypatch, later):
    """RESUME opens Roblox itself. That one doesn't come to the front and closes, and another one opens."""
    def closes(game, runner):
        real = roblox_window.focus_roblox

        def focus(hwnd):
            if runner.confirmed_roblox != 4243:
                return real(hwnd)
            monkeypatch.setattr(roblox_window, "focus_roblox", real)
            game.close_roblox()
            game.after(later, game.open_roblox) if later else game.open_roblox()
            return False

        monkeypatch.setattr(roblox_window, "focus_roblox", focus)
        resume(game, runner)

    game, report = play({1: Slot(streak=3), 2: Slot()},
                        at_pause((300, close_roblox), (400, closes), (600, resume), (800, resume)))

    assert len(moments(game, "This isn't the Roblox the run was using")) == 1
    assert not input_sent(game, 420, 800 if later else 600)  # the first RESUME after the question is the yes
    assert game.claims == [(1, 4), (2, 1)] and report.errors == []


@pytest.mark.parametrize("when", ["ensure_roblox_window", "wait_until_window_settles"])
def test_the_roblox_a_run_starts_with_is_not_replaced(play, monkeypatch, when):
    def setup(game, runner):
        def swap():
            game.close_roblox()
            game.open_roblox()

        if when == "wait_until_window_settles":
            settle = runner.wait_until_window_settles

            def swap_first(*args):
                runner.wait_until_window_settles = settle
                swap()
                settle(*args)

            runner.wait_until_window_settles = swap_first
        else:
            focus = roblox_window.focus_roblox

            def fail_once(_hwnd):
                monkeypatch.setattr(roblox_window, "focus_roblox", focus)
                swap()
                return False

            monkeypatch.setattr(roblox_window, "focus_roblox", fail_once)

    game, report = play({1: Slot(streak=3)}, setup, game=ALREADY_OPEN)

    assert game.claims == [] and not input_sent(game, 0, 10_000)
    assert "Roblox closed" in report.errors[0]


@pytest.mark.parametrize("settled_before", [False, True])
def test_a_roblox_the_run_opened_may_only_start_over_until_it_settled(play, settled_before):
    """Roblox can replace its window, and at the first launch also itself, before it's ready."""
    def setup(game, runner):
        settle, times = runner.wait_until_window_settles, []

        def swap(*args, **options):
            times.append(1)
            if len(times) == 1 + settled_before:
                game.close_roblox()
                game.open_roblox()
            settle(*args, **options)

        runner.wait_until_window_settles = swap

    game, report = play({1: Slot(streak=3)}, setup)

    if settled_before:
        assert game.claims == [] and "Roblox closed" in report.errors[0]
    else:
        assert game.claims == [(1, 4)] and report.errors == []


def test_a_roblox_you_opened_yourself_is_left_alone_without_a_yes(play):
    def swap(game, runner):
        game.open_roblox()
        resume(game, runner)

    game, _report = play({1: Slot(streak=3), 2: Slot()}, at_pause((300, close_roblox), (400, swap), (800, stop)))

    assert game.claims == [(1, 4)] and not input_sent(game, 400, 800)


# A friend's server code


def test_a_diagnostic_picture_does_not_show_a_message_with_the_code(rig, engine_files):
    runner, _windows, _clock = rig
    runner.access_mode = "shared"
    runner.save_diagnostic = game_screen.GameScreen.save_diagnostic.__get__(runner)

    saved = runner.save_diagnostic(np.full((1080, 1920, 3), 200, np.uint8), "slot failure")

    picture = cv2.imread(str(paths.REPORT_DIR / saved.name))
    assert not picture[55:215, 640:1290].any() and picture[300:400].all()


# Nothing presses another way


def test_there_is_only_one_place_that_presses():
    """Every click goes through GameScreen.click and every letter through type_letter, and both take a look."""
    found, calls = set(), []
    for path in sorted(Path(menus.__file__).parent.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
            for node in ast.walk(function):
                if isinstance(node, ast.Attribute):
                    sends = node.attr in {
                        "MOUSEEVENTF_LEFTDOWN", "SendInput", "_send_mouse_events", "_send_unicode_character",
                        "mouse_event", "mouseDown", "PostMessageW", "SendMessageW",
                    }
                    on_input = isinstance(node.value, ast.Attribute) and node.value.attr == "input"
                    if sends or (on_input and node.attr in {"click", "type_letter", "empty_field"}):
                        found.add((path.stem, function.name, node.attr))
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "click":
                    calls.append(node)
                    assert len(node.args) >= (2 if isinstance(node.args[0], ast.Starred) else 3), f"{path.name}:{node.lineno}"
    assert calls
    assert found == {
        ("mouse_keyboard", "_aim", "_send_mouse_events"),
        ("mouse_keyboard", "_send_mouse_events", "MOUSEEVENTF_LEFTDOWN"),
        ("mouse_keyboard", "_send_mouse_events", "SendInput"),
        ("mouse_keyboard", "_send_unicode_character", "SendInput"),
        ("mouse_keyboard", "click", "MOUSEEVENTF_LEFTDOWN"),
        ("mouse_keyboard", "click", "_send_mouse_events"),
        ("mouse_keyboard", "type_letter", "_send_unicode_character"),
        ("game_screen", "click", "click"),
        ("game_screen", "empty_field", "empty_field"),
        ("game_screen", "type_letter", "type_letter"),
        ("pc_settings", "keep_display_awake", "mouse_event"),  # moves the mouse one pixel
        ("roblox_session", "close_roblox", "PostMessageW"),  # asks Roblox to close
        ("window_icon", "set_window_icons", "SendMessageW"),  # the app's own window
    }
