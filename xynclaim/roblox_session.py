"""Open Roblox and get it ready for a run, then close it or put it back."""
from __future__ import annotations

import ctypes
import os
import subprocess
import time
from ctypes import wintypes
from datetime import datetime, timezone

from xynclaim import APP_NAME, paths, pc_settings, roblox_window
from xynclaim.errors import FocusLost
from xynclaim.menus import MAIN_MENU_TIMEOUT, MENU_TRAVEL_TAB, TRAVEL_MAIN_MENU, Menus
from xynclaim.pc_settings import GRAPHICS_BARS
from xynclaim.roblox_window import GAME_URI, RobloxGeometry


class RobloxSession(Menus):
    """Everything around the claiming: starting, settings, closing."""

    def acquire_run_mutex(self) -> None:
        kernel32 = ctypes.windll.kernel32
        mutex = kernel32.CreateMutexW(None, True, "Local\\XynClaim.DBOGRunner")
        if not mutex:
            raise RuntimeError("Couldn't create the XynClaim run lock")
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(mutex)
            raise RuntimeError("Another XynClaim run is already controlling Roblox")
        self.run_mutex = mutex
        paths.REPORT_DIR.mkdir(parents=True, exist_ok=True)
        paths.LIVE_LOG_PATH.write_text(
            f"--- {APP_NAME} run {datetime.now(timezone.utc).isoformat()} ---\n",
            encoding="utf-8",
        )

    @staticmethod
    def roblox_running() -> bool:
        target_pid = os.environ.get("XYNCLAIM_ROBLOX_PID")
        if target_pid and target_pid.isdigit():
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {target_pid}", "/NH"],
                capture_output=True,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
            return "RobloxPlayerBeta.exe" in result.stdout
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq RobloxPlayerBeta.exe", "/NH"],
            capture_output=True,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )
        return "RobloxPlayerBeta.exe" in result.stdout

    def attach_roblox_process(self, geometry: RobloxGeometry) -> None:
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(geometry.hwnd, ctypes.byref(pid))
        process_id = int(pid.value)
        handle = ctypes.windll.kernel32.OpenProcess(
            0x00100000 | 0x1000 | 0x0200 | 0x0001, False, process_id
        )
        if not handle:
            raise RuntimeError("Couldn't hold a safe handle to the Roblox process")
        if self.roblox_handle:
            ctypes.windll.kernel32.CloseHandle(self.roblox_handle)
        self.geometry = geometry
        self.roblox_pid = process_id
        self.roblox_handle = handle

    def apply_run_environment(self) -> None:
        if self.roblox_pid is None or self.roblox_handle is None:
            raise RuntimeError("Roblox process is unavailable for run settings")
        if getattr(self, "low_cpu_priority", False):
            priority = ctypes.windll.kernel32.GetPriorityClass(self.roblox_handle)
            if not priority:
                raise RuntimeError("Couldn't read Roblox process priority")
            if not ctypes.windll.kernel32.SetPriorityClass(self.roblox_handle, 0x00004000):
                raise RuntimeError("Couldn't lower Roblox process priority")
            self._original_priority = int(priority)
            self.log("Roblox CPU priority lowered for this run")
        if getattr(self, "mute_roblox", False):
            self._audio_restore = pc_settings.mute_process_audio(self.roblox_pid)
            if self._audio_restore:
                self.log("Roblox audio muted for this run")
            else:
                self.log("Roblox had no active audio session to mute")

    def ensure_roblox_window(self) -> bool:
        self.check_stopped()
        roblox_window.ensure_default_desktop()
        deadline = self.clock() + 15.0
        while self.clock() < deadline:
            self.check_stopped()
            geometry = roblox_window.find_roblox_window()
            if geometry is not None:
                self.log("Roblox is already running — attaching to it")
                self.attach_roblox_process(geometry)
                if roblox_window.focus_roblox(geometry.hwnd):
                    return True
            if not self.roblox_running():
                break
            time.sleep(0.5)

        self.check_stopped()
        if roblox_window.find_roblox_window() is not None:
            raise FocusLost("A usable Roblox window could not be focused; leaving it open")
        target_pid = os.environ.get("XYNCLAIM_ROBLOX_PID")
        if self.roblox_running():
            self.check_stopped()
            if target_pid and target_pid.isdigit():
                self.log(f"Terminating target ghost Roblox process PID {target_pid} before launch")
                subprocess.run(
                    ["taskkill", "/F", "/PID", target_pid],
                    capture_output=True,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    check=False,
                )
            else:
                for stuck_pid in roblox_window.stuck_roblox_pids():
                    self.log(f"Closing stuck Roblox process PID {stuck_pid} (no window) before launch")
                    subprocess.run(
                        ["taskkill", "/F", "/PID", str(stuck_pid)],
                        capture_output=True,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        check=False,
                    )
            time.sleep(1.0)

        self.log("Launching Dragon Generations directly")
        self.check_stopped()
        roblox_window.launch_roblox_on_default_desktop(GAME_URI)
        self.check_stopped()
        roblox_window.launch_roblox_on_default_desktop(GAME_URI)

        deadline = self.clock() + 75.0
        while self.clock() < deadline:
            self.check_stopped()
            geometry = roblox_window.find_roblox_window()
            if geometry is not None:
                self.attach_roblox_process(geometry)
                if roblox_window.focus_roblox(geometry.hwnd):
                    return False
            time.sleep(0.25)
        raise RuntimeError(
            "Roblox didn't open a game window. If Roblox is asking you to sign in, "
            "sign in there and run again"
        )

    def finish_launch(self, already_running: bool) -> None:
        if already_running:
            # Anywhere but the main menu (in the world, on the daily panel, in a
            # menu) goes back through M > Travel > Main Menu, the same route a slot
            # takes when no daily panel shows. Clicking through the intro-skip
            # instead would fire abilities at the character in the world.
            on_main_menu, _ = self.detector.matches(self.screenshot(), "main_menu")
            if not on_main_menu:
                self.log(
                    "Roblox is already open but not on the main menu; going there "
                    "through the DBOG menu before starting"
                )
                try:
                    self.prepare_menu()
                except TimeoutError:
                    # Intro or loading screen: the game menu can't open yet, so
                    # fall through to the normal wait for the main menu.
                    self.log("DBOG menu didn't open; waiting for the main menu instead")
                else:
                    self.click_transition(*MENU_TRAVEL_TAB, "travel_menu", 5.0, "game_menu")
                    self.click_until_gone(*TRAVEL_MAIN_MENU, "travel_menu", 8.0)
        try:
            self.wait_for_main_menu(MAIN_MENU_TIMEOUT)
        except TimeoutError as error:
            if already_running:
                raise
            raise RuntimeError(
                "DBOG's main menu never appeared. If Roblox is asking you to sign in, "
                "sign in there and run again"
            ) from error
        if not already_running:
            self.log("Main menu visible — waiting for DBOG services to become interactive")
            deadline = self.clock() + 25.0
            while self.clock() < deadline:
                self.check_stopped()
                time.sleep(0.25)
        if already_running:
            # Roblox swallows the first synthetic click after it is focused by hand.
            self.click(960, 300)
            time.sleep(0.5)
        self.log("Main menu detected")

    def lower_graphics_in_game(self) -> None:
        """Drop to graphics bar 1 with Roblox's own Shift+F10, remembering where to go back to.

        The keys only work in Manual mode. The level comes from Roblox's settings file,
        or from a note left by a run that never got to raise it again.
        """
        level = pc_settings.load_graphics_note() or pc_settings.read_saved_quality_level()
        if level is None:
            self.log("Couldn't read the Roblox graphics level; leaving graphics alone")
            return
        if level == 0:
            self.log("Roblox graphics is on Automatic; set it to Manual for low graphics to work")
            return
        pc_settings.save_graphics_note(level)
        self._graphics_restore_level = level
        # Extra presses are harmless: Roblox stops at bar 1.
        for _ in range(GRAPHICS_BARS - 1):
            self.tap("f10", modifier="shift")
            time.sleep(0.1)
        self.log(f"Roblox graphics lowered to 1 for this run (was {level})")

    def restore_graphics_in_game(self) -> None:
        level = getattr(self, "_graphics_restore_level", None)
        if not level:
            return
        for _ in range(level - 1):
            self.tap("f10")
            time.sleep(0.1)
        self._graphics_restore_level = None
        pc_settings.clear_graphics_note()
        self.log(f"Roblox graphics back to {level}")

    def close_roblox(self) -> None:
        """Ask Roblox to close, then make sure it did. The earlier version clicked
        the game's own "are you sure" dialog; that reference screenshot is gone, so
        confirmation is left to the process check and the taskkill fallback."""
        if not self.process_running():
            return
        self.log("Closing Roblox")
        if self.geometry is not None:
            current_pid = wintypes.DWORD()
            ctypes.windll.user32.GetWindowThreadProcessId(
                self.geometry.hwnd, ctypes.byref(current_pid)
            )
            if int(current_pid.value) == self.roblox_pid:
                ctypes.windll.user32.PostMessageW(
                    self.geometry.hwnd, 0x0010, 0, 0
                )  # WM_CLOSE

        deadline = self.clock() + 5.0
        while self.clock() < deadline and self.process_running():
            time.sleep(0.2)
        forced = False
        if self.process_running():
            forced = True
            if not ctypes.windll.kernel32.TerminateProcess(self.roblox_handle, 1):
                raise RuntimeError("Windows couldn't force-close Roblox")
            time.sleep(0.3)
        if self.process_running():
            raise RuntimeError("Roblox is still running after the close request")
        self.log("Roblox force-closed" if forced else "Roblox closed")

    def close_then_restore_audio(self) -> None:
        """Keep Roblox muted through shutdown, while still restoring every session."""
        if self.close_when_done:
            try:
                self.close_roblox()
            except (Exception, KeyboardInterrupt) as error:
                detail = f"Cleanup failed: {type(error).__name__}: {error}"
                self.errors.append(detail)
                self.log(detail)
        if getattr(self, "_audio_restore", None):
            try:
                pc_settings.restore_process_audio(self._audio_restore)
                self.log("Restored Roblox audio")
            except Exception as error:
                detail = f"Audio restore failed: {type(error).__name__}: {error}"
                self.errors.append(detail)
                self.log(detail)
            self._audio_restore = []
