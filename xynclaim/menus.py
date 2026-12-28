"""Get from the main menu into a slot's private server, and back."""
from __future__ import annotations

import time
from typing import Callable

import numpy as np

from xynclaim import roblox_window, vision
from xynclaim.errors import (
    FocusLost, JoinCodeRejected, LookAgain, RobloxClosed, RunStopped, SlotUnavailable, UnsafeGameState,
)
from xynclaim.game_screen import POLL_INTERVAL, TRANSITION_GRACE_SECONDS, GameScreen

# Right end of Back: Roblox's chat window can cover the middle (its Friends tab).
DAILY_BACK_BUTTON = (500, 820)
PLAY_BUTTON = (956, 886)
DESTINATION_NORTH_EARTH = (940, 270)
PRIVATE_CODE_FIELD = (633, 540)
# Added by DBOG's 25 Oct 2026 (Paths 2) update, under Generate; Enter no longer joins.
PRIVATE_JOIN_BUTTON = (633, 686)
Letters = list[tuple[int, int]]  # where each letter in the code field starts and ends
LETTER_SHOWS_SECONDS = 3.0
# The field is empty for a moment while a join closes the panel, too.
CODE_REFUSED_SECONDS = 1.5
ENTER_CODE_SECONDS = 60.0  # for all tries together
PANEL_GONE_SECONDS = 1.0  # one odd picture doesn't mean that the join panel is gone
MENU_TRAVEL_TAB = (34, 598)
TRAVEL_MAIN_MENU = (146, 484)
# The new title sequence (loading art, then "Press Any Button") can take ~2.5 min.
MAIN_MENU_TIMEOUT = 180.0
EVERY_SCREEN = (
    "main_menu", "slot_select", "server_menu", "private_panel", "world", "daily_rewards", "game_menu", "travel_menu",
)


def text_width(letters: Letters) -> int:
    return letters[-1][1] - letters[0][0] if letters else 0


def one_letter_longer(before: Letters, now: Letters) -> bool:
    """Whether a letter came in after what was there. Two letters may touch now and not before, or the
    other way round, so only the starts both have are compared."""
    if not before or not now:
        return bool(now)
    width = text_width(before)
    were = [start - before[0][0] for start, _end in before]
    are = [start - now[0][0] for start, _end in now if start - now[0][0] < width]
    fewer, more = sorted((were, are), key=len)
    return text_width(now) >= width + 3 and all(min(abs(x - y) for y in more) <= 3 for x in fewer)


class CodeNotShown(Exception):
    """The code field doesn't show the whole shared code, and nothing else."""


