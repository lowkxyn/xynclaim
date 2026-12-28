"""Runs that are cut off, paused or knocked over at an awkward moment, against the pretend game."""
import http.client
from dataclasses import replace
from datetime import datetime, timezone
from unittest import mock

import cv2
import numpy as np
import pytest

from fake_game import OTHER_APP, ROBLOX, XYNCLAIM, Slot
from test_core import bare_runner
from test_whole_runs import outcomes
from xynclaim import bridge, claim_state, ocr, paths, stats, webhook
from xynclaim.history import read_history
from xynclaim.reports import SlotResult
from xynclaim.settings import default_settings, save_settings
from xynclaim.slot_claimer import Visit

DAY_ONE_TOGETHER = {1: "sync", 2: "sync"}


def december(day, hour=0, minute=30):
    return dict(started=datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc))


def right_after_the_claim_click(game, act):
    """Do this once, a blink after the first click on the Claim button."""
    click = game._click_daily

    def clicked(x, y):
        if 712 <= y < 765:
            game.after(0.05, act)
            game._click_daily = click
        return click(x, y)

    game._click_daily = clicked


def fails_once(runner, name, error):
    step = getattr(runner, name)

    def fail(*_args, **_options):
        setattr(runner, name, step)
        raise error

    setattr(runner, name, fail)


# A claim nobody saw land still says which day the slot was on


def test_the_day_of_an_unsure_claim_counts_for_lining_up(play):
    note = {"day": 5, "started_utc": "2026-12-25T00:10:00+00:00"}
    saved = {"1": {"claimed_day": 4, "next_day": 5, "claimed_utc": "2026-12-24T00:40:00+00:00", "pending_claim": note}}

    game, report = play({1: Slot(streak=5, daily=False), 2: Slot(streak=8)}, saved=saved,
                        slot_mismatch_policies={1: "always", 2: "align"}, sequence_align_targets={2: 1})

    assert game.claims == [] and outcomes(report)[2] == "held"


def test_an_unsure_claim_of_yesterday_says_nothing_about_today(play):
    note = {"day": 5, "started_utc": "2026-12-24T00:10:00+00:00"}

    game, _ = play({1: Slot(daily=False), 2: Slot(streak=8)}, saved={"1": {"pending_claim": note}},
                   slot_mismatch_policies={1: "always", 2: "align"}, sequence_align_targets={2: 1})

    assert game.claims == [(2, 9)]


def test_day_one_line_up_goes_on_after_a_cut_off_run(play):
    slots = {1: Slot(), 2: Slot()}
    first, _ = play(slots, lambda game, _runner: right_after_the_claim_click(game, lambda: game.player_opens(OTHER_APP)),
                    slot_mismatch_policies=DAY_ONE_TOGETHER, game=december(25))
    again, report = play(slots, slot_mismatch_policies=DAY_ONE_TOGETHER, game=december(25, 2))

    assert sorted(first.claims + again.claims) == [(1, 1), (2, 1)]
    assert report.errors == []


@pytest.mark.parametrize("day_one, claimed", [("hold", []), ("claim", [(1, 1)])])
def test_automatic_runs_that_skip_day_one_look_at_the_panel(app, day_one, claimed):
    def setup(_game, _api):
        paths.CLAIM_STATE_PATH.write_text(
            '{"1": {"claimed_day": 13, "next_day": 14, "claimed_utc": "2026-12-23T00:31:00+00:00",'
            ' "pending_claim": {"day": 14, "started_utc": "2026-12-24T00:31:00+00:00"}}}'
        )

    game, _ = app({1: Slot(streak=14)}, setup, slot_count=1, scheduled_day1=day_one)

    assert game.claims == claimed


# The report tells what happened


@pytest.mark.parametrize("end", ["stop while paused", "stop after resume", "reset while paused"])
def test_a_claim_you_walked_off_from_is_not_called_not_attempted(play, end):
    def setup(game, runner):
        def walk_off():
            runner.pause_event.set()
            game.player_opens(OTHER_APP)
            if end == "stop while paused":
                game.after(60, runner.stop_event.set)
            if end == "stop after resume":
                game.after(60, runner.pause_event.clear)
                game.after(62, runner.stop_event.set)

        right_after_the_claim_click(game, walk_off)

    started = december(25, 23, 50) if end == "reset while paused" else december(25)
    game, report = play({1: Slot(streak=3), 2: Slot()}, setup, game=started)

    assert game.claims == [(1, 4)]
    assert outcomes(report) == {1: "failed", 2: "not_attempted"}
    assert "couldn't see whether it landed" in report.slots[0].detail


