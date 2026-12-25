"""Roblox's own box over the game, read from a real picture of it."""
from pathlib import Path

import cv2
import numpy as np
import pytest

from xynclaim import ocr
from xynclaim.roblox_box import RECONNECT_BUTTON, roblox_box

BOX_PICTURE = Path(__file__).parent / "fixtures" / "roblox_disconnected.png"


def screen_with_the_box() -> np.ndarray:
    screen = np.full((1080, 1920, 4), 120, dtype=np.uint8)
    screen[405:675, 750:1170, :3] = cv2.imread(str(BOX_PICTURE))
    return screen


def test_the_real_idle_box_can_reconnect():
    if ocr.ocr_lines(np.zeros((40, 200, 3), dtype=np.uint8)) is None:
        pytest.skip("Windows OCR isn't available here")
    box = roblox_box(screen_with_the_box())
    assert (box.code, box.can_reconnect) == (278, True)
    assert "nobody touched it for 20 minutes" in str(box)


@pytest.mark.parametrize(("lines", "code", "can_reconnect"), [
    (["Disconnected", "Vou were disconnected", "code: 278;", "Reconnect"], 278, True),
    (["Disconnected", "Same account launched from different device", "(Error Code: 273)", "Reconnect"], 273, False),
    (["Join Error", "You do not have permission", "(Error Code: 524)", "Leave"], 524, False),
    (["Disconnected", "something unreadable"], None, False),
])
def test_what_the_box_says_decides(monkeypatch, lines, code, can_reconnect):
    monkeypatch.setattr(ocr, "ocr_lines", lambda image: lines)
    box = roblox_box(screen_with_the_box())
    assert (box.code, box.can_reconnect) == (code, can_reconnect)


def test_a_grey_panel_of_the_game_is_not_the_box(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_lines", lambda image: ["Inventory", "Zeni 1,250"])
    assert roblox_box(screen_with_the_box()) is None


def test_reconnect_is_not_pressed_where_there_is_no_button(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_lines", lambda image: ["Disconnected", "code: 277"])
    screen = screen_with_the_box()
    x, y = RECONNECT_BUTTON
    screen[y - 20:y + 20, x - 90:x + 90] = (59, 59, 60, 255)
    assert not roblox_box(screen).can_reconnect


def test_text_is_only_read_when_the_picture_looks_like_the_box(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_lines", lambda image: pytest.fail("reading text is slow"))
    assert roblox_box(np.full((1080, 1920, 4), 120, dtype=np.uint8)) is None