class Menus(GameScreen):
    """The way through DBOG's menus."""

    def wait_for_main_menu(self, timeout: float = MAIN_MENU_TIMEOUT) -> None:
        self.wait_for("main_menu", timeout, self.title_presser())

    def title_presser(self) -> Callable[[np.ndarray], None]:
        """Something to do on every look while waiting for a menu.

        DBOG's title screen ("Press Any Button To Continue") waits for input, so it clicks the
        middle every 2 s, unless the picture shows a place where that would do something else.
        """
        click_count = 0
        next_click = 1.0
        start = self.clock()

        def press_through_title(screen: np.ndarray) -> None:
            nonlocal click_count, next_click
            elapsed = self.clock() - start
            if self.shows(screen, *EVERY_SCREEN):
                # The title is known only by nothing else being there, and one odd picture looks the same.
                next_click = elapsed + 2.0
                return
            if elapsed >= next_click:
                # Non-fatal here: while the game is still coming up the foreground
                # window flickers, so a skipped click just waits for the next poll.
                if not roblox_window.roblox_focused():
                    return
                if click_count == 0:
                    self.log("Pressing through DBOG's title screen")
                self.click(960, 540, lambda screen: not self.shows(screen, *EVERY_SCREEN))
                click_count += 1
                next_click = elapsed + 2.0

        return press_through_title

    @staticmethod
    def slot_point(slot: int) -> tuple[int, int]:
        """Slot card centre in the 2x6 "Select a slot" grid (row-major)."""
        column = (slot - 1) % 2
        row = (slot - 1) // 2
        return (715 if column == 0 else 1200), 330 + row * 122

    def open_slot_select(self, timeout: float = 25.0) -> None:
        """Click Play as soon as DBOG makes the main menu interactive."""
        deadline = self.clock() + timeout
        attempts = 0
        while self.clock() < deadline:
            screen = self.screenshot()
            slot_select_ready, _ = self.detector.matches(screen, "slot_select")
            if slot_select_ready:
                return
            main_menu_ready, _ = self.detector.matches(screen, "main_menu")
            if not main_menu_ready:
                if attempts == 0:
                    try:
                        self.wait_for("main_menu", min(5.0, deadline - self.clock()))
                    except TimeoutError:
                        raise UnsafeGameState(
                            "Neither main_menu nor slot_select was visible while opening Play"
                        )
                else:
                    time.sleep(POLL_INTERVAL)
                continue
            if not self.click(*PLAY_BUTTON, self.showing("main_menu")):
                continue
            attempts += 1
            remaining = deadline - self.clock()
            if remaining <= 0:
                break
            # The menu draws a few seconds before Play accepts input; re-clicking
            # quickly is harmless and saves waiting out a long timeout.
            try:
                self.wait_for("slot_select", min(1.5, remaining))
                return
            except TimeoutError:
                if attempts == 4:
                    self.log("Play is still enabling — retrying while it loads")
        raise TimeoutError("Play didn't become interactive within 25 seconds")

    def open_private_slot(self, slot: int) -> None:
        if slot > self.configured_slot_count:
            raise SlotUnavailable(
                f"Slot {slot} is above the configured {self.configured_slot_count}-slot limit"
            )
        self.open_slot_select()
        try:
            # The first click only previews the slot; the second one picks it. The
            # screen is blank while the destination list loads, so wait for it
            # instead of treating the blank frame as unsafe.
            self.click_transition(
                *self.slot_point(slot), "server_menu", 0.8, "slot_select"
            )
        except TimeoutError as error:
            # The final pick can leave a blank frame for longer than 0.8 s while the
            # destination list loads, so wait without clicking before judging it.
            try:
                self.wait_for("server_menu", TRANSITION_GRACE_SECONDS)
            except TimeoutError:
                screen = self.screenshot()
                still_on_slots, _ = self.detector.matches(screen, "slot_select")
                if still_on_slots:
                    raise SlotUnavailable(
                        f"Slot {slot} stayed unavailable after selection; it may be empty, "
                        "unused, locked, or unpurchased"
                    ) from error
                raise UnsafeGameState(
                    f"Slot {slot} opened an unrecognized screen instead of the server menu"
                ) from error
        self.join_private_server()

    def join_private_server(self) -> None:
        """From the destination list or the join panel into the server, with the slot that's picked."""
        # Destination list -> North Earth opens "Join a private server" / "Join a friend".
        self.click_transition(
            *DESTINATION_NORTH_EARTH, "private_panel", 8.0, "server_menu"
        )
        time.sleep(0.5)

        if self.access_mode == "shared":
            self.join_with_shared_code()
        else:
            # DBOG fills in the owner's own code. Generate is never clicked: it would replace that code.
            while not self.click(*PRIVATE_CODE_FIELD, self.showing("private_panel")):
                self.wait_for("private_panel", 8.0)
            self.press_join(self.wait_for_the_join)
        self._shared_code_may_be_visible = False

    def join_rejected(self) -> JoinCodeRejected:
        """What to raise when DBOG doesn't let the run in. A friend's code is taken off the screen."""
        screen = self.screenshot()
        diagnostic = self.save_diagnostic(screen, "join_rejected")
        if self.access_mode == "shared":
            message = (
                "The shared server code was rejected or the join wasn't accepted. "
                "It may be invalid, manually regenerated, or tied to an owner who lost "
                "private-network access."
            )
            try:
                if self._shared_code_may_be_visible:
                    self.clear_visible_shared_code()
            except (FocusLost, RobloxClosed, RunStopped):
                raise
            except Exception as error:
                self.log(f"The code field couldn't be cleared: {error}")
        else:
            message = (
                "DBOG didn't accept the auto-filled private server code. "
                "Create or select a private network in-game, then try again."
            )
        return JoinCodeRejected(f"{message} Diagnostic: {diagnostic.name}")

    def press_join(self, wait: Callable[[], bool], look: Callable[[np.ndarray], bool] | None = None) -> bool:
        """Press Join Server, twice if needed, and return what wait says about it."""
        attempt = 0
        tried = False
        try:
            while True:
                time.sleep(0.4)
                if tried:
                    try:
                        screen, _ = self.wait_for(("private_panel", "world", "daily_rewards"), 8.0)
                    except TimeoutError:
                        screen = None
                    if screen is None or not self.shows(screen, "private_panel"):
                        if attempt:
                            return True  # the first click worked after all, only slowly
                        raise UnsafeGameState("The private server panel was gone before Join Server was clicked")
                tried = True
                if not self.click(*PRIVATE_JOIN_BUTTON, look or self.showing("private_panel")):
                    continue
                attempt += 1
                try:
                    return wait()
                except TimeoutError:
                    if attempt == 2:
                        raise
                    # Only Join: a click in the code field can make the next one just leave the field.
                    self.log("Private server join needs a second Join Server click — retrying once")
        except TimeoutError as error:
            raise self.join_rejected() from error

    def wait_for_the_join(self) -> bool:
        self.wait_until_gone("private_panel", 15.0)
        # A refused code can make the panel blink. A real join keeps it away.
        time.sleep(1.0)
        self.wait_until_gone("private_panel", 1.0)
        return True

    def wait_for_the_answer_to_a_code(self) -> bool:
        """Like wait_for_the_join, but False as soon as DBOG empties the code field: that's how it says no."""
        deadline = self.clock() + 15.0
        empty_since = None
        while self.clock() < deadline:
            screen = self.screenshot()
            if not self.detector.matches(screen, "private_panel")[0]:
                time.sleep(1.0)
                try:
                    self.wait_until_gone("private_panel", 1.0)
                    return True
                except TimeoutError:
                    continue
            if vision.letters_in_code_field(screen):
                empty_since = None
            elif empty_since is None:
                empty_since = self.clock()
            elif self.clock() - empty_since >= CODE_REFUSED_SECONDS:
                return False
            time.sleep(POLL_INTERVAL)
        raise TimeoutError("private_panel never disappeared")

    def join_with_shared_code(self) -> None:
        """Type a friend's code, see that all of it is there, and join. Both get a second try."""
        for _ in range(2):
            not_shown = None
            try:
                typed = self.enter_shared_code()
                if self.press_join(self.wait_for_the_answer_to_a_code, lambda screen: self.check_code_field(screen, typed)):
                    return
                self.log("DBOG didn't accept the shared code")
            except CodeNotShown as error:
                not_shown = error
                self.log("The code field didn't show the whole shared code")
        if not_shown:
            raise RuntimeError("DBOG's code field didn't take the whole shared code") from not_shown
        raise self.join_rejected()

    def enter_shared_code(self) -> Letters:
        """Replace what's in the code field with the friend's code, and return what the field shows then."""
        self.log("Entering the shared server code (value hidden)")
        give_up_at = self.clock() + ENTER_CODE_SECONDS
        while True:
            try:
                return self.type_shared_code()
            except LookAgain as reason:
                if self.clock() >= give_up_at:
                    raise CodeNotShown from reason
                self.wait_for("private_panel", 8.0)

    def type_shared_code(self) -> Letters:
        """Type the code letter by letter, each one only after the last one shows. The clipboard would be
        quicker, but any program can read it or change it."""
        panel_open = self.showing("private_panel")
        if not self.click(*PRIVATE_CODE_FIELD, panel_open):
            raise LookAgain
        self._shared_code_may_be_visible = True
        if not self.empty_field(panel_open):
            raise LookAgain
        # DBOG fills in the account's own code, and that has as many letters.
        letters = self.code_field_once(lambda shown: not shown)
        if letters:
            raise CodeNotShown
        for letter in self.server_code:
            if not self.type_letter(letter, panel_open):
                raise LookAgain
            before = letters
            letters = self.code_field_once(lambda shown: one_letter_longer(before, shown))
            if not one_letter_longer(before, letters):
                raise CodeNotShown
        # Fewer is fine, some letters touch. More means something else got in.
        if len(letters) > len(self.server_code):
            raise CodeNotShown
        return letters

    def code_field_once(self, right: Callable[[Letters], bool]) -> Letters:
        """What the code field shows, once it's right or a slow game has had its time."""
        deadline = self.clock() + LETTER_SHOWS_SECONDS
        while True:
            if not self.point_at(*PRIVATE_JOIN_BUTTON):  # over the field, the cursor looks like a letter
                raise LookAgain
            time.sleep(POLL_INTERVAL)
            shown = vision.letters_in_code_field(self.screenshot())
            if right(shown) or self.clock() >= deadline:
                return shown

    def check_code_field(self, screen: np.ndarray, typed: Letters) -> bool:
        """The look before joining: the field still has to show what was typed."""
        if not self.shows(screen, "private_panel"):
            return False
        shown = vision.letters_in_code_field(screen)
        if len(shown) != len(typed) or any(
            abs(now - then) > 3 for letter, was in zip(shown, typed) for now, then in zip(letter, was)
        ):
            raise CodeNotShown
        return True

    def empty_code_field(self) -> None:
        panel_open = self.showing("private_panel")
        if (
            self.click(*PRIVATE_CODE_FIELD, panel_open) and self.empty_field(panel_open)
            and not self.code_field_once(lambda shown: not shown)
        ):
            self._shared_code_may_be_visible = False

    def clear_visible_shared_code(self) -> None:
        """Don't leave a friend's code on screen when it was refused, or when the run ends or pauses."""
        self.make_room(self.geometry.hwnd)  # XynClaim's small window may lie over the field
        deadline = self.clock() + 10.0
        gone_since = None
        while self.clock() < deadline:
            if not self.shows(self.screenshot(), "private_panel"):
                gone_since = self.clock() if gone_since is None else gone_since
                if self.clock() - gone_since >= PANEL_GONE_SECONDS:
                    self._shared_code_may_be_visible = False
                    self.log("No shared-code field remained visible during cleanup")
                    return
                time.sleep(POLL_INTERVAL)
                continue
            gone_since = None
            try:
                self.empty_code_field()
            except LookAgain:
                continue
            if not self._shared_code_may_be_visible:
                self.log("Cleared the shared-code field during cleanup")
                return
        raise RuntimeError("the code may still be on DBOG's join panel. Leave that panel to clear it")

    def may_use_public_server(self) -> bool:
        """Never while a friend's code may still be in the field: that panel isn't in a known state."""
        return self.allow_public_fallback and not self._shared_code_may_be_visible

    def open_public_fallback(self) -> None:
        self.log("Private access was rejected — using explicitly enabled public-server fallback")
        self.click_until_gone(960, 910, "private_panel", 12.0)  # Quick Join

    def prepare_menu(self) -> None:
        screen = self.screenshot()
        daily_open, _ = self.detector.matches(screen, "daily_rewards")
        if daily_open:
            self.click_until_gone(*DAILY_BACK_BUTTON, "daily_rewards", 5.0)
            screen = self.screenshot()
        while not self.detector.matches(screen, "game_menu")[0]:
            if self.tap("m"):
                break
            screen = self.screenshot()
        self.wait_for("game_menu", 5.0)

    def leave_server(self) -> None:
        """M, Travel, Main Menu. Works from anywhere in a server."""
        self.prepare_menu()
        self.click_transition(*MENU_TRAVEL_TAB, "travel_menu", 5.0, "game_menu")
        self.click_until_gone(*TRAVEL_MAIN_MENU, "travel_menu", 8.0)

    def return_to_main_menu(self) -> None:
        self.leave_server()
        self.wait_for_main_menu(MAIN_MENU_TIMEOUT)
