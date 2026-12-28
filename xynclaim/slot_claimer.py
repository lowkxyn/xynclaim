"""One slot, start to finish: open its server, read the panel, claim, go back to the menu."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np

from xynclaim import claim_state
from xynclaim.claim_state import DAILY_REWARDS
from xynclaim.daily_panel import DAILY_GRACE_SECONDS, SLOW_PANEL_SECONDS, DailyPanel
from xynclaim.errors import JoinCodeRejected
from xynclaim.reports import CLICKED_BEFORE, PostClaimNavigationFailed, SlotResult
from xynclaim.settings import recorded_day_today
from xynclaim.slot_plan import SlotPlan


@dataclass
class Visit:
    """One trip to one slot."""

    slot: int
    started: float
    server_route: str = "private"


class SlotClaimer(DailyPanel, SlotPlan):
    """Reads the panel with DailyPanel, asks SlotPlan whether to claim, and writes down the result."""

    def process_slot(self, slot: int) -> SlotResult:
        visit = Visit(slot, started=self.clock())
        self.log(f"Slot {slot}: opening private server")
        self.enter_server(visit)

        _, claimed_today = recorded_day_today(claim_state.load_claim_state().get(str(slot)))
        screen = self.find_daily_panel(DAILY_GRACE_SECONDS if claimed_today else SLOW_PANEL_SECONDS)
        if screen is None:
            return self.return_after_recorded_result(self.no_daily_result(visit))

        # The claim button names the day it will give ("Claim Day N"), so it is
        # authoritative even when a broken streak shows the paid Restore button.
        # Restore costs Robux and is never clicked.
        day = self.detect_claim_day(screen)
        broken_streak, _ = self.detector.matches(screen, "restore_streak")
        if broken_streak:
            self.log(f"Slot {slot}: Restore Streak (Robux) is offered; claiming Day {day} without it")
        if self.inspect_only:
            self.log(
                f"Slot {slot}: currently on Day {day} ({DAILY_REWARDS[day]}) [INSPECT ONLY — not claiming]"
            )
            return self.return_after_recorded_result(self.unclaimed_result(
                visit, "inspected", day,
                f"Currently on Day {day}: {DAILY_REWARDS[day]} (inspected without claiming)",
            ))

        saved = self.settle_pending_claim(slot, day, broken_streak)
        outside_limits = self.outside_day_limits(slot, day)
        if outside_limits:
            return self.return_after_recorded_result(self.unclaimed_result(visit, "held", day, outside_limits))
        self.check_slot_rule(slot, day)
        self.check_expected_day(slot, day, saved.get("next_day"))

        self.log(f"Slot {slot}: claiming Day {day} — {DAILY_REWARDS[day]}")
        claim_screen = self.click_claim_button(slot, day, lambda screen: self.confirm_claim_day(screen, day))
        result = self.claimed_result(visit, day)
        self.claimed_days_today[slot] = (day, datetime.now(timezone.utc))
        # The claim has landed. Nothing that goes wrong from here may lose it.
        try:
            claim_state.update_claim_state(slot, day)
            self.read_and_save_receipt(result, claim_screen)
        except (Exception, KeyboardInterrupt) as error:
            result.seconds = round(self.clock() - visit.started, 2)
            raise PostClaimNavigationFailed(result, error, "receipt or state") from error
        result.seconds = round(self.clock() - visit.started, 2)
        return self.return_after_recorded_result(result)

    def enter_server(self, visit: Visit) -> None:
        try:
            self.open_private_slot(visit.slot)
        except JoinCodeRejected:
            if not self.may_use_public_server():
                raise
            self.open_public_fallback()
            visit.server_route = "public_fallback"

    def read_and_save_receipt(self, result: SlotResult, screen: np.ndarray) -> None:
        """Find out what the claim gave, and keep a picture of the popup.

        In a friend's server there's no picture, because DBOG's messages can show the friend's code.
        """
        slot, day, reward = result.slot, result.day, result.reward
        read_rewards = None
        global_locked, _ = self.detector.matches(screen, "global_reward_locked")
        if global_locked:
            result.received_reward = "+10 Mastery Points"
            result.verification = "global_locked"
            result.status = "claimed_global_locked"
            result.detail = (
                "Claim accepted. The receipt explicitly reported Global reward locked "
                f"and {result.received_reward}."
            )
        else:
            read_rewards, screen = self.read_receipt_rewards(screen)
        if read_rewards:
            result.received_reward = "; ".join(read_rewards)
            result.verification = "ocr"
            locked_by_text = any(name.endswith("(global reward locked)") for name in read_rewards)
            result.status = "claimed_global_locked" if locked_by_text else "claimed_verified"
            result.detail = f"Claim accepted. The reward popup read: {result.received_reward}."
        if result.verification != "unverified":
            claim_state.update_claim_state(
                slot, day, verification=result.verification, received_reward=result.received_reward
            )
        if self.access_mode == "shared":
            saved = "no receipt picture, because the shared code can be on it"
        else:
            result.receipt_image = self.save_receipt_region(screen, slot).name
            saved = f"receipt saved as {result.receipt_image}"
        if result.status == "claimed_global_locked":
            self.log(
                f"Slot {slot}: GLOBAL REWARD LOCKED — received {result.received_reward} "
                f"instead of expected {reward}; {saved}"
            )
        elif read_rewards:
            self.log(
                f"Slot {slot}: Day {day} claimed — received {result.received_reward} "
                f"(expected {reward}); {saved}"
            )
        else:
            self.log(
                f"Slot {slot}: Day {day} panel accepted — expected {reward}; "
                f"{saved}; reward remains unverified"
            )
            if result.receipt_image:
                result.detail = (
                    "Claim accepted. The receipt image was captured locally, but the "
                    "actual reward wasn't machine-verified."
                )

    def return_after_recorded_result(self, result: SlotResult) -> SlotResult:
        try:
            self.return_to_main_menu()
        except (Exception, KeyboardInterrupt) as error:
            raise PostClaimNavigationFailed(result, error) from error
        return result

    # The kinds of result a visit can end with

    def no_daily_result(self, visit: Visit) -> SlotResult:
        slot = visit.slot
        saved = claim_state.load_claim_state().get(str(slot), {})
        pending = claim_state.read_pending_claim(saved)
        day, reward = saved.get("claimed_day"), saved.get("reward")
        next_day, next_reward = saved.get("next_day"), saved.get("next_reward")
        detail = "Daily panel did not appear after the world loaded"
        if pending is not None and self.day_clicked_today(saved) and not pending.refused:
            # Not proof that it landed: the panel may only have been slow, or an earlier run may have
            # counted it already. So it isn't counted here, and the next panel settles the note.
            day, reward = pending.day, DAILY_REWARDS[pending.day]
            next_day = pending.day % 14 + 1
            next_reward = DAILY_REWARDS[next_day]
            detail = f"{CLICKED_BEFORE}, so Day {day} most likely landed. The next daily will show it"
            self.log(f"Slot {slot}: {detail}")
        elif day:
            self.log(
                f"Slot {slot}: no daily available; last recorded Day {day} "
                f"({reward}), next is Day {next_day} ({next_reward})"
            )
        else:
            self.log(f"Slot {slot}: no daily available; streak day is not recorded yet")
        return SlotResult(
            slot=slot,
            status="no_daily",
            day=day,
            seconds=round(self.clock() - visit.started, 2),
            reward=reward,
            next_day=next_day,
            next_reward=next_reward,
            detail=detail,
            server_route=visit.server_route,
        )

    def unclaimed_result(self, visit: Visit, status: str, day: int, detail: str) -> SlotResult:
        """The panel was read and left alone, so the same day is still next."""
        return SlotResult(
            slot=visit.slot,
            status=status,
            day=day,
            seconds=round(self.clock() - visit.started, 2),
            reward=DAILY_REWARDS[day],
            next_day=day,
            next_reward=DAILY_REWARDS[day],
            detail=detail,
            server_route=visit.server_route,
        )

    def claimed_result(self, visit: Visit, day: int) -> SlotResult:
        next_day = 1 if day == 14 else day + 1
        return SlotResult(
            slot=visit.slot,
            status="claimed_unverified",
            day=day,
            seconds=round(self.clock() - visit.started, 2),
            reward=DAILY_REWARDS[day],
            next_day=next_day,
            next_reward=DAILY_REWARDS[next_day],
            verification="unverified",
            server_route=visit.server_route,
            detail="Claim accepted. The reward has not been machine-verified.",
        )
