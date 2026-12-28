"""Read the Daily Rewards panel and press Claim."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from xynclaim import claim_state, ocr, paths, reports, server_access
from xynclaim.errors import ClaimRefused, PressNotSent, UnsafeGameState
from xynclaim.game_screen import NOT_CLICKED_SECONDS, POLL_INTERVAL
from xynclaim.menus import Menus
from xynclaim.reports import MAX_RECEIPTS

# The "Daily reward" toast sits top-centre, above the still-open daily panel.
RECEIPT_REGION = (55, 215, 640, 1290)  # top, bottom, left, right
# Daily panel (post-October 2026 UI): the button reads "Claim Day N" and turns to
# "Claimed"; the footer reads "Streak N / 14". Back closes the panel.
CLAIM_BUTTON = (960, 738)
# DBOG sometimes refuses a claim and turns the button into "Try Again", mostly right after the reset.
# Seconds to wait before each press of it.
TRY_AGAIN_WAITS = (3.0, 8.0, 20.0)
CLAIM_BUTTON_TEXT_REGION = (712, 765, 845, 1075)  # top, bottom, left, right
STREAK_TEXT_REGION = (720, 760, 420, 560)
WORLD_TIMEOUT = 90.0
DAILY_GRACE_SECONDS = 10.0
SLOW_PANEL_SECONDS = 20.0  # for a slot that should still have a daily today
DAILY_SETTLE_STABLE_SAMPLES = 3
DAILY_SETTLE_MIN_DWELL = 0.6
ANSWER_SECONDS = 5.0  # how long DBOG may take to show that it got a claim


@dataclass
class Offer:
    """What the panel offered before the click, to tell a claim that landed from one that didn't."""

    slot: int
    day: int
    streak: int | None
    landed: np.ndarray | None = None  # the first picture with the new streak


