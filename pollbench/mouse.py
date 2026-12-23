"""Mouse rate through Raw Input.

Windows keeps mice for itself, so they can't be read like a controller. Raw
Input is the official way to be told about every mouse report. The window that
receives them is invisible and only the time is kept, not the movement.
Mice only report while they move.
"""

from __future__ import annotations

import ctypes
import threading
import time
from collections import deque
from ctypes import wintypes

from .reader import SILENT_AFTER_NS, boost_priority

WM_INPUT = 0x00FF
WM_QUIT = 0x0012
RIDEV_INPUTSINK = 0x00000100
HWND_MESSAGE = -3

MOVE_HINT = "No reports. Mice only report while they move: keep it moving in circles."

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wintypes.USHORT),
        ("usUsage", wintypes.USHORT),
        ("dwFlags", wintypes.DWORD),
        ("hwndTarget", wintypes.HWND),
    ]


# Handles are 64 bits wide; without these types ctypes cuts them to 32.
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
user32.DefWindowProcW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.RegisterRawInputDevices.argtypes = [
    ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT


class MouseReader(threading.Thread):
    """Same interface as HidReader."""

    kind = "mouse"

    def __init__(self) -> None:
        super().__init__(daemon=True, name="pollbench-mouse")
        self.queue: deque[int | None] = deque()
        self.device_label = "Mouse"
        self._error = ""
        self._ready = False
        self._last_ns = time.perf_counter_ns()
        self._tid: int | None = None
        self._halt = threading.Event()

    @property
    def status(self) -> str:
        if self._error:
            return "error"
        if not self._ready:
            return "starting"
        quiet = time.perf_counter_ns() - self._last_ns > SILENT_AFTER_NS
        return "silent" if quiet else "running"

    @property
    def status_detail(self) -> str:
        return self._error or (MOVE_HINT if self.status == "silent" else "")

    def stop(self) -> None:
        self._halt.set()
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)

    def _fail(self, what: str) -> None:
        self._error = f"Windows did not allow listening to the mouse ({what})."

    def run(self) -> None:
        boost_priority()
        self._tid = kernel32.GetCurrentThreadId()
        pc = time.perf_counter_ns
        q = self.queue

        @WNDPROC
        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_INPUT:
                now = pc()
                q.append(now)
                self._last_ns = now
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wc = WNDCLASSW()
        wc.lpfnWndProc = wndproc
        wc.lpszClassName = "PollBenchRawInput"
        wc.hInstance = kernel32.GetModuleHandleW(None)
        if not user32.RegisterClassW(ctypes.byref(wc)):
            return self._fail("RegisterClass")
        hwnd = user32.CreateWindowExW(
            0, wc.lpszClassName, None, 0, 0, 0, 0, 0,
            wintypes.HWND(HWND_MESSAGE), None, wc.hInstance, None,
        )
        if not hwnd:
            return self._fail("CreateWindow")
        rid = RAWINPUTDEVICE(0x01, 0x02, RIDEV_INPUTSINK, hwnd)  # desktop / mouse
        if not user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(rid)):
            return self._fail("RegisterRawInputDevices")

        self._last_ns = pc()
        self._ready = True
        msg = wintypes.MSG()
        while not self._halt.is_set():
            if user32.GetMessageW(ctypes.byref(msg), None, 0, 0) <= 0:
                break
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.DestroyWindow(wintypes.HWND(hwnd))
        user32.UnregisterClassW(wintypes.LPCWSTR(wc.lpszClassName), wintypes.HINSTANCE(wc.hInstance))
