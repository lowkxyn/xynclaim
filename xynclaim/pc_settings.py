"""What a run changes on the PC and puts back: sleep, sound and Roblox's graphics level."""
from __future__ import annotations

import ctypes
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from xynclaim import paths

GRAPHICS_BARS = 10
# A run captures Roblox with BitBlt. If the display has gone to sleep on an
# unattended machine, capture fails. Keep the panel powered for the run; a 1px
# input nudge wakes it if it was already off.
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


def keep_display_awake() -> None:
    ctypes.windll.kernel32.SetThreadExecutionState(
        ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
    )
    ctypes.windll.user32.mouse_event(0x0001, 1, 0, 0, 0)
    ctypes.windll.user32.mouse_event(0x0001, -1, 0, 0, 0)


def release_display_awake() -> None:
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)


def read_saved_quality_level(path: Path | None = None) -> int | None:
    """Roblox's SavedQualityLevel: 0 is Automatic, 1-10 are the Manual graphics bars."""
    try:
        root = ET.parse(path or paths.ROBLOX_SETTINGS_PATH).getroot()
    except (OSError, ET.ParseError):
        return None
    for item in root.iter():
        if item.attrib.get("name") == "SavedQualityLevel":
            try:
                level = int(item.text or "")
            except ValueError:
                return None
            return level if 0 <= level <= GRAPHICS_BARS else None
    return None


def load_graphics_note(path: Path | None = None) -> int | None:
    try:
        level = json.loads((path or paths.GRAPHICS_RESTORE_PATH).read_text(encoding="utf-8"))["level"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return level if isinstance(level, int) and 1 <= level <= GRAPHICS_BARS else None


def save_graphics_note(level: int, path: Path | None = None) -> None:
    note = path or paths.GRAPHICS_RESTORE_PATH
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(json.dumps({"level": level}), encoding="utf-8")


def clear_graphics_note(path: Path | None = None) -> None:
    (path or paths.GRAPHICS_RESTORE_PATH).unlink(missing_ok=True)


def mute_process_audio(process_id: int) -> list[tuple[object, bool]]:
    """Mute only audio sessions owned by one process, returning restore state."""
    try:
        from pycaw.pycaw import AudioUtilities
    except ImportError as error:
        raise RuntimeError("Roblox mute support is not installed") from error
    restore_states: list[tuple[object, bool]] = []
    try:
        for session in AudioUtilities.GetAllSessions():
            if session.ProcessId != process_id:
                continue
            volume = session.SimpleAudioVolume
            was_muted = bool(volume.GetMute())
            # Record before muting. A COM call can apply the change and still fail,
            # so rollback must include the session whose call raised.
            restore_states.append((volume, was_muted))
            volume.SetMute(1, None)
    except (Exception, KeyboardInterrupt) as mute_error:
        try:
            restore_process_audio(restore_states)
        except Exception as rollback_error:
            raise RuntimeError(
                f"Roblox audio mute failed ({mute_error}); rollback also failed "
                f"({rollback_error})"
            ) from mute_error
        if isinstance(mute_error, KeyboardInterrupt):
            raise
        raise RuntimeError(f"Roblox audio mute failed: {mute_error}") from mute_error
    return restore_states


def restore_process_audio(states: list[tuple[object, bool]]) -> None:
    errors: list[str] = []
    for volume, was_muted in states:
        try:
            volume.SetMute(int(was_muted), None)
        except (Exception, KeyboardInterrupt) as error:
            errors.append(f"{type(error).__name__}: {error}")
    if errors:
        raise RuntimeError(
            f"Couldn't restore {len(errors)} audio session(s): {'; '.join(errors)}"
        )
