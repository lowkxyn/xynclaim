import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

from xynclaim import claim_state, errors, paths, reports
from test_core import bare_runner
from xynclaim.history import read_history


def pending_runner(day):
    runner = bare_runner()
    runner.open_private_slot = mock.Mock()
    runner.wait_for_daily_or_world = mock.Mock(return_value=("daily", "daily"))
    runner.tap = mock.Mock()
    runner.detect_claim_day = mock.Mock(return_value=day)
    runner.click_claim_button = mock.Mock()
    runner.return_to_main_menu = mock.Mock()
    return runner


@pytest.mark.parametrize("inspect", [False, True])
@pytest.mark.parametrize("hours_ago", [0, 24, 24 * 9])
def test_no_panel_is_not_proof_that_an_unsure_claim_landed(engine_files, hours_ago, inspect):
    claim_state.mark_pending_claim(1, 5)
    state = json.loads(paths.CLAIM_STATE_PATH.read_text(encoding="utf-8"))
    clicked = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    state["1"]["pending_claim"]["started_utc"] = clicked.isoformat()
    paths.CLAIM_STATE_PATH.write_text(json.dumps(state), encoding="utf-8")
    runner = pending_runner(5)
    runner.wait_for_daily_or_world.return_value = ("world", "world")
    runner.wait_for_daily_grace = mock.Mock(return_value=(False, None))

    runner.inspect_only = inspect
    before = claim_state.load_claim_state()

    result = runner.process_slot(1)

    assert result.status == "no_daily" and ("most likely landed" in result.detail) == (hours_ago == 0)
    # The note stays either way, so the next panel can settle it.
    assert claim_state.load_claim_state() == before
    runner.click_claim_button.assert_not_called()


def test_day_one_after_a_broken_streak_does_not_prove_an_unsure_day_fourteen(engine_files):
    claim_state.update_claim_state(1, 13)
    claim_state.mark_pending_claim(1, 14)
    runner = pending_runner(1)
    runner.min_claim_day = 2
    runner.detector.matches.side_effect = lambda _frame, name: (name == "restore_streak", 0.9)

    assert runner.process_slot(1).status == "held"

    saved = claim_state.load_claim_state()["1"]
    assert saved["claimed_day"] == 13 and "pending_claim" not in saved
    runner.click_claim_button.assert_not_called()


def test_healthy_advanced_panel_preserves_the_pending_attempt_time(engine_files):
    attempted = "2026-09-29T01:20:00+00:00"
    paths.CLAIM_STATE_PATH.write_text(json.dumps({"1": {
        "next_day": 5, "pending_claim": {"day": 5, "started_utc": attempted},
    }}), encoding="utf-8")
    runner = pending_runner(6)
    runner.min_claim_day = 7

    result = runner.process_slot(1)

    saved = claim_state.load_claim_state()["1"]
    assert result.status == "held" and saved["claimed_day"] == 5
    assert saved["claimed_utc"] == attempted
    assert saved["verification"] == "reconciled"
    runner.click_claim_button.assert_not_called()


@pytest.mark.parametrize("tail", [b'{"started_utc":', b'{"message":"\xe2\x82'])
def test_truncated_history_tail_cannot_swallow_the_next_report(engine_files, tail):
    previous = {"started_utc": "previous", "slots": []}
    paths.HISTORY_PATH.write_bytes(json.dumps(previous).encode() + b"\n" + tail)
    report = reports.RunReport("test", "new", "end", 1, "owner", "test", 1, [], [])

    reports.save_report(report)

    assert [record["started_utc"] for record in read_history(paths.HISTORY_PATH)] == ["previous", "new"]


def test_ctrl_c_saves_already_completed_slots(run_environment):
    runner = run_environment()
    runner.process_slot.side_effect = [reports.SlotResult(1, "claimed_unverified", 5, 1), KeyboardInterrupt()]

    try:
        report = runner.run()
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C skipped the completed-slot report")

    assert [slot.status for slot in report.slots] == ["claimed_unverified", "not_attempted"]
    reports.save_report.assert_called_once_with(report)


def test_completed_slot_is_durable_before_the_next_slot_can_crash(run_environment):
    runner = run_environment()
    observed = []

    def process(slot):
        if slot == 1:
            return reports.SlotResult(1, "claimed_unverified", 5, 1)
        observed.extend(read_history(paths.HISTORY_PATH))
        raise SystemExit("simulated process exit")

    runner.process_slot.side_effect = process
    with pytest.raises(SystemExit):
        runner.run()

    assert len(observed) == 1
    assert observed[0]["slots"][0]["status"] == "claimed_unverified"


@pytest.mark.parametrize("note", [
    {"day": True, "started_utc": "2026-09-29T01:20:00+00:00"},
    {"day": 15, "started_utc": "2026-09-29T01:20:00+00:00"},
    {"day": 5}, {"day": 5, "started_utc": "2026-09-29T01:20:00"}, {"day": 5, "started_utc": 7}, "invalid", None,
])
def test_a_note_that_makes_no_sense_is_dropped_and_proves_nothing(engine_files, note):
    paths.CLAIM_STATE_PATH.write_text(json.dumps({"1": {"claimed_day": 4, "pending_claim": note}}), encoding="utf-8")
    runner = pending_runner(6)

    saved = runner.settle_pending_claim(1, 6, broken_streak=False)

    assert saved == claim_state.load_claim_state()["1"] == {"claimed_day": 4}


