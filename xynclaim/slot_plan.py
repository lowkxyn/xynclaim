"""The plan for the slots: what's still to do, and whether today is the day to claim each one."""
from __future__ import annotations

from datetime import datetime

from xynclaim import claim_state, paths
from xynclaim.errors import SlotHeld
from xynclaim.history import read_history
from xynclaim.reports import SlotResult


class SlotPlan:
    """Holds the results so far and applies each slot's rule.

    A slot's rule is one of:
      always  claim whatever day it's on
      hold    never claim it
      sync    wait on Day 1 until every sync slot is on Day 1, then claim them together
      align   claim only when it's on the same day as its target slot
    A slot with no rule is claimed too, but not if its day isn't the one expected
    from last time.
    """

    # The results

    def record_result(self, result: SlotResult) -> None:
        """Add a slot's result. A second visit replaces the first one's."""
        for index, previous in enumerate(self.results):
            if previous.slot == result.slot:
                self.results[index] = result
                return
        self.results.append(result)

    def append_unattempted(self, detail: str) -> None:
        recorded = {result.slot for result in self.results}
        for slot in self.slots:
            if slot not in recorded:
                self.results.append(SlotResult(slot, "not_attempted", None, 0.0, detail=detail))

    # Second visits: "sync" slots that were held on Day 1 before the others got there

    def plan_second_visits(self) -> None:
        """After the last slot, queue the Day 1 holds again if every sync slot is on Day 1."""
        sync_slots = {
            slot for slot in self.slots if self.slot_mismatch_policies.get(slot) == "sync" and not self.is_empty(slot)
        }
        if self.position != len(self.slots) - 1 or not sync_slots:
            return
        on_day_one = {
            result.slot for result in self.results
            if result.day == 1 and (result.status == "held" or result.status.startswith("claimed"))
        }
        if all(slot in on_day_one or self.claimed_day_one_today(slot) for slot in sync_slots):
            self.queue.extend(
                result.slot for result in self.results
                if result.slot in sync_slots and result.status == "held" and result.day == 1
            )

    def skip_second_visits(self, detail: str, include_current: bool = False) -> None:
        first = self.position if include_current else self.position + 1
        for slot in self.queue[max(len(self.slots), first):]:
            if any(result.slot == slot and result.status != "held" for result in self.results):
                continue
            self.record_result(SlotResult(slot, "not_attempted", None, 0.0, detail=detail))

    def skip_the_rest(
        self, detail: str, second_visits: str = "Run failed before the Day 1 revisit", include_current: bool = False
    ) -> None:
        """The run ends early: write down why each slot still to come wasn't done."""
        self.append_unattempted(detail)
        self.skip_second_visits(second_visits, include_current)

    def is_empty(self, slot: int) -> bool:
        """No character here: this run couldn't open the slot, and no run ever saw its daily."""
        if not any(result.slot == slot and result.status == "slot_missing" for result in self.results):
            return False
        return str(slot) not in claim_state.load_claim_state() and not any(
            result.get("slot") == slot and result.get("day")
            for record in read_history(paths.HISTORY_PATH) for result in record.get("slots") or []
            if isinstance(result, dict)
        )

    @staticmethod
    def claimed_day_one_today(slot: int) -> bool:
        """An earlier run today may have been cut off between the Day 1 claims."""
        from xynclaim.settings import recorded_day_today

        saved = claim_state.load_claim_state().get(str(slot), {})
        return SlotPlan.day_clicked_today(saved) == 1 or recorded_day_today(saved) == (1, True)

    @staticmethod
    def day_clicked_today(saved: dict[str, object]) -> int | None:
        """The day whose Claim was clicked since the last reset without the run seeing it land.
        Landed or not, that's the day the slot was on today."""
        from xynclaim.settings import next_daily_reset

        pending = claim_state.read_pending_claim(saved)
        if pending is None or next_daily_reset(datetime.fromisoformat(pending.started_utc)) != next_daily_reset():
            return None
        return pending.day

    # Should this slot be claimed today?

    def settle_pending_claim(self, slot: int, day: int, broken_streak: bool) -> dict[str, object]:
        """Finish off a claim an earlier run clicked but never saw land. Returns the slot's saved record.

        The panel decides. Offering the next day proves that claim landed. Offering any other day
        means it didn't count, or the streak has broken since, so the note says nothing about today.
        """
        saved = claim_state.load_claim_state().get(str(slot), {})
        if "pending_claim" not in saved:
            return saved
        pending = claim_state.read_pending_claim(saved)
        if pending is not None and not broken_streak and day == pending.day % 14 + 1:
            claim_state.update_claim_state(
                slot, pending.day, verification="reconciled", claimed_utc=pending.started_utc
            )
            self.log(f"Slot {slot}: the earlier Day {pending.day} claim did land. The game is on Day {day} now")
        else:
            claim_state.clear_pending_claim(slot)
            self.log(f"Slot {slot}: an earlier claim was never confirmed. The game offers Day {day} now, so going by that")
        return claim_state.load_claim_state().get(str(slot), {})

    def outside_day_limits(self, slot: int, day: int) -> str | None:
        """Why this day isn't one the run may claim, or None if it is."""
        if day > self.max_claim_day:
            self.log(f"Slot {slot}: Day {day} exceeds maximum claim day {self.max_claim_day}; holding")
            return f"Visible Day {day} exceeds maximum claim day {self.max_claim_day}"
        if day < self.min_claim_day:
            self.log(
                f"Slot {slot}: visible Day {day} is below minimum claim day {self.min_claim_day}; "
                "holding slot without claiming"
            )
            return f"Visible Day {day} is below minimum claim day {self.min_claim_day}"
        return None

    def check_slot_rule(self, slot: int, day: int) -> None:
        """Hold the slot if its rule says today isn't its day."""
        rule = self.slot_mismatch_policies.get(slot)
        if rule == "hold":
            raise SlotHeld(f"Slot {slot}: held by slot mode")
        if rule == "sync" and day == 1:
            self.wait_for_the_others_on_day_one(slot, day)
        if rule == "align":
            self.line_up_with_target(slot, day)

    def wait_for_the_others_on_day_one(self, slot: int, day: int) -> None:
        self.sync_day_one_seen.add(slot)
        waiting = [
            other for other in self.slots
            if self.slot_mismatch_policies.get(other) == "sync" and other not in self.sync_day_one_seen
            and not self.is_empty(other) and not self.claimed_day_one_today(other)
        ]
        if waiting:
            raise SlotHeld(
                f"Slot {slot}: on Day 1, waiting for slots {', '.join(map(str, waiting))} to reach Day 1", day
            )

    def line_up_with_target(self, slot: int, day: int) -> None:
        from xynclaim.settings import alignment_reason

        target = self.sequence_align_targets.get(slot, 1)
        target_day = self.target_day_today(target)
        target_result = next((result for result in self.results if result.slot == target), None)
        if target_result is not None and target_result.status == "held" and target_result.day is not None:
            raise SlotHeld(f"Slot {slot}: waiting to line up with slot {target} (target skipped today)", day)
        if target_day is None:
            self.log(f"Slot {slot}: slot {target}'s day today is unknown; claiming the live Day {day}")
        elif day != target_day:
            raise SlotHeld(alignment_reason(slot, day, target, target_day), day)
        else:
            self.log(f"Slot {slot}: lined up with slot {target} on Day {day}")

    def target_day_today(self, target: int) -> int | None:
        """The day another slot claimed or will claim today, or None if that isn't known."""
        from xynclaim.settings import recorded_day_today

        claimed = self.claimed_days_today.get(target)
        if claimed is not None:
            day, _ = recorded_day_today({"claimed_day": claimed[0], "claimed_utc": claimed[1].isoformat()})
            if day is not None:
                return day
        for result in self.results:
            if result.slot == target and result.status == "failed" and result.day is not None:
                return result.day  # refused today, but its day was read
        saved = claim_state.load_claim_state().get(str(target), {})
        if (day := self.day_clicked_today(saved)) is not None:
            return day
        day, claimed_today = recorded_day_today(saved)
        if target in self.slots and not claimed_today:
            return None
        return day

    def check_expected_day(self, slot: int, day: int, expected_day: int | None) -> None:
        """Compare the panel with what the last claim said would come next."""
        if expected_day is None or day == expected_day:
            return
        if self.slot_mismatch_policies.get(slot) not in {"always", "align", "sync"}:
            raise RuntimeError(
                f"Detected Day {day}, but local history expected Day {expected_day}; "
                "refusing to claim until the streak is checked"
            )
        self.log(
            f"Slot {slot}: WARNING: visible Day {day} differs from local "
            f"Day {expected_day}; using the visible day"
        )