class DailyPanel(Menus):
    """Reading the panel, claiming, and reading what the claim gave."""

    @staticmethod
    def read_streak(screen: np.ndarray) -> int | None:
        top, bottom, left, right = STREAK_TEXT_REGION
        lines = ocr.ocr_lines(screen[top:bottom, left:right, :3]) or []
        return ocr.parse_streak(lines)

    @staticmethod
    def read_claim_button(screen: np.ndarray) -> int | None:
        """The N in "Claim Day N", or None once the button reads "Claimed"."""
        top, bottom, left, right = CLAIM_BUTTON_TEXT_REGION
        lines = ocr.ocr_lines(screen[top:bottom, left:right, :3]) or []
        return ocr.parse_claim_day(lines)

    @staticmethod
    def says_claimed(screen: np.ndarray) -> bool:
        """Whether the button is off: its text is grey. The cursor lies on the word then, so it can't be
        read. What can be pressed has bright yellow-green text (1,200 pixels or more, and at most 50 once
        claimed). The background says nothing: it lights up for a moment after a click."""
        blue, green, red = np.moveaxis(screen[722:756, 850:1070, :3].astype(int), 2, 0)
        return np.count_nonzero((green > 130) & (green - blue > 60) & (red - green < 20)) < 600

    @staticmethod
    def detect_claim_day(screen: np.ndarray) -> int:
        """Read "Claim Day N" off the daily panel's button, else Streak + 1."""
        day = DailyPanel.read_claim_button(screen)
        if day is None:
            streak = DailyPanel.read_streak(screen)
            if streak is not None:
                day = streak % 14 + 1
        if day is None or not 1 <= day <= 14:
            raise UnsafeGameState("Couldn't read the claim day from the daily panel")
        return day

    def confirm_claim_day(self, screen: np.ndarray, day: int) -> None:
        """Refuse the Claim input unless the panel still reads the settled day.

        Uses the same button-then-streak reading as detect_claim_day: a cursor resting
        on the button highlights it and can make its text unreadable, which is not a
        changed streak.
        """
        visible_day = self.read_claim_button(screen)
        if visible_day is None:
            streak = self.read_streak(screen)
            if streak is None:
                raise UnsafeGameState("Daily panel became unreadable before Claim; refusing input")
            visible_day = streak % 14 + 1
        if visible_day != day:
            self.day_misread = True
            raise UnsafeGameState("Daily streak changed before Claim; refusing input")

    def settled_daily_screen(self, screen: np.ndarray) -> np.ndarray:
        """Re-grab the daily panel until its claim day reads the same several times.

        The panel can be detected while it is still fading in over the loading
        screen, when its button text is unreadable. Unreadable frames are skipped;
        a day is only trusted after three agreeing samples and a minimum dwell.
        If the button and the streak ever disagree, also in two different pictures, the count starts
        again. From then on, also on the slot's second try, only pictures that show both count: a day
        worked out from a misread streak could pass for proof that an earlier claim landed.
        """
        days: set[int] = set()
        streaks: set[int] = set()

        def readable_day(frame: np.ndarray) -> int | None:
            nonlocal day
            button, streak = self.read_claim_button(frame), self.read_streak(frame)
            if button is not None and not 1 <= button <= 14:
                return None
            if button is not None:
                days.add(button)
            if streak is not None:
                streaks.add(streak)
            if not all(self.follows(seen, offered) for seen in streaks for offered in days):
                self.day_misread = True
                days.clear()
                streaks.clear()
                day = None
                return None
            if self.day_misread:
                return None if streak is None else button
            if button is None and streak is not None:
                return streak % 14 + 1
            return button

        day = readable_day(screen)
        stable_samples = 1 if day is not None else 0
        stable_since = self.clock()
        deadline = self.clock() + 8.0
        while self.clock() < deadline:
            time.sleep(0.2)
            candidate = self.screenshot()
            if not self.detector.matches(candidate, "daily_rewards")[0]:
                continue  # one odd picture; if the panel really went, the time runs out
            candidate_day = readable_day(candidate)
            if candidate_day is None:
                continue
            if candidate_day == day:
                stable_samples += 1
                if (
                    stable_samples >= DAILY_SETTLE_STABLE_SAMPLES
                    and self.clock() - stable_since >= DAILY_SETTLE_MIN_DWELL
                ):
                    return candidate
            else:
                day = candidate_day
                stable_samples = 1
                stable_since = self.clock()
        raise TimeoutError("Daily panel day did not settle")

    def find_daily_panel(self, patience: float = DAILY_GRACE_SECONDS) -> np.ndarray | None:
        """The settled daily panel, or None when the world loads and none opens within this many seconds."""
        loaded, screen = self.wait_for_daily_or_world()
        if loaded != "world":
            return screen
        has_daily, screen = self.wait_for_daily_grace(patience)
        return screen if has_daily else None

    def wait_for_daily_or_world(self) -> tuple[str, np.ndarray]:
        deadline = self.clock() + WORLD_TIMEOUT
        best_daily = 0.0
        best_world = 0.0
        while self.clock() < deadline:
            screen = self.screenshot()
            daily, daily_score = self.detector.matches(screen, "daily_rewards")
            best_daily = max(best_daily, daily_score)
            if daily:
                return "daily", self.settled_daily_screen(screen)
            world, world_score = self.detector.matches(screen, "world")
            best_world = max(best_world, world_score)
            if world:
                return "world", screen
            time.sleep(POLL_INTERVAL)
        raise TimeoutError(
            f"World did not load; best daily score {best_daily:.3f}, "
            f"best world score {best_world:.3f}"
        )

    def wait_for_daily_grace(self, patience: float) -> tuple[bool, np.ndarray | None]:
        deadline = self.clock() + patience
        while self.clock() < deadline:
            screen = self.screenshot()
            daily, _ = self.detector.matches(screen, "daily_rewards")
            if daily:
                return True, self.settled_daily_screen(screen)
            time.sleep(POLL_INTERVAL)
        return False, None

    def click_claim_button(
        self,
        slot: int,
        day: int,
        validate_source: Callable[[np.ndarray], None] | None = None,
    ) -> np.ndarray:
        """Click Claim and wait for the panel's streak counter to advance.

        The panel stays open after claiming (the button turns to "Claimed"), so the
        streak footer is the confirmation. Returns the first frame showing the
        advanced streak, which also holds the reward toast. A second click is only
        sent while the button still offers this same day, so an accepted claim is
        never clicked twice. "Try Again" is pressed a few times. It's the same button in the
        same place, far from the one that costs Robux.
        """
        offer = None
        clicked = False
        give_up_at = self.clock() + NOT_CLICKED_SECONDS
        while not clicked:
            if self.clock() >= give_up_at:
                raise self.no_click_got_through()
            before = self.screenshot()
            if not self.detector.matches(before, "daily_rewards")[0]:
                raise UnsafeGameState(
                    f"Slot {slot}: daily panel disappeared before the Claim input; "
                    "claim state was not advanced"
                )
            if validate_source is not None:
                validate_source(before)
            streak = self.read_streak(before)
            if offer is None:
                offer = Offer(slot, day, streak)
            elif self.has_landed(offer, before):  # the first picture counts, also after a click that was left out
                self.day_misread = True
                raise UnsafeGameState("Daily streak changed before Claim; refusing input")
            self.check_streak(streak, day)
            clicked = self.first_claim_click(offer, give_up_at)
        clicked_again = False
        while True:
            self.wait_for_streak(offer)
            if offer.landed is None and self.offers_try_again(offer):
                tries = self.try_again_presses.get(slot, 0)
                if tries == len(TRY_AGAIN_WAITS):
                    claim_state.mark_claim_refused(slot)
                    raise ClaimRefused(
                        f"DBOG refused Day {day} {len(TRY_AGAIN_WAITS) + 1} times (\"Try Again\"). "
                        "It's still there to claim, so run this slot again later", day
                    )
                self.press_try_again(offer, TRY_AGAIN_WAITS[tries])
                # Counted for the whole run, because the slot may have to start over in between. It also counts
                # if the words were gone again and nothing was pressed, or that could go on forever.
                self.try_again_presses[slot] = tries + 1
            elif offer.landed is None and not clicked_again and self.click_claim_again(offer, give_up_at):
                clicked_again = True
            elif offer.landed is not None:
                return offer.landed
            else:
                raise UnsafeGameState(
                    f"Slot {slot}: the streak counter never advanced after clicking Claim Day {day}"
                )

    def has_landed(self, offer: Offer, screen: np.ndarray) -> bool:
        """Whether the streak went up. The first picture of that is kept, because it has the reward on it.
        From then on the claim has landed, whatever a later picture shows."""
        if offer.landed is not None:
            return True
        streak = self.read_streak(screen)
        expected = offer.day if offer.streak is None else offer.streak + 1
        if streak is None or streak not in {expected, expected % 14}:
            return False
        offer.landed = screen
        return True

    @staticmethod
    def follows(streak: int | None, day: int) -> bool:
        """Whether this day comes next after this streak. Day 1 comes after 14, and after a lost streak."""
        return streak is not None and streak % 14 + 1 == day

    def check_streak(self, streak: int | None, day: int) -> None:
        """One of the two was misread, so nothing may be claimed, even if a later picture can't be read."""
        if streak is not None and not self.follows(streak, day):
            self.day_misread = True
            raise UnsafeGameState(f"Streak {streak} doesn't go with Day {day}; refusing input")

    def still_offered(self, offer: Offer, screen: np.ndarray, first_click: bool = False) -> bool:
        """Whether the panel is open and still offers this day, with the streak it had."""
        if not self.shows(screen, "daily_rewards") or self.has_landed(offer, screen):
            return False
        streak = self.read_streak(screen)
        if first_click:
            self.check_streak(streak, offer.day)
        if streak is not None and not self.follows(streak, offer.day):
            return False
        day = self.read_claim_button(screen)
        if day is not None:
            return day == offer.day
        # The cursor on the button highlights it and can make its text unreadable.
        return first_click and streak is not None and not self.says_claimed(screen)

    def wait_for_streak(self, offer: Offer) -> None:
        """Until the claim has landed, DBOG refused it, or nothing happened for a while."""
        deadline = self.clock() + ANSWER_SECONDS
        while self.clock() < deadline:
            time.sleep(0.25)
            screen = self.screenshot()
            if self.has_landed(offer, screen) or self.says_try_again(offer, screen):
                return

    def says_try_again(self, offer: Offer, screen: np.ndarray) -> bool:
        return (
            self.shows(screen, "try_again") and self.shows(screen, "daily_rewards")
            and not self.has_landed(offer, screen) and self.follows(self.read_streak(screen), offer.day)
        )

    def offers_try_again(self, offer: Offer) -> bool:
        """Whether the button says Try Again. The words are only known with the cursor on them."""
        for _ in range(3):  # a mouse that's being moved can leave the button before the picture
            while not self.point_at(*CLAIM_BUTTON):
                self.screenshot()
            time.sleep(0.2)
            screen = self.screenshot()
            if self.has_landed(offer, screen):
                return False
            if self.says_try_again(offer, screen):
                return True
        return False

    def press_try_again(self, offer: Offer, wait: float) -> None:
        self.log(f"Slot {offer.slot}: DBOG refused the claim, so pressing Try Again in {wait:.0f} seconds")
        press_at = self.clock() + wait
        while self.clock() < press_at:
            self.check_stopped()
            time.sleep(0.25)
        # Look again each time: only ever press what says Try Again.
        while self.offers_try_again(offer):
            if self.click(*CLAIM_BUTTON, lambda screen: self.says_try_again(offer, screen)):
                time.sleep(1.0)  # or the old words would count as the answer
                return

    def click_claim_again(self, offer: Offer, give_up_at: float) -> bool:
        """Click once more if the button still offers this same day, but not after give_up_at.
        False means it wasn't clicked."""
        logged = False
        watch_until = self.clock() + ANSWER_SECONDS
        while self.clock() < watch_until:
            screen = self.screenshot()
            if self.has_landed(offer, screen):
                return False
            # The day can still be read for a moment on a panel that's closing.
            if self.still_offered(offer, screen) and self.clock() < give_up_at:
                if not logged:
                    self.log(f"Slot {offer.slot}: Claim Day {offer.day} is still offered — clicking it once more")
                    logged = True
                if self.click(
                    *CLAIM_BUTTON, lambda screen: self.still_offered(offer, screen) and self.clock() < give_up_at
                ):
                    return True
                if offer.landed is not None:
                    return False
            time.sleep(POLL_INTERVAL)
        return False

    def first_claim_click(self, offer: Offer, give_up_at: float) -> bool:
        """Write down that this claim is about to happen, then click. The note goes again if nothing
        was pressed. False means nothing was, like click."""
        button_attempted = False

        def before_button_send() -> None:
            nonlocal button_attempted
            button_attempted = True

        self.mark_pending_claim(offer.slot, offer.day)
        try:
            clicked = self.click(
                *CLAIM_BUTTON,
                lambda screen: self.still_offered(offer, screen, first_click=True) and self.clock() < give_up_at,
                before_button_send=before_button_send,
            )
        except (Exception, KeyboardInterrupt) as error:
            if not button_attempted or isinstance(error, PressNotSent):
                claim_state.clear_pending_claim(offer.slot)
            raise
        if not clicked:
            claim_state.clear_pending_claim(offer.slot)
        return clicked

    def read_receipt_rewards(
        self, screen: np.ndarray
    ) -> tuple[list[str] | None, np.ndarray]:
        """OCR the reward popups. They can lag the panel closing, so look twice more."""
        top, bottom, left, right = RECEIPT_REGION
        for attempt in range(3):
            if attempt:
                time.sleep(0.6)
                screen = self.screenshot()
            try:
                lines = ocr.ocr_lines(screen[top:bottom, left:right, :3])
            except Exception as error:
                # The claim has already landed; a reader fault must not fail the slot.
                self.log(f"Reward OCR failed ({error.__class__.__name__}); reward stays unverified")
                return None, screen
            if lines is None:
                return None, screen
            if server_access.contains_secret(" ".join(lines), self.server_code):
                return None, screen
            rewards = ocr.parse_rewards(lines)
            if rewards:
                return rewards, screen
        return [], screen

    def save_receipt_region(self, screen: np.ndarray, slot: int) -> Path:
        paths.REPORT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
        path = paths.REPORT_DIR / f"receipt_{stamp}_slot_{slot:02d}.png"
        top, bottom, left, right = RECEIPT_REGION
        receipt = screen[top:bottom, left:right, :3]
        if not cv2.imwrite(str(path), receipt):
            raise OSError(f"Couldn't save receipt image to {path}")
        reports.prune_report_files("receipt_*.png", MAX_RECEIPTS)
        return path
