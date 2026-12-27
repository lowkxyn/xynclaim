"""The report a run leaves behind, and the files it's saved in."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from xynclaim import APP_NAME, paths

MAX_DIAGNOSTICS = 10
CLICKED_BEFORE = "Claim was clicked before and the panel is gone"
MAX_RECEIPTS = 30
MAX_RUN_REPORTS = 50
MAX_HISTORY_BYTES = 5 * 1024 * 1024


def prune_report_files(pattern: str, keep: int) -> None:
    files = sorted(
        paths.REPORT_DIR.glob(pattern), key=lambda path: path.stat().st_mtime_ns, reverse=True
    )
    for path in files[keep:]:
        path.unlink(missing_ok=True)


def trim_history_file() -> None:
    if not paths.HISTORY_PATH.exists() or paths.HISTORY_PATH.stat().st_size <= MAX_HISTORY_BYTES:
        return
    with paths.HISTORY_PATH.open("rb") as history:
        history.seek(-MAX_HISTORY_BYTES, os.SEEK_END)
        tail = history.read()
    newline = tail.find(b"\n")
    if newline >= 0:
        tail = tail[newline + 1 :]
    temporary = paths.HISTORY_PATH.with_name(f".{paths.HISTORY_PATH.name}.{os.getpid()}.tmp")
    try:
        temporary.write_bytes(tail)
        os.replace(temporary, paths.HISTORY_PATH)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass
class SlotResult:
    slot: int
    status: str
    day: int | None
    seconds: float
    reward: str | None = None
    next_day: int | None = None
    next_reward: str | None = None
    received_reward: str | None = None
    verification: str = "not_applicable"
    receipt_image: str | None = None
    server_route: str = "private"
    detail: str = ""


class PostClaimNavigationFailed(RuntimeError):
    """Preserve a completed result when later work fails."""

    def __init__(
        self, result: SlotResult, error: Exception | KeyboardInterrupt, phase: str = "navigation"
    ) -> None:
        super().__init__(f"Post-result {phase} failed: {type(error).__name__}: {error}")
        self.result = result


@dataclass
class RunReport:
    app_version: str
    started_utc: str
    finished_utc: str
    total_seconds: float
    access_mode: str
    server_profile: str
    configured_slot_count: int
    slots: list[SlotResult]
    errors: list[str]


def what_went_wrong(errors: list) -> str:
    """The first error in plain words. The full text, with the picture's file name, is in the run report."""
    if not errors:
        return ""
    text = re.sub(r"; diagnostic: \S+", "", str(errors[0]))
    text = re.sub(r"\b[A-Z][A-Za-z]+(Error|State|Closed|Lost|Box|Failed): ", "", text)
    return re.sub(r"^(Slot \d+): (?=\1\b)", "", text)


def render_text_report(report: RunReport) -> str:
    lines = [
        f"{APP_NAME} DBOG Daily Claimer run report",
        f"Version:      {report.app_version}",
        f"Server:       {report.server_profile} ({report.access_mode})",
        f"Slot count:   {report.configured_slot_count}",
        f"Started UTC:  {report.started_utc}",
        f"Finished UTC: {report.finished_utc}",
        f"Total time:   {report.total_seconds:.2f}s",
        "",
    ]
    for slot in report.slots:
        if slot.status == "claimed_unverified":
            summary = (
                f"CLAIMED (UNVERIFIED) Day {slot.day}: expected {slot.reward}; "
                f"next Day {slot.next_day}: {slot.next_reward}"
            )
        elif slot.status == "claimed_verified":
            summary = (
                f"CLAIMED Day {slot.day}: received {slot.received_reward}; "
                f"next Day {slot.next_day}: {slot.next_reward}"
            )
        elif slot.status == "claimed_global_locked":
            summary = (
                f"CLAIMED Day {slot.day}: GLOBAL REWARD LOCKED; "
                f"received {slot.received_reward}, expected {slot.reward}; "
                f"next Day {slot.next_day}: {slot.next_reward}"
            )
        elif slot.status == "no_daily":
            if slot.detail.startswith(CLICKED_BEFORE):
                summary = f"NO DAILY; {slot.detail}"
            elif slot.day:
                summary = (
                    f"NO DAILY; last recorded Day {slot.day}: {slot.reward}; "
                    f"next Day {slot.next_day}: {slot.next_reward}"
                )
            else:
                summary = "NO DAILY; streak day not recorded yet"
        elif slot.status == "inspected":
            summary = f"INSPECTED Day {slot.day}: {slot.reward} (not claimed)"
        elif slot.status == "held":
            summary = f"HELD — {slot.detail}"
        elif slot.status == "not_attempted":
            summary = f"NOT ATTEMPTED — {slot.detail}"
        elif slot.status == "slot_missing":
            summary = f"SLOT NOT AVAILABLE — {slot.detail}"
        elif slot.status == "server_code_invalid":
            summary = f"SERVER CODE REJECTED — {slot.detail}"
        else:
            summary = f"FAILED — {slot.detail}"
        if slot.server_route == "public_fallback":
            summary += " [PUBLIC FALLBACK]"
        lines.append(f"Slot {slot.slot:>2}: {summary} ({slot.seconds:.2f}s)")
    if report.errors:
        lines.extend(["", "Errors:", *[f"- {error}" for error in report.errors]])
    return "\n".join(lines) + "\n"


def partial_report_path(report: RunReport) -> Path:
    stamp = re.sub(r"[^a-zA-Z0-9_-]", "_", report.started_utc)
    return paths.REPORT_DIR / f"partial_run_{stamp}.json"


def save_partial_report(report: RunReport) -> None:
    """Keep completed slots durable without adding a second run to history."""
    paths.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    payload = asdict(report)
    payload["in_progress"] = True
    with paths.exclusive_file_lock(paths.REPORT_DIR / ".reports.lock"):
        paths.atomic_write_text(partial_report_path(report), json.dumps(payload, indent=2) + "\n")


def save_report(report: RunReport) -> tuple[Path, Path]:
    paths.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
    json_path = paths.REPORT_DIR / f"run_{stamp}.json"
    text_path = paths.REPORT_DIR / f"run_{stamp}.txt"

    payload = asdict(report)
    with paths.exclusive_file_lock(paths.REPORT_DIR / ".reports.lock"):
        paths.atomic_write_text(json_path, json.dumps(payload, indent=2) + "\n")
        paths.atomic_write_text(text_path, render_text_report(report))
        with paths.exclusive_file_lock(paths.HISTORY_LOCK_PATH):
            with paths.HISTORY_PATH.open("a+b") as history:
                if history.tell():
                    history.seek(-1, os.SEEK_END)
                    if history.read(1) != b"\n":
                        history.write(b"\n")
                history.write(json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n")
                history.flush()
                os.fsync(history.fileno())
            trim_history_file()
            partial_report_path(report).unlink(missing_ok=True)
        prune_report_files("run_*.json", MAX_RUN_REPORTS)
        prune_report_files("run_*.txt", MAX_RUN_REPORTS)
        prune_report_files("partial_run_*.json", MAX_RUN_REPORTS)
    return json_path, text_path