@pytest.mark.parametrize("offered", [5, 1, 9])
def test_a_day_the_panel_offers_is_claimed_whatever_an_old_note_says(engine_files, offered):
    claim_state.update_claim_state(1, 4)
    claim_state.mark_pending_claim(1, 5)
    runner = pending_runner(offered)
    runner.slot_mismatch_policies = {1: "always"}
    runner.read_and_save_receipt = mock.Mock()

    result = runner.process_slot(1)

    assert result.status == "claimed_unverified" and result.day == offered
    saved = claim_state.load_claim_state()["1"]
    assert saved["claimed_day"] == offered and "pending_claim" not in saved


def test_maximum_day_hold_preserves_public_fallback_route(monkeypatch):
    runner = pending_runner(5)
    runner.allow_public_fallback = True
    runner.max_claim_day = 1
    runner.open_private_slot.side_effect = errors.JoinCodeRejected()
    runner.open_public_fallback = mock.Mock()
    monkeypatch.setattr(claim_state, "load_claim_state", mock.Mock(return_value={}))

    result = runner.process_slot(1)

    assert result.status == "held" and result.server_route == "public_fallback"
    runner.click_claim_button.assert_not_called()


def test_partial_checkpoint_updates_then_promotes_without_counting_twice(engine_files):
    report = reports.RunReport(
        "test", "2026-09-30T01:20:00+00:00", "2026-09-30T01:21:00+00:00", 60,
        "owner", "test", 2, [reports.SlotResult(1, "claimed_unverified", 5, 1)], [],
    )
    reports.save_partial_report(report)
    report.slots.append(reports.SlotResult(2, "claimed_verified", 5, 1))
    reports.save_partial_report(report)
    records = read_history(paths.HISTORY_PATH)
    assert len(records) == 1 and len(records[0]["slots"]) == 2
    assert len(list(engine_files.glob("partial_run_*.json"))) == 1

    reports.save_report(report)

    records = read_history(paths.HISTORY_PATH)
    assert len(records) == 1 and len(records[0]["slots"]) == 2
    assert not list(engine_files.glob("partial_run_*.json"))
    assert "in_progress" not in records[0]
    # A failed checkpoint deletion after finalization must not double totals.
    reports.save_partial_report(report)
    assert len(read_history(paths.HISTORY_PATH)) == 1


def test_checkpoint_write_failure_stops_before_another_slot(run_environment, monkeypatch):
    runner = run_environment()
    runner.process_slot.side_effect = lambda slot: reports.SlotResult(slot, "claimed_unverified", 5, 1)
    monkeypatch.setattr(reports, "save_partial_report", mock.Mock(side_effect=OSError("checkpoint disk full")))

    report = runner.run()

    assert runner.process_slot.call_count == 1
    assert [slot.status for slot in report.slots] == ["claimed_unverified", "not_attempted"]
    assert any("checkpoint disk full" in error for error in report.errors)


def test_partial_checkpoint_redacts_private_code_before_persisting(run_environment):
    runner = run_environment(server_code="private-code", slots=[1])
    runner.process_slot.side_effect = lambda slot: reports.SlotResult(
        slot, "held", 5, 1, detail="cannot use private-code",
    )
    runner.errors.append("private-code was rejected")

    report = runner.run()

    payload = reports.partial_report_path(report).read_text(encoding="utf-8")
    assert "private-code" not in payload and "[REDACTED]" in payload


def test_failed_atomic_checkpoint_replace_keeps_the_previous_complete_record(engine_files, monkeypatch):
    report = reports.RunReport(
        "test", "2026-09-30T01:20:00+00:00", "2026-09-30T01:21:00+00:00", 60,
        "owner", "test", 2, [reports.SlotResult(1, "claimed_unverified", 5, 1)], [],
    )
    reports.save_partial_report(report)
    before = reports.partial_report_path(report).read_bytes()
    report.slots.append(reports.SlotResult(2, "claimed_unverified", 5, 1))
    monkeypatch.setattr(os, "replace", mock.Mock(side_effect=OSError("replace denied")))

    with pytest.raises(OSError, match="replace denied"):
        reports.save_partial_report(report)

    assert reports.partial_report_path(report).read_bytes() == before
    assert not list(engine_files.glob("*.tmp"))


def test_readable_history_survives_unavailable_checkpoint_directory(engine_files, monkeypatch):
    previous = {"started_utc": "previous", "slots": []}
    paths.HISTORY_PATH.write_text(json.dumps(previous) + "\n", encoding="utf-8")
    monkeypatch.setattr(Path, "glob", mock.Mock(side_effect=OSError("directory unavailable")))

    assert read_history(paths.HISTORY_PATH) == [previous]
