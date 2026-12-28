"""One run, start to finish: open Roblox, take each slot in turn, put everything back.

Where the steps are:
  roblox_session.py  open Roblox, close it, put the PC back how it was
  pausing.py         stand still between two slots, and carry on
  slot_plan.py       which slots are left, and whether today is the day to claim one
  slot_claimer.py    one slot: open its server, read the panel, claim, go back
  daily_panel.py     read the Daily Rewards panel and press Claim
  menus.py           get from one DBOG screen to another
  game_screen.py     look, click and wait
"""
from __future__ import annotations

import sys
import threading
from datetime import datetime, timezone
from typing import Callable

from xynclaim import APP_VERSION, claim_state, mouse_keyboard, reports, roblox_window, server_access, vision
from xynclaim.errors import (
    ClaimRefused, FocusLost, JoinCodeRejected, ResetPassed, RobloxClosed, RunStopped, SlotHeld, SlotUnavailable, TookTooLong,
)
from xynclaim.game_screen import SLOT_SECONDS
from xynclaim.pausing import Pausing
from xynclaim.reports import PostClaimNavigationFailed, RunReport, SlotResult
from xynclaim.roblox_window import RobloxGeometry
from xynclaim.settings import next_daily_reset
from xynclaim.slot_claimer import SlotClaimer
from xynclaim.window_size import WindowRestore


