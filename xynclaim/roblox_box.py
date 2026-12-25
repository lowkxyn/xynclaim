"""The grey box Roblox itself puts in the middle of the screen: Disconnected, Join Error."""
from __future__ import annotations

import re

import numpy as np

from xynclaim import ocr
from xynclaim.errors import RobloxBox

BOX = (415, 665, 760, 1160)  # top, bottom, left, right
BOX_COLOUR = (59, 59, 60)
BOX_CORNERS = [(425, 770), (425, 1150), (655, 770), (655, 1150)]
RECONNECT_BUTTON = (1053, 627)
RECONNECT_CORNERS = [(615, 975), (615, 1130), (638, 975), (638, 1130)]  # white around the word
# The connection was lost, or you were idle for 20 minutes. Never for "same account on another device"
# (264, 273): Reconnect would throw that other device out.
CODES_TO_RECONNECT = {277, 278}


def has_colour(screen: np.ndarray, points: list[tuple[int, int]], colour: tuple, tolerance: int) -> bool:
    return all(np.abs(screen[y, x, :3].astype(int) - colour).max() <= tolerance for y, x in points)


def roblox_box(screen: np.ndarray) -> RobloxBox | None:
    """The box in this picture, ready to raise."""
    if not has_colour(screen, BOX_CORNERS, BOX_COLOUR, 6):
        return None  # nearly always: reading text is slow, so only do it for something that looks like the box
    top, bottom, left, right = BOX
    text = " ".join(ocr.ocr_lines(screen[top:bottom, left:right, :3]) or [])
    found = re.search(r"code\D{0,3}(\d{3})", text, re.IGNORECASE)
    if not found and not re.search(r"disconnected|join error", text, re.IGNORECASE):
        return None
    code = int(found[1]) if found else None
    can_reconnect = code in CODES_TO_RECONNECT and has_colour(screen, RECONNECT_CORNERS, (255, 255, 255), 12)
    return RobloxBox(explain(code), code, can_reconnect)


def explain(code: int | None) -> str:
    if code == 524:
        return "Roblox won't let you into DBOG right now. It's probably closed for an update, so try again later (error 524)"
    if code in {264, 273}:
        return f"This Roblox account is playing somewhere else, so Roblox disconnected this one (error {code})"
    if code == 278:
        return "Roblox disconnected because nobody touched it for 20 minutes (error 278)"
    return "Roblox lost the connection to DBOG" + (f" (error {code})" if code else "")
