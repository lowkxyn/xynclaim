"""Get from the main menu into a slot's private server, and back."""
from __future__ import annotations

import time
from typing import Callable

import numpy as np

from xynclaim import roblox_window
from xynclaim.errors import JoinCodeRejected, SlotUnavailable, UnsafeGameState
from xynclaim.game_screen import POLL_INTERVAL, TRANSITION_GRACE_SECONDS, GameScreen

# Right end of Back: Roblox's chat window can cover the middle (its Friends tab).
DAILY_BACK_BUTTON = (500, 820)
PLAY_BUTTON = (956, 886)
DESTINATION_NORTH_EARTH = (940, 270)
PRIVATE_CODE_FIELD = (633, 540)
# Added by DBOG's 25 Oct 2026 (Paths 2) update, under Generate; Enter no longer joins.
PRIVATE_JOIN_BUTTON = (633, 686)
MENU_TRAVEL_TAB = (34, 598)
TRAVEL_MAIN_MENU = (146, 484)
# The new title sequence (loading art, then "Press Any Button") can take ~2.5 min.
MAIN_MENU_TIMEOUT = 180.0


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
            if self.shows(screen, "world", "daily_rewards", "game_menu", "travel_menu"):
                return
            elapsed = self.clock() - start
            if elapsed >= next_click:
                # Non-fatal here: while the game is still coming up the foreground
                # window flickers, so a skipped click just waits for the next poll.
                if not roblox_window.roblox_focused():
                    return
                if click_count == 0:
                    self.log("Pressing through DBOG's title screen")
                self.click(960, 540)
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
            if not self.click(*PLAY_BUTTON):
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

        while not self.fill_in_server_code():
            self.wait_for("private_panel", 8.0)
        try:
            attempt = 0
            while True:
                time.sleep(0.4)
                if not self.click(*PRIVATE_JOIN_BUTTON):
                    self.wait_for("private_panel", 8.0)
                    continue
                attempt += 1
                try:
                    self.wait_until_gone("private_panel", 15.0)
                    # A refused code can make the panel blink. A real join keeps it away.
                    time.sleep(1.0)
                    self.wait_until_gone("private_panel", 1.0)
                    break
                except TimeoutError:
                    if attempt == 2:
                        raise
                    # Only Join: a click in the code field can make the next one just leave the field.
                    self.log("Private server join needs a second Join Server click — retrying once")
            self._shared_code_may_be_visible = False
        except TimeoutError as error:
            screen = self.screenshot()
            diagnostic = self.save_diagnostic(screen, "join_rejected")
            if self.access_mode == "shared":
                message = (
                    "The shared server code was rejected or the join wasn't accepted. "
                    "It may be invalid, manually regenerated, tied to an owner who lost "
                    "private-network access, or typed incorrectly."
                )
                try:
                    self.empty_code_field()
                except Exception:
                    pass
            else:
                message = (
                    "DBOG didn't accept the auto-filled private server code. "
                    "Create or select a private network in-game, then try again."
                )
            raise JoinCodeRejected(f"{message} Diagnostic: {diagnostic.name}") from error

    def fill_in_server_code(self) -> bool:
        """Click the code field and, for a friend's server, type their code. False means start over,
        like click.

        DBOG fills in the owner's own code. Generate is never clicked: it would replace that code.
        """
        if not self.click(*PRIVATE_CODE_FIELD):
            return False
        if self.access_mode != "shared":
            return True
        self.log("Entering the shared server code (value hidden)")
        # Set before typing, because it can be cut short with half the code on screen.
        self._shared_code_may_be_visible = True
        return self.type_over(self.server_code)

    def empty_code_field(self) -> None:
        if self.click(*PRIVATE_CODE_FIELD) and self.type_over(""):
            self._shared_code_may_be_visible = False

    def clear_visible_shared_code(self) -> None:
        """Don't leave a friend's code on screen when the run ends or pauses."""
        self.make_room(self.geometry.hwnd)  # XynClaim's small window may lie over the field
        deadline = self.clock() + 10.0
        while self.clock() < deadline:
            if not self.detector.matches(self.screenshot(), "private_panel")[0]:
                self._shared_code_may_be_visible = False
                self.log("No shared-code field remained visible during cleanup")
                return
            self.empty_code_field()
            if not self._shared_code_may_be_visible:
                self.log("Cleared the shared-code field during cleanup")
                return
        raise RuntimeError("another window kept coming to the front")

    def open_public_fallback(self, slot: int) -> None:
        self.log(
            f"Slot {slot}: private access was rejected — using explicitly enabled "
            "public-server fallback"
        )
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
