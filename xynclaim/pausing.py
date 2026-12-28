"""Pause between two slots, and carry on where the run left off."""
from __future__ import annotations

import time
from datetime import datetime, timezone

from xynclaim import roblox_window
from xynclaim.errors import FocusLost, JoinCodeRejected, ResetPassed, RobloxBox, RobloxClosed, RunStopped
from xynclaim.game_screen import SLOT_SECONDS
from xynclaim.reports import SlotResult, what_went_wrong
from xynclaim.roblox_session import RobloxSession

WHICHEVER_OPENS_NEXT = 0  # not a process Windows ever gives an app


class Pausing(RobloxSession):
    """While a run is paused the PC is back to normal and Roblox stays open, so you can play.

    A pause is meant to come after a slot. Once you've asked for one you may also just walk off: then it
    comes right there, and that slot starts over afterwards.
    """

    def pause(self) -> None:
        """Stand still until Resume, then get the game ready for the next slot."""
        self.confirmed_roblox = None
        self.pause_problem = ""
        self.game_ready = False
        while True:
            self.put_back_for_now()
            self.bring_back()
            self.wait_for_resume()
            self.get_ready_again()
            self.check_reset()  # getting ready can take minutes
            if not self.pause_event.is_set():
                break
        self.game_ready = True

    def put_back_for_now(self) -> None:
        errors = list(self.errors)
        self.put_everything_back(close_roblox=False)
        # You may already be clicking around by now, and that can spoil a step. You're told, but the run is fine.
        self.not_put_back = what_went_wrong(self.errors[len(errors):]) if self.process_running() else ""
        self.errors = errors

    def set_up_again(self) -> None:
        """Start over with the game, without a pause."""
        self.game_ready = False
        self.put_back_for_now()
        self.open_game(only_this_roblox=True)
        self.game_ready = True

    def wait_for_resume(self) -> None:
        self.paused_since = time.monotonic()
        self.paused = True
        self.log(self.what_next())
        with self.clock_stopped():
            while self.pause_event.is_set():
                self.check_stopped()
                self.check_reset()
                time.sleep(0.2)
            self.check_reset()
        self.paused = False

    def check_reset(self) -> None:
        """The slots that are left were picked for the day they were picked on."""
        if datetime.now(timezone.utc) >= self.resets_at:
            raise ResetPassed(
                "The daily reset passed while the run was paused, so the run ended. "
                "Press START for today's rewards"
            )

    def get_ready_again(self) -> None:
        """Back to the game. If that doesn't work the run stays paused and says why."""
        try:
            self.pause_problem = self.wrong_roblox()
            if not self.pause_problem:
                self.log("Carrying on")
                self.open_game()
        except RunStopped:
            raise
        except JoinCodeRejected:
            self.pause_problem = (
                "DBOG didn't let the run into the private server. Join any server in Roblox yourself, then press RESUME"
            )
        except RobloxClosed as error:
            # If there's another one now, ask about that.
            self.pause_problem = self.wrong_roblox() or f"Couldn't carry on: {error}. Press RESUME to try again"
        except FocusLost:
            self.pause_problem = "You left Roblox before the run could carry on. Press RESUME to try again"
        except Exception as error:
            self.pause_problem = f"Couldn't carry on: {error}. Press RESUME to try again"
        if self.pause_problem:
            self.pause_event.set()

    def wrong_roblox(self) -> str:
        """Why Resume has to ask first, or nothing.

        Slots belong to an account. A Roblox the run wasn't using may be signed in to another one, and
        going on there would claim that account's dailies.
        """
        self.opens_its_own = False
        if self.process_running() and roblox_window.find_roblox_window(self.roblox_pid):
            self.confirmed_roblox = self.roblox_pid
            return ""
        another = roblox_window.find_roblox_window()
        if another is None:
            if self.opened_roblox:
                self.confirmed_roblox, self.opens_its_own = None, True
                return ""  # open_game opens it again, like it did at the start
            self.confirmed_roblox = WHICHEVER_OPENS_NEXT
            return "Roblox is closed. Open DBOG again on the same account, then press RESUME"
        asked_about, self.confirmed_roblox = self.confirmed_roblox, roblox_window.process_id(another.hwnd)
        if asked_about in {WHICHEVER_OPENS_NEXT, self.confirmed_roblox}:
            return ""
        return "This isn't the Roblox the run was using. If it's on the same account, press RESUME again"

    # Walking off after pressing Pause

    def left_for_a_pause(self, error: BaseException | None) -> bool:
        return self.pause_event.is_set() and isinstance(error, (FocusLost, RobloxClosed))

    def open_game_or_pause(self) -> None:
        """The start of a run. If you walk off meanwhile, visit_slots pauses before the first slot."""
        try:
            try:
                self.open_game()
            except RobloxBox as box:
                if not box.can_reconnect:
                    raise
                self.set_up_again()  # this presses Reconnect
            self.game_ready = True
        except (FocusLost, RobloxClosed) as error:
            if not self.left_for_a_pause(error):
                raise

    def finish_slot(self, slot: int) -> SlotResult:
        """process_slot, starting over after a pause if you walked off in the middle of it."""
        while True:
            if self.game_ready:
                try:
                    return self.process_slot(slot)
                except (FocusLost, RobloxClosed) as error:
                    if not self.left_for_a_pause(error):
                        raise
            self.log(f"Slot {slot}: you left Roblox, so the run pauses now and does this slot again later")
            self.position -= 1  # it isn't done, so it's the next one again
            self._slot_ends_at = None
            self.pause()
            self._slot_ends_at = self.clock() + SLOT_SECONDS
            self.position += 1

    # For the window

    def what_next(self) -> str:
        """What's going on while the run pauses or waits, and what happens next."""
        position = self.position
        left = len(self.queue) - position - 1
        if self.paused:
            return self.paused_text(self.queue[position + 1], left)
        if self.pause_event.is_set():
            if not self.game_ready:
                return "Pausing as soon as the game is ready"
            slot = self.queue[position]
            if not left:
                return f"Slot {slot} is the last one, so the run ends after it"
            return f"Finishing slot {slot}, then pausing. If you leave Roblox now, slot {slot} starts over later"
        if self.in_the_app:
            seconds = round(self.seconds_until_carrying_on())
            return f"Waiting while you're in XynClaim. Click Roblox to carry on, or it does by itself in {seconds} s"
        return ""

    def paused_text(self, next_slot: int, left: int) -> str:
        if self.pause_problem:
            return self.pause_problem
        if self.process_running():
            roblox = "Roblox is yours to use"
        elif self.opened_roblox:
            roblox = "RESUME opens Roblox again"
        else:
            roblox = "Roblox is closed, so open DBOG on the same account first"
        if self.not_put_back:
            roblox += f", but: {self.not_put_back}"
        minutes = max(0, int((self.resets_at - datetime.now(timezone.utc)).total_seconds() // 60))
        time_left = f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"
        return (
            f"Paused. Slot {next_slot} is next, {left} to go. {roblox}. "
            f"RESUME before the daily reset at {self.resets_at.astimezone():%H:%M} (in {time_left})"
        )
