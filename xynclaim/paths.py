"""Where XynClaim keeps its files, and safe ways to write them."""
from __future__ import annotations

import msvcrt
import os
import shutil
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
REFERENCE_DIR = APP_DIR / "assets" / "reference"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", APP_DIR)) / "XynClaim"
REPORT_DIR = DATA_DIR / "reports"
LIVE_LOG_PATH = REPORT_DIR / "live_run.log"
HISTORY_PATH = REPORT_DIR / "history.jsonl"
CLAIM_STATE_PATH = DATA_DIR / "claim_state.json"
SETTINGS_PATH = DATA_DIR / "settings.json"
WINDOW_STATE_PATH = DATA_DIR / "window.json"
ROBLOX_SETTINGS_PATH = Path(os.environ.get("LOCALAPPDATA", APP_DIR)) / "Roblox" / "GlobalBasicSettings_13.xml"
GRAPHICS_RESTORE_PATH = DATA_DIR / "graphics_restore.json"
STATE_LOCK_PATH = DATA_DIR / ".claim_state.lock"
HISTORY_LOCK_PATH = REPORT_DIR / ".history.lock"
MIGRATION_LOCK_PATH = DATA_DIR / ".migration.lock"
LEGACY_REPORT_DIR = APP_DIR / "reports"
LEGACY_CLAIM_STATE_PATH = APP_DIR / "claim_state.json"


def migrate_legacy_data() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(MIGRATION_LOCK_PATH):
        if not CLAIM_STATE_PATH.exists() and LEGACY_CLAIM_STATE_PATH.exists():
            temporary = CLAIM_STATE_PATH.with_name(f".{CLAIM_STATE_PATH.name}.migration.tmp")
            shutil.copy2(LEGACY_CLAIM_STATE_PATH, temporary)
            os.replace(temporary, CLAIM_STATE_PATH)
        if not REPORT_DIR.exists() and LEGACY_REPORT_DIR.exists():
            shutil.copytree(LEGACY_REPORT_DIR, REPORT_DIR)
        REPORT_DIR.mkdir(parents=True, exist_ok=True)


def atomic_write_text(path: Path, content: str) -> None:
    """Replace a text file only after its complete contents reach disk."""
    temporary = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def exclusive_file_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock_file:
        lock_file.seek(0, os.SEEK_END)
        if lock_file.tell() == 0:
            lock_file.write(b"0")
            lock_file.flush()
        lock_file.seek(0)
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
