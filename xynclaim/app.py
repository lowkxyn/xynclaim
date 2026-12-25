"""XynClaim desktop entry point."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from xynclaim import claim_state, engine, paths, roblox_window
from xynclaim import schedule
from xynclaim.settings import SettingsError, default_settings, load_settings
from xynclaim.bridge import XynClaimAPI, launch_webview


IDLE_KICK_SECONDS = 20 * 60  # Roblox disconnects a player who does nothing for this long
UNUSED_WINDOW_SECONDS = 10 * 60


def roblox_in_use() -> bool:
    """Whether someone may be playing. A Roblox that was only left open doesn't count: every run
    leaves one behind unless it's set to close it, and that would block the next night's run."""
    if not engine.DBOGRunner.roblox_running() or roblox_window.seconds_since_last_input() >= IDLE_KICK_SECONDS:
        return False
    return bool(roblox_window.roblox_pids_with_visible_windows()) or not roblox_window.stuck_roblox_pids()


def close_when_unused(api: XynClaimAPI) -> None:
    """Close a scheduled window some time after its run, or they pile up. Not if you clicked in it."""
    worker = api._worker
    if worker is not None:
        worker.join()
    close_at = time.monotonic() + UNUSED_WINDOW_SECONDS
    while time.monotonic() < close_at:
        time.sleep(5)
        if api._window_used or api._close_requested or api._worker is not worker:
            return
    api.window_action("close")


def scheduled_start(api: XynClaimAPI) -> None:
    try:
        if api._close_requested:
            return
        settings = load_settings(api.settings_path)
        if not settings.schedule_enabled:
            api._safe_log("Scheduled run skipped because automatic runs are off")
            return
        if settings.access_mode != "owner":
            api.report_missed_run("Automatic runs need your own server, but XynClaim is set to a friend's code")
            close_when_unused(api)
            return
        if roblox_in_use():
            if settings.schedule_roblox_busy == "skip":
                api.report_missed_run("Automatic run skipped because Roblox was in use")
                close_when_unused(api)
                return
            with api._lock:
                if api._close_requested or (api._worker is not None and api._worker.is_alive()):
                    return
                api._scheduled_waiting = True
                api._status = "waiting"
            api._safe_log("Roblox is in use; the automatic run will wait up to 2 hours")
            try:
                for _ in range(24):
                    if api._stop_event.wait(300):
                        api._safe_log("Scheduled run cancelled")
                        return
                    if not roblox_in_use():
                        break
                else:
                    api.report_missed_run("Automatic run given up because Roblox was in use for 2 hours")
                    if not api._window_used:
                        with api._lock:
                            api._close_requested = True
                        api.window_action("close")
                    return
            finally:
                with api._lock:
                    api._scheduled_waiting = False
                    if api._status in {"waiting", "stopping"}:
                        api._status = "idle"
        if api._close_requested or api._stop_event.is_set():
            return
        # Preferences can change during the two-hour wait.
        settings = load_settings(api.settings_path)
        if not settings.schedule_enabled or settings.access_mode != "owner":
            api._safe_log("Scheduled run cancelled because saved preferences changed")
            return
        run = {"slot_count": settings.slot_count, "slots": list(settings.slots),
               "access_mode": "owner", "close_when_done": settings.close_when_done,
               "public_fallback": settings.public_fallback,
               "scheduled_day1": settings.schedule_day1}
        try:
            claim_state.load_claim_state()
        except RuntimeError as error:  # it was damaged and has been put aside, so the run goes by the panels
            api._safe_log(str(error))
        api.start_run(run)
        close_when_unused(api)
    except (OSError, RuntimeError, ValueError) as error:
        if api._close_requested or (api._worker is not None and api._worker.is_alive()):
            api._safe_log(f"Automatic run not started: {error}")  # you were quicker
            return
        api.report_missed_run(f"Automatic run not started: {error}")
        close_when_unused(api)


def main(argv: list[str] | None = None) -> None:
    arguments = sys.argv[1:] if argv is None else argv
    if any(argument != "--scheduled" for argument in arguments):
        raise SystemExit("Usage: xynclaim_app.py [--scheduled]")
    scheduled = "--scheduled" in arguments
    paths.migrate_legacy_data()
    schedule_error = ""
    settings_valid = True
    try:
        settings = load_settings(paths.SETTINGS_PATH)
    except SettingsError as error:
        settings = default_settings()
        schedule_error = str(error)
        settings_valid = False
    if settings.schedule_enabled:
        app_path = (
            Path(sys.executable) if getattr(sys, "frozen", False)
            else Path(__file__).resolve().with_name("__main__.py")
        )
        try:
            schedule.sync_task(settings, app_path, frozen=bool(getattr(sys, "frozen", False)))
        except RuntimeError as error:
            schedule_error = f"Scheduled task could not be updated: {error}"

    def ready(api: XynClaimAPI) -> None:
        if schedule_error:
            api._safe_log(schedule_error)
        if scheduled and settings_valid:
            scheduled_start(api)
        elif scheduled:
            api.report_missed_run(f"Automatic run not started: {schedule_error}")
            close_when_unused(api)

    launch_webview(scheduled=scheduled, on_ready=ready if scheduled or schedule_error else None)


if __name__ == "__main__":
    main()
