"""Take pictures of the game and recognise which screen it's on."""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import mss
import numpy as np

from xynclaim import paths
from xynclaim.roblox_window import SCREEN_HEIGHT, SCREEN_WIDTH, RobloxGeometry


@dataclass(frozen=True)
class AnchorSpec:
    reference: str
    template_rect: tuple[int, int, int, int]
    search_rect: tuple[int, int, int, int]
    threshold: float


ANCHORS = {
    # References were re-captured after DBOG's October 2026 UI overhaul. Each
    # template is a static header/label, never a hover-highlighted button (except try_again).
    "main_menu": AnchorSpec(
        # Training Mode + Options rows; Play turns green under the cursor.
        "main_menu.png", (700, 925, 1220, 1032), (650, 890, 1270, 1065), 0.60
    ),
    "slot_select": AnchorSpec(
        "slot_select.png", (790, 180, 1160, 230), (740, 150, 1210, 260), 0.60
    ),
    # "Choose Your Destination..." list shown after a slot is picked.
    "server_menu": AnchorSpec(
        "server_menu.png", (595, 80, 1330, 160), (560, 50, 1360, 190), 0.60
    ),
    "private_panel": AnchorSpec(
        # "Join a friend." header: the private-server card grows on hover, this one doesn't.
        "private_panel.png", (1088, 335, 1488, 400), (1050, 300, 1530, 430), 0.60
    ),
    "daily_rewards": AnchorSpec(
        "daily_rewards.png", (700, 245, 1220, 295), (650, 215, 1270, 330), 0.60
    ),
    "restore_streak": AnchorSpec(
        "restore_streak.png", (1297, 247, 1494, 292), (1270, 225, 1520, 315), 0.80
    ),
    # What the Claim button says after DBOG refused the claim, with the cursor on it. OCR can't read that.
    # The template stops where the cursor begins.
    "try_again": AnchorSpec(
        "try_again.png", (888, 722, 958, 760), (870, 705, 980, 772), 0.85
    ),
    "global_reward_locked": AnchorSpec(
        "global_reward_locked.png", (790, 120, 1200, 178), (700, 90, 1280, 215), 0.70
    ),
    # Lower icons of the left tab bar shown while the menu is open (Paths 2 UI).
    "game_menu": AnchorSpec(
        "game_menu.png", (12, 620, 58, 800), (0, 590, 90, 830), 0.60
    ),
    "travel_menu": AnchorSpec(
        "travel_menu.png", (70, 395, 300, 430), (50, 380, 330, 445), 0.70
    ),
    # HP/KI/FR labels and the left ends of the bars; the username row is excluded.
    "world": AnchorSpec(
        "world.png", (158, 125, 330, 205), (130, 95, 360, 235), 0.55
    ),
}


CODE_FIELD_AREA = (512, 568, 440, 830)  # top, bottom, left, right


def letters_in_code_field(screen: np.ndarray) -> list[tuple[int, int]]:
    """Where each letter in the join panel's code field starts and ends, in pixels from its left edge.
    Letters that touch are one. DBOG's own words there ("Invalid Code.") are darker and don't count.
    The game's cursor does, so point it somewhere else first."""
    top, bottom, left, right = CODE_FIELD_AREA
    colours = cv2.cvtColor(np.ascontiguousarray(screen[top:bottom, left:right, :3]), cv2.COLOR_BGR2HSV)
    bright_yellow = cv2.inRange(colours, (15, 90, 190), (40, 255, 255))
    _, _, shapes, _ = cv2.connectedComponentsWithStats(bright_yellow, connectivity=8)
    letters: list[tuple[int, int]] = []
    for x, _, width, _, area in sorted(shapes[1:].tolist()):
        if width <= 3 or area < 12:  # the text cursor, and specks
            continue
        if letters:
            start, end = letters[-1]
            dot_of_an_i = min(end, x + width) - x >= min(end - start, width) / 2
            if dot_of_an_i or x - end == 1:  # the two parts of a K; letters are further apart
                letters[-1] = (start, max(end, x + width))
                continue
        letters.append((x, x + width))
    return letters


class VisualDetector:
    def __init__(self) -> None:
        missing = [spec.reference for spec in ANCHORS.values() if not (paths.REFERENCE_DIR / spec.reference).exists()]
        if missing:
            raise FileNotFoundError(f"Missing screen references: {', '.join(sorted(set(missing)))}")

        self.templates: dict[str, np.ndarray] = {}
        for name, spec in ANCHORS.items():
            reference = cv2.imread(str(paths.REFERENCE_DIR / spec.reference), cv2.IMREAD_GRAYSCALE)
            if reference is None:
                raise RuntimeError(f"Couldn't read {spec.reference}")
            x1, y1, x2, y2 = spec.template_rect
            self.templates[name] = reference[y1:y2, x1:x2]

    def score(self, screen: np.ndarray, name: str) -> float:
        spec = ANCHORS[name]
        x1, y1, x2, y2 = spec.search_rect
        search = cv2.cvtColor(screen[y1:y2, x1:x2], cv2.COLOR_BGRA2GRAY)
        template = self.templates[name]
        if search.shape[0] < template.shape[0] or search.shape[1] < template.shape[1]:
            return 0.0
        result = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
        return float(cv2.minMaxLoc(result)[1])

    def matches(self, screen: np.ndarray, name: str) -> tuple[bool, float]:
        score = self.score(screen, name)
        return score >= ANCHORS[name].threshold, score


class ScreenCapture:
    def __init__(self, geometry: RobloxGeometry) -> None:
        # mss exposes the capture class as `MSS` in some releases and `mss`
        # in others (e.g. some Python 3.14 environments).
        capture_type = getattr(mss, "MSS", None) or getattr(mss, "mss", None)
        if capture_type is None:
            raise RuntimeError("Installed mss package has no supported capture class")
        self._capture = capture_type()
        if geometry.width < 640 or geometry.height < 480:
            raise RuntimeError(
                f"Roblox client area is too small: {geometry.width}x{geometry.height}"
            )
        self.monitor = {
            "left": geometry.left,
            "top": geometry.top,
            "width": geometry.width,
            "height": geometry.height,
        }

    def grab(self) -> np.ndarray:
        screen = np.asarray(self._capture.grab(self.monitor))
        if screen.shape[1] != SCREEN_WIDTH or screen.shape[0] != SCREEN_HEIGHT:
            raise RuntimeError(
                f"Roblox capture must remain {SCREEN_WIDTH}x{SCREEN_HEIGHT}; got "
                f"{screen.shape[1]}x{screen.shape[0]}"
            )
        return screen

    def close(self) -> None:
        self._capture.close()