def test_a_menu_that_was_slow_once_is_no_error(play):
    game, report = play({1: Slot(streak=3), 2: Slot()},
                        lambda _game, runner: fails_once(runner, "return_to_main_menu", TimeoutError("menu")))

    assert game.claims == [(1, 4), (2, 1)] and report.errors == []


# Pausing while the run is getting back on its feet


@pytest.mark.parametrize("broken", ["open_private_slot", "return_to_main_menu"])
@pytest.mark.parametrize("seconds", [0.5, 1, 2, 3, 5, 8, 12, 20])
@pytest.mark.parametrize("slots", [1, 2])
def test_pause_and_leave_while_the_run_goes_back_to_the_menu(play, broken, seconds, slots):
    def setup(game, runner):
        fails_once(runner, broken, RuntimeError("menu went wrong"))
        again = runner.set_up_again

        def leave():
            game.after(seconds, runner.pause_event.set)
            game.after(seconds + 0.3, lambda: game.player_opens(OTHER_APP))
            game.after(seconds + 200, runner.pause_event.clear)
            runner.set_up_again = again
            again()

        runner.set_up_again = leave

    game, report = play(dict([(1, Slot(streak=3)), (2, Slot())][:slots]), setup)

    assert game.claims == [(1, 4), (2, 1)][:slots]
    assert report.errors == []


def test_leaving_without_pause_while_the_run_goes_back_to_the_menu_still_stops_it(play):
    def setup(game, runner):
        fails_once(runner, "open_private_slot", RuntimeError("menu went wrong"))
        again = runner.set_up_again

        def leave():
            game.after(12, lambda: game.player_opens(OTHER_APP))
            again()

        runner.set_up_again = leave

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup)

    assert game.claims == [] and "switched away" in report.errors[0]


# What a pause couldn't put back is put back at the end


def test_a_window_that_could_not_be_put_back_once_is_put_back_later(play):
    before = (100, 80, 1296, 759)

    def setup(game, runner):
        game.at(20, runner.pause_event.set)
        game.at(400, runner.pause_event.clear)
        fails_once(runner, "restore_window", RuntimeError("Windows said no"))

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup,
                        game=dict(running=True, screen="main_menu", window=before))

    assert game.windows[ROBLOX] == before
    assert report.errors == []


def test_the_priority_that_could_not_be_put_back_once_is_put_back_later(play):
    seen = {}

    def setup(game, runner):
        game.at(20, runner.pause_event.set)
        game.at(400, runner.pause_event.clear)
        restore = runner.restore_priority

        def remember():
            seen.setdefault("priorities", []).append(runner._original_priority)
            restore()

        runner.restore_priority = remember
        fails_once(runner, "restore_priority", RuntimeError("Windows said no"))
        lower = runner.apply_run_environment

        def lower_and_look():
            lower()
            seen.setdefault("kept", []).append(runner._original_priority)

        runner.apply_run_environment = lower_and_look

    play({1: Slot(streak=3), 2: Slot()}, setup, low_cpu_priority=True)

    assert len(set(seen["kept"])) == 1 and seen["priorities"][-1] == seen["kept"][0]


# Windows counts the Alt press that brings Roblox back as you using the keyboard


def test_a_roblox_that_never_comes_back_ends_the_run(play):
    def leave(game):
        game.focus_allowed = False
        game.player_opens(XYNCLAIM)

    game, report = play({1: Slot(streak=3), 2: Slot()}, lambda game, _runner: game.at(60, lambda: leave(game)))

    assert "didn't come back to the front" in report.errors[0]
    assert game.now - 1000 < 120


# The window while the report is on its way to Discord


def with_discord(send):
    def setup(_game, api):
        save_settings(api.settings_path, replace(default_settings(), sequence_modes={}, sequence_align_targets={},
                                                 webhook_enabled=True, webhook_blob="saved"))
        send(api)

    return setup


@pytest.fixture
def discord(monkeypatch):
    monkeypatch.setattr(bridge, "unprotect_secret", lambda _blob: "link")

    def sends(act):
        monkeypatch.setattr(bridge, "send_webhook", lambda _url, _payload: act())

    return sends


def test_stop_while_the_report_is_sent_changes_nothing(app, discord):
    seen = []

    def setup(api):
        discord(lambda: seen.append((api.pause_run(), api.stop_run()["stopping"], api.get_state()["status"])))

    _, api = app({1: Slot(refusals=99)}, with_discord(setup))

    assert seen[0][1:] == (False, "needs_attention")
    assert api.get_state()["status"] == "needs_attention"


