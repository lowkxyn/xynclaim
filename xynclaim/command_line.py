"""Run XynClaim from a terminal: python -m xynclaim.engine --run"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime

from xynclaim import claim_state, engine, paths, server_access


def parse_slots(value: str) -> list[int]:
    slots: set[int] = set()
    try:
        for part in value.split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                start_text, end_text = part.split("-", 1)
                start, end = int(start_text), int(end_text)
                if start > end:
                    raise argparse.ArgumentTypeError(
                        "Slot ranges must go from lower to higher"
                    )
                slots.update(range(start, end + 1))
            else:
                slots.add(int(part))
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "Slots must be numbers or ranges such as 1,3-5"
        ) from error
    invalid = sorted(slot for slot in slots if slot < 1 or slot > 12)
    if invalid or not slots:
        raise argparse.ArgumentTypeError("Slots must be between 1 and 12")
    return sorted(slots)


def console_log(message: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
    paths.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    with paths.LIVE_LOG_PATH.open("a", encoding="utf-8") as log_file:
        log_file.write(line + "\n")
    print(line, flush=True)


def main() -> int:
    paths.migrate_legacy_data()
    parser = argparse.ArgumentParser(
        prog="python -m xynclaim.engine",
        description="Claim Dragon Generations dailies by slot",
    )
    parser.add_argument("--run", action="store_true", help="Run without the GUI")
    parser.add_argument("--slots", type=parse_slots, default=list(range(1, 13)))
    parser.add_argument(
        "--slot-count",
        type=int,
        choices=range(1, 13),
        default=12,
        metavar="1-12",
        help="Number of character slots available on this account",
    )
    parser.add_argument(
        "--close-when-done",
        action="store_true",
        help="Close Roblox when the run ends (default: leave it on the main menu)",
    )
    parser.add_argument(
        "--public-fallback",
        action="store_true",
        help="Use a public server only after private access is explicitly rejected",
    )
    parser.add_argument(
        "--shared-code-stdin",
        action="store_true",
        help="Read a shared server code from one stdin line without exposing it in process arguments",
    )
    parser.add_argument(
        "--min-claim-day",
        type=int,
        choices=range(1, 15),
        default=1,
        metavar="1-14",
        help="Minimum visible daily streak day required to claim (default: 1)",
    )
    parser.add_argument(
        "--max-claim-day", type=int, choices=range(1, 15), default=14,
        help="Maximum effective streak day allowed to claim (default: 14)",
    )
    parser.add_argument(
        "--inspect",
        "--check-only",
        action="store_true",
        dest="inspect_only",
        help="Inspect every slot's daily streak day without claiming any rewards",
    )
    parser.add_argument(
        "--align",
        action="store_true",
        help="Use automatic sequence planning to align slots with their target slot (slot 1 by default)",
    )
    args = parser.parse_args()

    if args.run:
        unavailable = [slot for slot in args.slots if slot > args.slot_count]
        if unavailable:
            parser.error(
                f"selected slots exceed --slot-count {args.slot_count}: "
                + ", ".join(map(str, unavailable))
            )
        paths.REPORT_DIR.mkdir(parents=True, exist_ok=True)
        server_code = ""
        access_mode = "owner"
        server_profile = "My private server"
        if args.shared_code_stdin:
            server_code = server_access.normalize_server_code(sys.stdin.readline())
            access_mode = "shared"
            server_profile = "Shared private server"
        run_display = "primary"
        mute_roblox = False
        low_graphics = False
        low_cpu_priority = False
        slot_mismatch_policies = None
        settings = None
        try:
            from xynclaim.settings import load_settings

            settings = load_settings(paths.SETTINGS_PATH, args.slot_count)
            run_display = settings.run_monitor
            mute_roblox = settings.mute_roblox
            low_graphics = settings.low_graphics
            low_cpu_priority = settings.low_cpu_priority
            slot_mismatch_policies = {
                slot: settings.sequence_modes.get(slot, "always")
                for slot in args.slots
            }
        except Exception as error:
            parser.error(f"Cannot load run settings: {error}")

        slots_to_run = args.slots
        if args.align and settings is not None:
            from xynclaim.settings import plan_sequence_claims

            decision = plan_sequence_claims(settings, args.slots, claim_state.load_claim_state())
            due_slots = list(decision.due_slots)
            if not due_slots:
                console_log(
                    f"Sequence planner: no selected slots are due today (held: {', '.join(map(str, decision.held_slots)) or 'none'})"
                )
                return 0
            console_log(
                f"Sequence planner: due = {', '.join(map(str, due_slots))}, held = {', '.join(map(str, decision.held_slots)) or 'none'}"
            )
            slots_to_run = due_slots

        report = engine.DBOGRunner(
            slots_to_run,
            console_log,
            close_when_done=args.close_when_done,
            configured_slot_count=args.slot_count,
            access_mode=access_mode,
            server_code=server_code,
            server_profile=server_profile,
            allow_public_fallback=args.public_fallback,
            run_display=run_display,
            mute_roblox=mute_roblox,
            low_graphics=low_graphics,
            low_cpu_priority=low_cpu_priority,
            slot_mismatch_policies=slot_mismatch_policies,
            sequence_align_targets=settings.sequence_align_targets,
            min_claim_day=args.min_claim_day,
            max_claim_day=args.max_claim_day,
            inspect_only=args.inspect_only,
        ).run()
        print(json.dumps(asdict(report), indent=2))
        return 1 if report.errors else 0

    from xynclaim.bridge import launch_webview

    launch_webview()
    return 0
