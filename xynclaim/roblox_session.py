"""Open Roblox and get it ready for a run, then close it or put it back."""
from __future__ import annotations

import ctypes
import os
import subprocess
import time
from ctypes import wintypes
from datetime import datetime, timezone
from typing import Callable

from xynclaim import APP_NAME, paths, pc_settings, roblox_window, vision, window_size
from xynclaim.daily_panel import DailyPanel
from xynclaim.errors import FocusLost, JoinCodeRejected, RobloxBox, RobloxClosed
from xynclaim.menus import MAIN_MENU_TIMEOUT
from xynclaim.pc_settings import GRAPHICS_BARS
from xynclaim.roblox_box import RECONNECT_BUTTON, roblox_box
from xynclaim.roblox_window import GAME_URI, SCREEN_HEIGHT, SCREEN_WIDTH, RobloxGeometry

LAUNCH_TIMEOUT = 180.0  # Roblox may have to update itself first


class RobloxSession(DailyPanel):
    """Everything around the claiming: starting, settings, closing."""

    # Before the first slot

    def open_game(self, only_this_roblox: bool = False) -> None:
        """Get Roblox open, sized, quiet and on DBOG's main menu.

        only_this_roblox: in the middle of a run, a Roblox that's gone was closed by you. It isn't
        opened again, and another one isn't used instead.
        """
        pc_settings.keep_display_awake()
        self._display_awake = True
        used_before = self.roblox_pid
        already_running = self.ensure_roblox_window(only_this_roblox)
        if self.roblox_pid != used_before:
            self.opened_roblox = not already_running
            self._original_priority = self._window_restore = None  # those were the other Roblox's
        self.size_window(only_this_roblox)
        # Only now is it certain which display Roblox is on.
        self.make_room(self.geometry.hwnd)
        self.capture = vision.ScreenCapture(self.geometry)
        self.quieten_roblox()
        # From here on the run waits for Roblox, or stops, instead of taking the focus back.
        self._focus_stop_armed = self.stop_on_focus_loss
        self.finish_launch(already_running)
        if self.low_graphics or pc_settings.load_graphics_note() is not None:
            # A leftover note means an earlier run died at bar 1: lower (a no-op)
            # so this run's cleanup raises it back to the player's level.
            self.lower_graphics_in_game()

    def size_window(self, only_this_roblox: bool = False) -> None:
        """Make the game area exactly 1920x1080. Every click and picture relies on that."""
        if self.geometry is None:
            raise RuntimeError("Roblox window geometry is unavailable")
        self.wait_until_window_settles(only_this_roblox)
        self.input.set_geometry(self.geometry)
        if not roblox_window.focus_roblox(self.geometry.hwnd):
            raise RuntimeError("Couldn't focus Roblox before window setup")
        self.geometry, before = window_size.prepare_roblox_window(
            self.geometry,
            self.input,
            self.normal_input_guard,
            self.run_display,
            rollback_guard=self.require_focus,
        )
        self._window_restore = self._window_restore or before  # still there if a pause couldn't put it back
        self.wait_until_window_settles(only_this_roblox=True)
        if (self.geometry.width, self.geometry.height) != (SCREEN_WIDTH, SCREEN_HEIGHT):
            raise RuntimeError(
                f"Roblox client must be {SCREEN_WIDTH}x{SCREEN_HEIGHT}, got "
                f"{self.geometry.width}x{self.geometry.height}"
            )
        if not roblox_window.focus_roblox(self.geometry.hwnd):
            raise RuntimeError("Couldn't restore Roblox focus after window setup")
        self.input.set_geometry(self.geometry)

    def wait_until_window_settles(self, only_this_roblox: bool = False) -> None:
        # The slots belong to this Roblox's account. Only one that a new run has just opened may still
        # start over as another process.
        only_this_roblox = only_this_roblox or bool(self.confirmed_roblox) or not self.opened_roblox

        def keep_waiting() -> None:
            self.check_stopped()
            # Not the window: Roblox may replace that while it starts.
            if only_this_roblox and self.roblox_handle and not self.process_running():
                raise RobloxClosed("Roblox closed during the run")

        self.geometry = roblox_window.wait_for_stable_geometry(
            self.geometry.hwnd, cancel_check=keep_waiting, process_id=self.roblox_pid if only_this_roblox else None
        )
        self.attach_roblox_process(self.geometry)

    def quieten_roblox(self) -> None:
        """Mute Roblox and lower its CPU priority, if the settings ask for it."""
        if self.mute_roblox:
            import comtypes

            comtypes.CoInitialize()
            self._audio_com = comtypes
        if self.mute_roblox or self.low_cpu_priority:
            self.apply_run_environment()

    # After the last slot, however the run ended

    def put_everything_back(self, close_roblox: bool) -> None:
        """Undo what open_game changed on the PC. Each step forgets what it undid, so open_game can
        run again after this. What couldn't be undone is kept for the next time."""
        # This needs Roblox in front to tidy up, so it takes focus back.
        self._focus_stop_armed = False
        self._tidying_up = True
        if self._original_priority is not None and self.roblox_handle:
            if self.clean_up(self.restore_priority, "CPU priority restore failed"):
                self._original_priority = None
        if self._shared_code_may_be_visible and self.process_running():
            self.clean_up(self.clear_visible_shared_code, "Shared-code field cleanup could not be confirmed")
        if self._graphics_restore_level and self.process_running():
            # Before any close: Roblox saves graphics at shutdown, so it keeps the restored level.
            self.clean_up(
                self.restore_graphics_in_game, "Graphics restore failed",
                advice="the next run puts it back, or press F10 in Roblox",
            )
        # Close before restoring audio when requested. Otherwise shutdown can
        # emit a brief unmuted burst between restoration and process exit.
        try:
            self.close_then_restore_audio(close_roblox)
        finally:
            if self._audio_com is not None:
                self.clean_up(self._audio_com.CoUninitialize, "Audio COM cleanup failed")
                self._audio_com = None
        if not close_roblox and self.process_running():
            # Default: the last slot ends on the main menu, ready to play.
            self.log("Leaving Roblox open")
        if self.capture is not None:
            self.clean_up(self.capture.close, "Capture cleanup failed")
            self.capture = None
        if self._window_restore is not None and not close_roblox and self.process_running():
            if self.clean_up(self.restore_window, "Window restore failed"):
                self._window_restore = None
        if self._display_awake:
            self.clean_up(pc_settings.release_display_awake, "Power cleanup failed")
            self._display_awake = False
        self._tidying_up = False

    def let_go_of_roblox(self) -> None:
        if self.roblox_handle:
            ctypes.windll.kernel32.CloseHandle(self.roblox_handle)
            self.roblox_handle = None

    def clean_up(self, step: Callable[[], None], problem: str, advice: str = "") -> bool:
        """Do one clean-up step. If it fails, write that down so the others still run."""
        try:
            step()
            return True
        except Exception as error:
            reason = f"{type(error).__name__}: {error}"
            detail = f"{problem} ({reason}); {advice}" if advice else f"{problem}: {reason}"
            self.errors.append(detail)
            self.log(detail)
            return False

    def restore_priority(self) -> None:
        if not ctypes.windll.kernel32.SetPriorityClass(self.roblox_handle, self._original_priority):
            raise RuntimeError("Windows refused the priority restore")
        self.log("Restored Roblox CPU priority")

    def restore_window(self) -> None:
        window_size.restore_roblox_window(self._window_restore, self.geometry, self.input, self.require_focus)
        self.log("Restored the original Roblox window")

    # The steps those two use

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

    def release_run_mutex(self) -> None:
        if self.run_mutex:
            ctypes.windll.kernel32.ReleaseMutex(self.run_mutex)
            ctypes.windll.kernel32.CloseHandle(self.run_mutex)
            self.run_mutex = None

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
        process_id = roblox_window.process_id(geometry.hwnd)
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
        if self.low_cpu_priority:
            priority = ctypes.windll.kernel32.GetPriorityClass(self.roblox_handle)
            if not priority:
                raise RuntimeError("Couldn't read Roblox process priority")
            if not ctypes.windll.kernel32.SetPriorityClass(self.roblox_handle, 0x00004000):
                raise RuntimeError("Couldn't lower Roblox process priority")
            if self._original_priority is None:
                self._original_priority = int(priority)
            self.log("Roblox CPU priority lowered for this run")
        if self.mute_roblox:
            self._audio_restore = pc_settings.mute_process_audio(self.roblox_pid)
            if self._audio_restore:
                self.log("Roblox audio muted for this run")
            else:
                self.log("Roblox had no active audio session to mute")

    def ensure_roblox_window(self, only_this_roblox: bool = False) -> bool:
        self.check_stopped()
        roblox_window.ensure_default_desktop()
        deadline = self.clock() + 15.0
        # After a pause there may be a second Roblox open. The run goes on in its own one.
        own = self.roblox_pid if only_this_roblox or self.process_running() else self.confirmed_roblox
        while self.clock() < deadline:
            self.check_stopped()
            geometry = roblox_window.find_roblox_window(own)
            if geometry is not None and self.opens_its_own:
                break
            if geometry is not None:
                self.log("Roblox is already running — attaching to it")
                self.attach_roblox_process(geometry)
                own, only_this_roblox = self.roblox_pid, True
                if roblox_window.focus_roblox(geometry.hwnd):
                    return True
            if only_this_roblox and not self.process_running():
                raise RobloxClosed("Roblox closed during the run")
            if self.confirmed_roblox and own == self.confirmed_roblox and geometry is None:
                break
            if not self.roblox_running():
                break
            time.sleep(0.5)

        self.check_stopped()
        if self.opens_its_own and roblox_window.find_roblox_window() is not None:
            raise RobloxClosed("Another Roblox was opened meanwhile")
        if roblox_window.find_roblox_window(own) is not None:
            raise FocusLost("A usable Roblox window could not be focused; leaving it open")
        if only_this_roblox or self.confirmed_roblox:
            raise RobloxClosed("Roblox's window is gone")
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

        deadline = self.clock() + LAUNCH_TIMEOUT
        while self.clock() < deadline:
            self.check_stopped()
            geometry = roblox_window.find_roblox_window(self.confirmed_roblox)
            if geometry is None and self.confirmed_roblox and not self.process_running():
                raise RobloxClosed("Roblox closed while it was opening")
            if geometry is not None:
                self.attach_roblox_process(geometry)
                if self.opens_its_own:
                    # From here on only this one, like after a yes.
                    self.confirmed_roblox, self.opens_its_own = self.roblox_pid, False
                if roblox_window.focus_roblox(geometry.hwnd):
                    return False
            time.sleep(0.25)
        raise RuntimeError(
            "Roblox didn't open a game window. If Roblox is asking you to sign in, "
            "sign in there and run again"
        )

    def finish_launch(self, already_running: bool) -> None:
        """Get to where a run can start: DBOG's main menu, or the slot list if it's already there."""
        if already_running:
            try:
                reconnected = self.leave_whatever_is_open()
                self.wait_for(("main_menu", "slot_select"), MAIN_MENU_TIMEOUT, self.title_presser())
            except TimeoutError as error:
                raise RuntimeError(
                    "Roblox is open, but DBOG's main menu didn't appear. "
                    "Go to the main menu in that window and run again"
                ) from error
            if reconnected:
                self.wait_for_services()
            # Roblox swallows the first synthetic click after it is focused by hand.
            on_a_menu = self.showing("main_menu", "slot_select")
            while not self.click(960, 300, on_a_menu) and on_a_menu(self.screenshot()):
                pass
            time.sleep(0.5)
        else:
            try:
                self.wait_for_main_menu(MAIN_MENU_TIMEOUT)
            except TimeoutError as error:
                raise RuntimeError(
                    "DBOG's main menu never appeared. If Roblox is asking you to sign in, "
                    "sign in there and run again"
                ) from error
            self.wait_for_services()
        self.log("Main menu detected")

    def wait_for_services(self) -> None:
        self.log("Main menu visible — waiting for DBOG services to become interactive")
        deadline = self.clock() + 25.0
        while self.clock() < deadline:
            self.check_stopped()
            time.sleep(0.25)

    def leave_whatever_is_open(self) -> bool:
        """Roblox was open already, so DBOG can be showing anything. Set off for the main menu.

        In a server that's always through M, the same as after a slot. Clicking through the title
        screen instead would fire abilities at the character. True means Roblox had to reconnect.
        """
        reconnected = self.reconnect_if_needed()
        screen = self.screenshot()
        if self.shows(screen, "main_menu", "slot_select"):
            return reconnected
        self.log("Roblox is already open but not on the main menu; going there through the DBOG menu before starting")
        for _ in range(3):
            if self.shows(screen, "server_menu", "private_panel"):
                # These two have no way back, so go in and leave from there. Nothing is claimed on the way.
                try:
                    self.join_private_server()
                except JoinCodeRejected:
                    if not self.may_use_public_server():
                        raise
                    self.open_public_fallback()
                self.find_daily_panel()
            try:
                self.leave_server()
                break
            except TimeoutError:
                # The title or a loading screen: DBOG's menu can't open yet.
                self.log("DBOG menu didn't open; waiting for the main menu instead")
            screen, _ = self.wait_for(
                ("main_menu", "slot_select", "server_menu", "private_panel", "world"),
                MAIN_MENU_TIMEOUT, self.title_presser(),
            )
            if self.shows(screen, "main_menu", "slot_select"):
                break
        return reconnected

    def reconnect_if_needed(self) -> bool:
        """Press Reconnect if Roblox gave up on the connection meanwhile. False: it didn't."""
        reconnected = False
        deadline = self.clock() + 30.0
        while True:
            try:
                self.screenshot()
                return reconnected
            except RobloxBox as box:
                if not box.can_reconnect or self.clock() >= deadline:
                    raise
                self.log(f"{box}. Pressing Reconnect")
            reconnected = self.click(
                *RECONNECT_BUTTON, lambda screen: roblox_box(screen).can_reconnect, on_roblox_box=True
            ) or reconnected
            time.sleep(5.0)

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
        self._graphics_at_lowest = False
        self.press_graphics_down()
        self.log(f"Roblox graphics lowered to 1 for this run (was {level})")

    def press_graphics_down(self) -> None:
        # Extra presses are harmless: Roblox stops at bar 1.
        for _ in range(GRAPHICS_BARS - 1):
            self.tap("f10", modifier="shift", any_screen=True)
            time.sleep(0.1)
        self._graphics_at_lowest = True

    def restore_graphics_in_game(self) -> None:
        if not self._graphics_at_lowest:
            # Stopped on the way down, so count from the bottom again.
            self.press_graphics_down()
        level = self._graphics_restore_level
        for _ in range(level - 1):
            self.tap("f10", any_screen=True)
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
            deadline = self.clock() + 5.0  # Windows can take a moment to clear it away
            while self.clock() < deadline and self.process_running():
                time.sleep(0.2)
        if self.process_running():
            raise RuntimeError("Roblox is still running after the close request")
        self.log("Roblox force-closed" if forced else "Roblox closed")

    def close_then_restore_audio(self, close_roblox: bool) -> None:
        """Keep Roblox muted through shutdown, while still restoring every session."""
        if close_roblox:
            try:
                self.close_roblox()
            except (Exception, KeyboardInterrupt) as error:
                detail = f"Cleanup failed: {type(error).__name__}: {error}"
                self.errors.append(detail)
                self.log(detail)
        if self._audio_restore:
            self.clean_up(self.restore_audio, "Audio restore failed")
            self._audio_restore = []

    def restore_audio(self) -> None:
        pc_settings.restore_process_audio(self._audio_restore)
        self.log("Restored Roblox audio")