def test_a_pause_that_ended_with_the_reset_does_not_look_paused(app, discord):
    seen = []

    def setup(api):
        discord(lambda: seen.append((api.get_state()["status"], api.get_state()["what_next"])))

    def begin(game, api):
        with_discord(setup)(game, api)
        game.at(60, lambda: api._pause_event.set())

    app({1: Slot(streak=3), 2: Slot()}, begin, game=december(25, 23, 50))

    assert seen == [("needs_attention", "")]


def test_a_rubbish_answer_from_discord_is_not_a_failed_run(app, monkeypatch):
    monkeypatch.setattr(bridge, "unprotect_secret", lambda _blob: "https://discord.com/api/webhooks/123/" + "a" * 60)
    opener = mock.Mock()
    opener.open.side_effect = http.client.BadStatusLine("<html>")
    monkeypatch.setattr(webhook.urllib.request, "build_opener", lambda *_handlers: opener)

    game, api = app({1: Slot(streak=3)}, with_discord(lambda _api: None))

    assert game.claims == [(1, 4)] and opener.open.called
    assert api.get_state()["status"] == "complete" and api.get_state()["error"] == ""


@pytest.mark.parametrize("slots", [1, 5, 12])
def test_the_longest_rewards_fit_in_a_discord_post(slots):
    results = [SlotResult(slot, "claimed_global_locked", 14, 60.0, server_route="public_fallback",
                          received_reward="10x Very Long Consumable Name; " * 9) for slot in range(1, slots + 1)]
    report = mock.Mock(slots=results, errors=[], total_seconds=700.0, access_mode="owner")

    lines = webhook.webhook_payload(report)["embeds"][0]["fields"][-1]["value"]

    assert len(lines) <= 1024 and len(lines.splitlines()) == slots
    assert all("PUBLIC FALLBACK" in line and "RECEIVED 10x" in line for line in lines.splitlines())


# The dashboard


def test_a_slot_claimed_after_the_reset_is_not_due(app):
    _, api = app({1: Slot(streak=3)}, lambda _game, api: save_settings(
        api.settings_path, replace(default_settings(), sequence_modes={}, sequence_align_targets={})
    ), game=december(25, 23, 59))

    slot = api.get_streak()["slots"][0]
    assert slot["claimed_today"] and slot["streak_day"] == 4


def test_longest_streak_and_run_time_go_by_real_runs_and_dbog_days():
    def run(started, seconds=600.0, status="claimed_verified"):
        return {"started_utc": started, "total_seconds": seconds,
                "slots": [{"slot": 1, "status": status, "day": 3, "seconds": seconds}]}

    records = [run("2026-12-20T23:30:00+00:00"), run("2026-12-21T00:10:00+00:00"), run("2026-12-22T23:50:00+00:00"),
               run("2026-12-23T12:00:00+00:00", 0.0, "not_attempted")]

    totals = stats.summarize(records, {}, 1)["totals"]

    assert totals["longest_streak_days"] == 3
    assert totals["avg_run_seconds"] == 600


# One claim is counted once, whatever couldn't be saved


@pytest.mark.parametrize("failing", ["the claimed day", "the reward", "the receipt", "nothing"])
def test_one_claim_is_counted_once_even_if_saving_it_failed(play, monkeypatch, failing):
    slots = {1: Slot(streak=3)}

    def break_it(game, runner):
        if failing == "nothing":
            return
        if failing == "the receipt":
            fails_once(runner, "save_receipt_region", OSError("disk"))
            return
        real, calls = claim_state.update_claim_state, []

        def update(*args, **options):
            calls.append(1)
            if len(calls) == {"the claimed day": 1, "the reward": 2}[failing]:
                raise OSError("disk")
            return real(*args, **options)

        monkeypatch.setattr(claim_state, "update_claim_state", update)

    first, _ = play(slots, break_it)
    again, report = play(slots, game=december(25, 1, 30))

    counted = stats.summarize(read_history(paths.HISTORY_PATH), claim_state.load_claim_state(), 12)
    assert first.claims + again.claims == [(1, 4)]
    assert outcomes(report) == {1: "no_daily"}
    assert counted["totals"]["claims"] == 1


