"""What each slot claimed last, kept in claim_state.json."""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

from xynclaim import paths

DAILY_REWARDS = {
    1: "10 min 2× XP",
    2: "Zeni (Level × 25)",
    3: "Random Dragon Ball (+100 MP if all held)",
    4: "30 min 2× XP",
    5: "Zeni (Level × 50)",
    6: "10 random consumables",
    7: "+200 Mastery Points",
    8: "Zeni (Level × 75)",
    9: "10 random consumables",
    10: "60 min 2× Zeni",
    11: "Zeni (Level × 100)",
    12: "60 min 2× Drops",
    13: "Random Dragon Ball (+100 MP if all held)",
    # If all four Add-On Packs are already owned this becomes 1h of 2x Zeni,
    # 2x Drops and 2x XP instead (per the 2026-01-24 patch note).
    14: "Random Add-On Pack gamepass",
}


def _load_claim_state_unlocked() -> dict[str, dict[str, object]]:
    if not paths.CLAIM_STATE_PATH.exists():
        return {}
    try:
        state = json.loads(paths.CLAIM_STATE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
        backup = paths.CLAIM_STATE_PATH.with_name(f"claim_state.corrupt_{stamp}.json")
        paths.CLAIM_STATE_PATH.replace(backup)
        raise RuntimeError(
            f"Claim state was corrupt and was preserved as {backup.name}"
        ) from error
    if not isinstance(state, dict) or not all(
        isinstance(key, str) and isinstance(record, dict)
        for key, record in state.items()
    ):
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
        backup = paths.CLAIM_STATE_PATH.with_name(f"claim_state.corrupt_{stamp}.json")
        paths.CLAIM_STATE_PATH.replace(backup)
        raise RuntimeError(
            f"Claim state had an invalid structure and was preserved as {backup.name}"
        )
    return state


def load_claim_state() -> dict[str, dict[str, object]]:
    with paths.exclusive_file_lock(paths.STATE_LOCK_PATH):
        return _load_claim_state_unlocked()


def _write_claim_state_unlocked(state: dict[str, dict[str, object]]) -> None:
    temporary = paths.CLAIM_STATE_PATH.with_name(
        f".{paths.CLAIM_STATE_PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as state_file:
            json.dump(state, state_file, indent=2)
            state_file.write("\n")
            state_file.flush()
            os.fsync(state_file.fileno())
        os.replace(temporary, paths.CLAIM_STATE_PATH)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class PendingClaim:
    """A claim that was clicked but not seen to land."""

    day: int
    started_utc: str
    refused: bool = False  # DBOG said "Try Again" until the run gave up
    reported: bool = False  # a run has already counted it as claimed


def read_pending_claim(record: dict[str, object]) -> PendingClaim | None:
    """The slot's note about an unsure claim, or None if there isn't one that makes sense."""
    try:
        note = record["pending_claim"]
        day, started_utc = note["day"], note["started_utc"]
        makes_sense = type(day) is int and 1 <= day <= 14 and datetime.fromisoformat(started_utc).tzinfo
    except (KeyError, TypeError, ValueError):
        return None
    if not makes_sense:
        return None
    return PendingClaim(day, started_utc, note.get("refused") is True, note.get("reported") is True)


def mark_pending_claim(slot: int, day: int) -> None:
    """Atomically preserve evidence immediately before the irreversible click."""
    if not 1 <= slot <= 12 or not 1 <= day <= 14:
        raise ValueError("Pending claim slot/day is out of range")
    with paths.exclusive_file_lock(paths.STATE_LOCK_PATH):
        state = _load_claim_state_unlocked()
        record = dict(state.get(str(slot), {}))
        record["pending_claim"] = {
            "day": day,
            "started_utc": datetime.now(timezone.utc).isoformat(),
        }
        state[str(slot)] = record
        _write_claim_state_unlocked(state)


def add_to_pending_claim(slot: int, fact: str) -> None:
    """Add "refused" or "reported" to the slot's note."""
    with paths.exclusive_file_lock(paths.STATE_LOCK_PATH):
        state = _load_claim_state_unlocked()
        note = state.get(str(slot), {}).get("pending_claim")
        if isinstance(note, dict):
            note[fact] = True
            _write_claim_state_unlocked(state)


def clear_pending_claim(slot: int) -> None:
    """Remove only a provably unsent intent, preserving the prior claim record."""
    with paths.exclusive_file_lock(paths.STATE_LOCK_PATH):
        state = _load_claim_state_unlocked()
        record = state.get(str(slot), {})
        if "pending_claim" in record:
            record.pop("pending_claim")
            _write_claim_state_unlocked(state)


def update_claim_state(
    slot: int,
    day: int,
    verification: str = "unverified",
    received_reward: str | None = None,
    claimed_utc: str | None = None,
) -> None:
    next_day = 1 if day == 14 else day + 1
    with paths.exclusive_file_lock(paths.STATE_LOCK_PATH):
        state = _load_claim_state_unlocked()
        state[str(slot)] = {
            "claimed_day": day,
            "expected_reward": DAILY_REWARDS[day],
            "reward": DAILY_REWARDS[day],
            "verification": verification,
            "received_reward": received_reward,
            "next_day": next_day,
            "next_reward": DAILY_REWARDS[next_day],
            "claimed_utc": claimed_utc or datetime.now(timezone.utc).isoformat(),
        }
        _write_claim_state_unlocked(state)