class DBOGRunner(Pausing, SlotClaimer):
    def __init__(
        self,
        slots: list[int],
        log: Callable[[str], None],
        stop_event: threading.Event | None = None,
        close_when_done: bool = False,
        access_mode: str = "owner",
        server_code: str = "",
        server_profile: str = "",
        configured_slot_count: int = 12,
        allow_public_fallback: bool = False,
        run_display: str = "current",
        mute_roblox: bool = False,
        low_graphics: bool = False,
        low_cpu_priority: bool = False,
        slot_mismatch_policies: dict[int, str] | None = None,
        min_claim_day: int = 1,
        inspect_only: bool = False,
        max_claim_day: int = 14,
        stop_on_focus_loss: bool = True,
        sequence_align_targets: dict[int, int] | None = None,
        pause_event: threading.Event | None = None,
        make_room: Callable[[int], None] = lambda roblox: None,
        bring_back: Callable[[], None] = lambda: None,
    ) -> None:
        self.slots = slots
        self._log = log
        self.stop_event = stop_event or threading.Event()
        self.close_when_done = close_when_done
        self.inspect_only = inspect_only
        if access_mode not in {"owner", "shared"}:
            raise ValueError("access_mode must be 'owner' or 'shared'")
        self.access_mode = access_mode
        self.server_code = server_access.normalize_server_code(server_code) if access_mode == "shared" else ""
        self.server_profile = server_access.normalize_profile_name(
            server_profile, access_mode, self.server_code
        )
        if configured_slot_count < 1 or configured_slot_count > 12:
            raise ValueError("Configured slot count must be between 1 and 12")
        self.configured_slot_count = configured_slot_count
        self.allow_public_fallback = allow_public_fallback
        if run_display not in {"current", "primary", "secondary"}:
            raise ValueError("run_display must be current, primary, or secondary")
        self.run_display = run_display
        self.mute_roblox = mute_roblox
        self.low_graphics = low_graphics
        self.low_cpu_priority = low_cpu_priority
        policies = dict(slot_mismatch_policies or {})
        if any(
            not isinstance(slot, int)
            or not 1 <= slot <= 12
            or policy not in {"always", "align", "hold", "sync"}
            for slot, policy in policies.items()
        ):
            raise ValueError(
                "slot_mismatch_policies must map slot numbers to always, align, hold, or sync"
            )
        self.slot_mismatch_policies = policies
        from xynclaim.settings import order_sequence_slots, validate_sequence

        self.sequence_align_targets = dict(sequence_align_targets or {})
        validate_sequence(policies, self.sequence_align_targets, configured_slot_count)
        self.slots = order_sequence_slots(slots, policies, self.sequence_align_targets)
        self.sync_day_one_seen: set[int] = set()
        self.claimed_days_today: dict[int, tuple[int, datetime]] = {}
        if not 1 <= min_claim_day <= 14:
            raise ValueError("min_claim_day must be between 1 and 14")
        self.min_claim_day = min_claim_day
        if not min_claim_day <= max_claim_day <= 14:
            raise ValueError("max_claim_day must be between min_claim_day and 14")
        self.max_claim_day = max_claim_day
        self.detector = vision.VisualDetector()
        # ScreenCapture is created after the client window is normalized to 1080p.
        self.capture: vision.ScreenCapture | None = None
        self.input = mouse_keyboard.DirectInput()
        self.geometry: RobloxGeometry | None = None
        self.roblox_pid: int | None = None
        self.roblox_handle: int | None = None
        self.run_mutex: int | None = None
        self.results: list[SlotResult] = []
        self.errors: list[str] = []
        self.queue = list(self.slots)  # grows if held Day 1 slots get a second visit
        self.position = -1  # where in the queue the run is
        self.started: float | None = None
        # What put_everything_back has to undo.
        self._window_restore: WindowRestore | None = None
        self._shared_code_may_be_visible = False
        self._audio_restore: list[tuple[object, bool]] = []
        self._audio_com = None
        self._original_priority: int | None = None
        self._graphics_restore_level: int | None = None
        self._graphics_at_lowest = False
        self._display_awake = False
        self.mark_pending_claim = claim_state.mark_pending_claim
        # Switching away from Roblox stops the run instead of pulling Roblox back to
        # the front. Armed once window setup is done.
        self.stop_on_focus_loss = stop_on_focus_loss
        self._focus_stop_armed = False
        self._tidying_up = False
        self.in_the_app = False  # waiting because you're in XynClaim's window
        self.make_room = make_room  # moves XynClaim's window off this Roblox window
        self.bring_back = bring_back  # and this undoes it
        self.pause_event = pause_event or threading.Event()  # set: you want a pause. Cleared: carry on
        self.paused = False  # standing still, with the PC back to normal
        self.paused_since = 0.0
        self._covered_since: float | None = None  # when a window was first seen over the button to click
        self._not_clicked_since: float | None = None  # when clicks started being left out, see click_left_out
        self._last_left_out = 0.0
        self._mouse_was_moved = False
        self._slot_ends_at: float | None = None  # when the slot the run is in has had enough time
        self.pause_problem = ""  # why Resume didn't work
        self.confirmed_roblox: int | None = None  # the only process Resume may go on with
        self.opens_its_own = False  # Resume opens Roblox itself, so one that's there already isn't the run's
        self.last_slot_failed = False
        self.try_again_presses: dict[int, int] = {}
        self.day_misread = False  # in this slot the panel's day and streak didn't go together once
        self.not_put_back = ""  # what a pause couldn't put back
        self.game_ready = False  # on DBOG's menu, so the slots can start or go on
        self.opened_roblox = False  # the run opened this Roblox itself, so it may do that again
        self._paused_seconds = 0.0
        self._clock_stopped_at: float | None = None

    def run(self) -> RunReport:
        self.sync_day_one_seen = set()
        self.queue, self.position = list(self.slots), -1
        self.game_ready = self.last_slot_failed = False
        self.try_again_presses = {}
        roblox_window.ensure_default_desktop()
        self._covered_since = self._not_clicked_since = self._slot_ends_at = None
        self.started, self.started_utc = self.clock(), datetime.now(timezone.utc)
        self.resets_at = next_daily_reset()
        try:
            self.check_stopped()
            if roblox_window.pc_is_locked():
                raise RuntimeError("The PC is locked, and a run needs its screen. Leave it on and unlocked")
            self.acquire_run_mutex()
            self.open_game_or_pause()
            self.visit_slots()
        except (RunStopped, KeyboardInterrupt):
            self.stop_event.set()
            self.errors.append("Run stopped by user")
            self.record_unsure_claims()
            self.skip_the_rest(
                "Run stopped by user", "Run stopped before the Day 1 revisit", include_current=not self.paused
            )
            self.log("Run stopped")
        except ResetPassed as error:
            self.errors.append(str(error))
            self.record_unsure_claims()
            missed = "The daily reset passed while the run was paused"
            self.skip_the_rest(missed, missed)
            self.log(str(error))
        except Exception as error:
            detail = f"{type(error).__name__}: {error}"
            self.errors.append(detail)
            self.skip_the_rest("Run stopped before this slot could be attempted", include_current=True)
            self.log(f"RUN FAILED — {detail}")
        finally:
            # While paused you may be playing in that Roblox.
            self.put_everything_back(close_roblox=self.close_when_done and not self.paused)
            self.let_go_of_roblox()
            self.release_run_mutex()

        report = self.make_report()
        try:
            reports.save_report(report)
        except OSError as error:
            message = f"Report could not be saved: {type(error).__name__}: {error}"
            report.errors.append(message)
            self.log(message)
        return report

    def seconds_so_far(self) -> float:
        """How long the run has worked. Waiting for you doesn't count."""
        return 0.0 if self.started is None else max(0.0, self.clock() - self.started)

    def visit_slots(self) -> None:
        """Take the slots one by one. The queue can grow: see plan_second_visits."""
        while self.position + 1 < len(self.queue):
            if self.pause_event.is_set() or not self.game_ready:
                self.pause()
            self.position += 1
            self.resets_at = next_daily_reset()  # not when it pauses: finishing a slot can take past the reset
            self.check_stopped()
            try:
                can_carry_on = self.attempt_slot(self.queue[self.position])
            finally:
                if self.results:
                    reports.save_partial_report(self.make_report())
                self.plan_second_visits()
            if not can_carry_on:
                return

    def attempt_slot(self, slot: int) -> bool:
        """Do one slot and write down how it went. False means the run has to end here."""
        began = self.clock()

        def record(status: str, detail: str, day: int | None = None) -> None:
            seconds = round(self.clock() - began, 2)
            self.record_result(SlotResult(slot, status, day, seconds, detail=detail))

        try:
            self._slot_ends_at = self.clock() + SLOT_SECONDS
            try:
                self.day_misread = False
                result = self.try_twice(slot)
            finally:
                self._slot_ends_at = None
        except (RunStopped, ResetPassed):
            raise
        except PostClaimNavigationFailed as error:
            self.record_result(error.result)
            if isinstance(error.__cause__, (RunStopped, KeyboardInterrupt)):
                raise RunStopped from error  # stopped on the way back, which isn't a failure
            if self.left_for_a_pause(error.__cause__):
                return True
            detail = str(error) + self.picture_of_failure(
                f"slot_{slot}_post_result_navigation", ignored=(Exception, KeyboardInterrupt)
            )
            self.log(f"Slot {slot}: RESULT PRESERVED — {detail}")
            can_carry_on = self.back_to_the_menu(error.__cause__)
            full_disk = isinstance(error.__cause__, OSError) and not isinstance(error.__cause__, TimeoutError)
            if not can_carry_on or full_disk:
                self.errors.append(f"Slot {slot}: {detail}")
            if can_carry_on:
                return True
            self.skip_the_rest("Run stopped after post-result navigation failed")
            return False
        except SlotUnavailable as error:
            self.log(f"Slot {slot}: not available — {error}")
            record("slot_missing", str(error))
            self.last_slot_failed = False
            return True
        except SlotHeld as error:
            self.log(f"Slot {slot}: HELD — {error}")
            record("held", str(error), error.day)
            return self.leave_held_slot(slot)
        except ClaimRefused as error:
            self.log(f"Slot {slot}: NOT CLAIMED — {error}")
            self.errors.append(f"Slot {slot}: {error}")
            record("failed", str(error), error.day)
            return self.leave_held_slot(slot)
        except JoinCodeRejected as error:
            self.log(f"Slot {slot}: SERVER CODE REJECTED — {error}")
            self.errors.append(f"Slot {slot}: {error}")
            record("server_code_invalid", str(error))
            rejected = "The selected server access was rejected"
            self.skip_the_rest(rejected, rejected)
            return False
        except FocusLost as error:
            self.log(f"Slot {slot}: STOPPED SAFELY — {error}")
            self.errors.append(f"Slot {slot}: {error}")
            record("failed", str(error))
            self.record_unsure_claim(slot)
            self.skip_the_rest("Run stopped after Roblox lost focus")
            return False
        except Exception as error:
            detail = f"{type(error).__name__}: {error}" + self.picture_of_failure(f"slot_{slot}_failure")
            self.log(f"Slot {slot}: FAILED — {detail}")
            self.errors.append(f"Slot {slot}: {detail}")
            record("failed", detail)
            self.record_unsure_claim(slot)
            # Two slots in a row means it isn't the slot.
            if not self.last_slot_failed and self.back_to_the_menu(error):
                self.last_slot_failed = True
                return True
            self.skip_the_rest("Run stopped after an unrecognized or unsafe game state")
            return False
        self.record_result(result)
        self.last_slot_failed = False
        remaining = len(self.queue) - self.position - 1
        self.log(f"Slot {slot}: complete ({remaining} remaining)")
        return True

    def try_twice(self, slot: int) -> SlotResult:
        """finish_slot, and once more from the main menu if something went wrong.

        If that was after clicking Claim, the note in claim_state.json is still there and
        settle_pending_claim finds out what happened. So this can't claim a slot twice.
        """
        try:
            return self.finish_slot(slot)
        except (
            SlotUnavailable, SlotHeld, ClaimRefused, PostClaimNavigationFailed, FocusLost, RobloxClosed, TookTooLong,
        ):
            raise  # trying again wouldn't change these
        except (RuntimeError, TimeoutError) as error:
            detail = f"{type(error).__name__}: {error}" + self.picture_of_failure(f"slot_{slot}_first_try")
            if not self.back_to_the_menu(error):
                raise
            self.log(f"Slot {slot}: trying again after {detail}")
        return self.finish_slot(slot)

    def back_to_the_menu(self, error: BaseException | None) -> bool:
        """Something went wrong in a slot. Set the game up again, so it doesn't cost the other slots.

        False means it didn't work, or shouldn't be tried: you left, or closed Roblox. If you left after
        pressing PAUSE that's fine, and the game isn't ready until after the pause.
        """
        if isinstance(error, (FocusLost, RobloxClosed)) or not self.process_running():
            return False
        self.log("Something went wrong, so going back to the main menu")
        try:
            self.set_up_again()
        except RunStopped:
            raise
        except Exception as problem:
            if self.left_for_a_pause(problem):
                return True
            if isinstance(problem, FocusLost):
                raise
            self.log(f"Couldn't get back to the main menu: {type(problem).__name__}: {problem}")
            return False
        return True

    def leave_held_slot(self, slot: int) -> bool:
        """A held slot is still in its server. Go back to the menu for the next one."""
        self.last_slot_failed = False
        try:
            self.return_to_main_menu()
        except RunStopped:
            raise
        except Exception as error:
            if self.left_for_a_pause(error) or self.back_to_the_menu(error):
                return True
            detail = f"Slot {slot}: held-result navigation failed: {type(error).__name__}: {error}"
            self.errors.append(detail)
            self.log(detail)
            self.skip_the_rest("Navigation failed after a held slot")
            return False
        return True

    def record_unsure_claims(self) -> None:
        """The run ends early. A slot whose Claim was clicked may still be waiting for its second try."""
        for slot in self.slots:
            if not any(result.slot == slot and result.status.startswith(("claimed", "no_daily")) for result in self.results):
                self.record_unsure_claim(slot)

    def record_unsure_claim(self, slot: int) -> None:
        """If the run ends right after the Claim click, say so. "Not attempted" would be wrong."""
        pending = claim_state.read_pending_claim(claim_state.load_claim_state().get(str(slot), {}))
        if pending is None or pending.refused:
            return
        if datetime.fromisoformat(pending.started_utc) < self.started_utc:
            return
        self.record_result(SlotResult(
            slot, "failed", pending.day, 0.0,
            detail=f"Claim was clicked for Day {pending.day}, but the run couldn't see whether it landed. "
                   "The next run finds out",
        ))

    def picture_of_failure(self, name: str, ignored: type | tuple = Exception) -> str:
        """Save what was on screen, and return a note that names the file."""
        if self.capture is None:
            return ""
        try:
            return f"; diagnostic: {self.save_diagnostic(self.screenshot(), name).name}"
        except ignored:
            return ""

    def make_report(self) -> RunReport:
        if self.server_code:
            self.errors = [server_access.redact_secret(error, self.server_code) for error in self.errors]
            for result in self.results:
                result.detail = server_access.redact_secret(result.detail, self.server_code)
        return RunReport(
            app_version=APP_VERSION,
            started_utc=self.started_utc.isoformat(),
            finished_utc=datetime.now(timezone.utc).isoformat(),
            total_seconds=round(self.seconds_so_far(), 2),
            access_mode=self.access_mode,
            server_profile=self.server_profile,
            configured_slot_count=self.configured_slot_count,
            slots=self.results,
            errors=self.errors,
        )


if __name__ == "__main__":
    from xynclaim.command_line import main

    sys.exit(main())
