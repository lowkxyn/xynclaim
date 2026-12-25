"""The "Try Again" button on a real picture of it."""
from pathlib import Path

import cv2
import numpy as np
import pytest

from xynclaim import paths, vision
from xynclaim.daily_panel import CLAIM_BUTTON

FIXTURES = Path(__file__).parent / "fixtures"


def test_the_real_button_is_recognised():
    picture = cv2.imread(str(paths.REFERENCE_DIR / "try_again.png"))
    found, score = vision.VisualDetector().matches(cv2.cvtColor(picture, cv2.COLOR_BGR2BGRA), "try_again")
    assert found and score > 0.99


@pytest.mark.parametrize("name", ["daily_panel_2026_claim_day1.png", "daily_panel_2026_claimed.png"])
def test_claim_and_claimed_are_not_mistaken_for_it(name):
    screen = cv2.cvtColor(cv2.imread(str(FIXTURES / name)), cv2.COLOR_BGR2BGRA)
    found, score = vision.VisualDetector().matches(screen, "try_again")
    assert not found and score < 0.7


def test_the_press_is_nowhere_near_restore():
    left, top, right, bottom = vision.ANCHORS["restore_streak"].search_rect
    x, y = CLAIM_BUTTON
    assert not (left - 100 <= x <= right + 100 and top - 100 <= y <= bottom + 100)


def test_an_empty_button_is_not_mistaken_for_it():
    assert not vision.VisualDetector().matches(np.zeros((1080, 1920, 4), dtype=np.uint8), "try_again")[0]