@pytest.mark.parametrize("delay, claimed", [(18, True), (60, False)])
def test_a_panel_that_comes_late_after_a_click_that_did_nothing_is_not_counted(play, delay, claimed):
    note = {"day": 4, "started_utc": "2026-12-25T00:10:00+00:00"}
    game, report = play({1: Slot(streak=3, panel_delay=delay)},
                        saved={"1": {"claimed_day": 3, "next_day": 4, "claimed_utc": "2026-12-24T00:40:00+00:00", "pending_claim": note}})

    counted = stats.summarize(read_history(paths.HISTORY_PATH), {}, 12)
    assert game.claims == [(1, 4)] * claimed and counted["totals"]["claims"] == claimed
    assert outcomes(report) == {1: "claimed_verified" if claimed else "no_daily"}


@pytest.mark.parametrize("record", [
    '{"1": {"claimed_day": 14, "next_day": 1, "claimed_utc": "2026-12-20T00:31:00+00:00"}}',
    '{"1": {"claimed_day": 14, "next_day": 1, "claimed_utc": "2026-12-24T00:31:00+00:00"}}',
    '{"1": {"claimed_day": 14, "next_day": 1, "claimed_utc": "2026-12-20T00:31:00+00:00",'
    ' "pending_claim": {"day": 1, "started_utc": "2026-12-21T00:31:00+00:00"}}}',
])
@pytest.mark.parametrize("streak, claimed", [(1, [(1, 2)]), (0, [])])
def test_only_the_panel_decides_whether_an_automatic_run_skips_day_one(app, record, streak, claimed):
    def setup(_game, _api):
        paths.CLAIM_STATE_PATH.write_text(record)

    game, _ = app({1: Slot(streak=streak)}, setup, slot_count=1, scheduled_day1="hold")

    assert game.claims == claimed


# A shared code next to the reward


@pytest.fixture
def receipt(engine_files, monkeypatch):
    """The saved receipt picture, or None, for what the reader makes of the panel."""
    def save(reader, locked=False, code="Friend1"):
        runner = bare_runner(server_code=code, access_mode="shared" if code else "owner", clock=lambda: 1)
        runner.screenshot = lambda: np.full((1080, 1920, 4), 200, np.uint8)
        runner.detector.matches.return_value = (locked, 0.9)
        monkeypatch.setattr(ocr, "ocr_lines", reader)
        result = runner.claimed_result(Visit(1, 0), 4)
        runner.read_and_save_receipt(result, np.full((1080, 1920, 4), 200, np.uint8))
        pictures = list(paths.REPORT_DIR.glob("receipt_*.png"))
        assert [picture.name for picture in pictures] == ([result.receipt_image] if result.receipt_image else [])
        return result, cv2.imread(str(pictures[0])) if pictures else None
    return save


REWARD = ["Daily reward", "You received +1,250 Zeni."]


@pytest.mark.parametrize("locked", [True, False])
@pytest.mark.parametrize("lines", [REWARD + ["FRI END1"], REWARD, [], None, OSError])
def test_a_friends_server_never_gets_a_receipt_picture(receipt, lines, locked):
    reader = mock.Mock(side_effect=lines) if lines is OSError else mock.Mock(return_value=lines)

    result, picture = receipt(reader, locked)

    assert picture is None
    assert result.status == (
        "claimed_global_locked" if locked else "claimed_verified" if lines == REWARD else "claimed_unverified"
    )


@pytest.mark.parametrize("lines", [REWARD, None])
def test_other_receipts_are_kept_as_they_are(receipt, lines):
    _result, picture = receipt(mock.Mock(return_value=lines), code="")

    assert (picture == 200).all()


@pytest.mark.parametrize("shown", ["Friend1", "FRIEND1", "Fri end1"])
def test_a_code_next_to_the_reward_is_not_kept_anywhere(play, tmp_path, shown):
    def setup(game, _runner):
        real = game.labels
        game.labels = lambda: real() + ([(960, 148, shown)] if game.now < game.toast_until else [])

    game, report = play({1: Slot(streak=3), 2: Slot()}, setup, access_mode="shared", server_code="Friend1")

    assert game.claims == [(1, 4), (2, 1)] and report.errors == []
    assert outcomes(report) == {1: "claimed_unverified", 2: "claimed_unverified"}
    posted = str(webhook.webhook_payload(report))
    kept = [file.read_text(encoding="utf-8", errors="ignore") for file in tmp_path.rglob("*") if file.is_file()]
    for text in [*kept, *game.lines, str(report), posted]:
        assert shown not in text and "Friend1" not in text
