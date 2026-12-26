"""Lend the Windows clipboard to one piece of text and put back what was there."""
from __future__ import annotations

import ctypes
import time
from contextlib import contextmanager
from ctypes import wintypes
from typing import Callable, Iterator

CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT, CF_LOCALE = 1, 7, 13, 16
GMEM_MOVEABLE = 0x0002
# Windows leaves text marked like this out of the clipboard history (Win+V) and other devices.
PRIVATE_MARKS = (
    "ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard",
)


class _Windows:
    """The clipboard calls, with the argument types 64-bit handles need."""

    def __init__(self) -> None:
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = wintypes.HANDLE
        for library, name, result, arguments in (
            (self.user32, "OpenClipboard", wintypes.BOOL, [wintypes.HWND]),
            (self.user32, "EnumClipboardFormats", wintypes.UINT, [wintypes.UINT]),
            (self.user32, "GetClipboardData", handle, [wintypes.UINT]),
            (self.user32, "SetClipboardData", handle, [wintypes.UINT, handle]),
            (self.user32, "GetClipboardSequenceNumber", wintypes.DWORD, []),
            (self.user32, "RegisterClipboardFormatW", wintypes.UINT, [wintypes.LPCWSTR]),
            (self.kernel32, "GlobalAlloc", handle, [wintypes.UINT, ctypes.c_size_t]),
            (self.kernel32, "GlobalLock", ctypes.c_void_p, [handle]),
            (self.kernel32, "GlobalUnlock", wintypes.BOOL, [handle]),
        ):
            function = getattr(library, name)
            function.restype, function.argtypes = result, arguments
        self.marks = [self.user32.RegisterClipboardFormatW(mark) for mark in PRIVATE_MARKS]

    @contextmanager
    def opened(self) -> Iterator[None]:
        for _ in range(10):  # another program may be using it for a moment
            if self.user32.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            raise OSError("The clipboard is in use")
        try:
            yield
        finally:
            self.user32.CloseClipboard()

    def formats(self) -> set[int]:
        found, last = set(), 0
        while last := self.user32.EnumClipboardFormats(last):
            found.add(last)
        return found

    def text(self) -> str:
        handle = self.user32.GetClipboardData(CF_UNICODETEXT)
        address = self.kernel32.GlobalLock(handle)
        if not address:
            raise OSError("The clipboard's text couldn't be read")
        try:
            return ctypes.wstring_at(address)
        finally:
            self.kernel32.GlobalUnlock(handle)

    def put(self, format_id: int, data: bytes) -> None:
        handle = self.kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        address = self.kernel32.GlobalLock(handle)
        if not address:
            raise OSError("No memory for the clipboard")
        ctypes.memmove(address, data, len(data))
        self.kernel32.GlobalUnlock(handle)
        if not self.user32.SetClipboardData(format_id, handle):
            raise OSError("The clipboard didn't take the text")

    def replace(self, text: str | None) -> None:
        self.user32.EmptyClipboard()
        if text is not None:
            for mark in self.marks:
                self.put(mark, bytes(4))
            self.put(CF_UNICODETEXT, text.encode("utf-16-le") + bytes(2))


@contextmanager
def lent_to(text: str) -> Iterator[Callable[[], bool]]:
    """Put text on the clipboard for the length of this block. What it gives says whether the text is
    still there. It never is when the clipboard holds something that couldn't be put back afterwards,
    such as a picture or files, or when another program has it."""
    windows = _Windows()
    try:
        with windows.opened():
            formats = windows.formats()
            if formats - {CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT, CF_LOCALE, *windows.marks}:
                before = lent = None
            else:
                before, lent = windows.text() if CF_UNICODETEXT in formats else None, True
                windows.replace(text)
    except OSError:
        lent = None
    if not lent:
        yield lambda: False
        return
    ours = windows.user32.GetClipboardSequenceNumber()

    def still_there() -> bool:
        return windows.user32.GetClipboardSequenceNumber() == ours

    try:
        yield still_there
    finally:
        # If the player copied something meanwhile, that's newer than what was there.
        if still_there():
            try:
                with windows.opened():
                    windows.replace(before)
            except OSError:
                pass  # another program keeps it open, and that's no reason to end a run
