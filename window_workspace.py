"""Keep native application focus separate from the WebView's input queue."""
from concurrent.futures import Future
import ctypes
from ctypes import wintypes
import math
import threading

import win32con as k
import win32gui as gui

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.SetParent.argtypes = (wintypes.HWND, wintypes.HWND)
user32.SetParent.restype = wintypes.HWND
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p)
user32.SetTimer.restype = ctypes.c_size_t
user32.SetWindowRgn.argtypes = (wintypes.HWND, wintypes.HANDLE, wintypes.BOOL)
gdi32 = ctypes.WinDLL("gdi32")
gdi32.CreateRectRgn.argtypes = (ctypes.c_int,) * 4
gdi32.CreateRectRgn.restype = wintypes.HANDLE


def set_parent(child, parent):
    ctypes.set_last_error(0)
    previous = user32.SetParent(child, parent)
    if not previous and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())


class NativeWorkspace:
    def __init__(self, host, client_only=False):
        self.host = host
        self.client_only = client_only
        self.rect = None
        self.shown = None
        self.shape = None
        ready = Future()
        threading.Thread(target=self._pump, args=(ready,), daemon=True).start()
        self.hwnd = ready.result(timeout=4)

    def _pump(self, ready):
        try:
            # An owner or parent would attach this input queue to the WebView host.
            self.hwnd = gui.CreateWindowEx(
                k.WS_EX_TOOLWINDOW, "Static", "", k.WS_POPUP | k.WS_CLIPCHILDREN,
                0, 0, 1, 1, 0, 0, 0, None,
            )
        except Exception as exc:
            ready.set_exception(exc)
            return
        ready.set_result(self.hwnd)
        try:
            if not gui.IsWindow(self.host):
                return
            if not user32.SetTimer(self.hwnd, 1, 35, None):
                raise ctypes.WinError(ctypes.get_last_error())
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == k.WM_TIMER and message.hWnd == self.hwnd:
                    if not gui.IsWindow(self.host):
                        break
                    try:
                        self._sync()
                    except gui.error as exc:
                        if exc.winerror != 1400:  # A child can close during region enumeration.
                            raise
                else:
                    user32.TranslateMessage(ctypes.byref(message))
                    user32.DispatchMessageW(ctypes.byref(message))
        finally:
            if gui.IsWindow(self.hwnd):
                gui.DestroyWindow(self.hwnd)

    def _sync(self):
        foreground = gui.GetForegroundWindow()
        rect = self.rect
        if (rect is None or foreground not in (self.host, self.hwnd)
                or not gui.IsWindowVisible(self.host) or gui.IsIconic(self.host)):
            if self.shown is not None:
                gui.ShowWindow(self.hwnd, k.SW_HIDE)
                self.shown = None
            return

        x, y, width, height = rect
        _, _, cw, ch = gui.GetClientRect(self.host)
        width, height = min(width, cw - x), min(height, ch - y)
        if width <= 0 or height <= 0:
            if self.shown is not None:
                gui.ShowWindow(self.hwnd, k.SW_HIDE)
                self.shown = None
            return
        origin = gui.ClientToScreen(self.host, (x, y))
        placement = (*origin, width, height, foreground)
        if not self._clip_to_children(width, height):
            if self.shown is not None:
                gui.ShowWindow(self.hwnd, k.SW_HIDE)
                self.shown = None
            return
        if placement != self.shown:
            gui.SetWindowPos(self.hwnd, k.HWND_TOP, *placement[:4], k.SWP_NOACTIVATE | k.SWP_SHOWWINDOW)
            self.shown = placement

    def _clip_to_children(self, width, height):
        # Make workspace margins transparent to mouse hit-testing.
        ox, oy = gui.ClientToScreen(self.hwnd, (0, 0))
        boxes = []
        child = gui.GetWindow(self.hwnd, k.GW_CHILD)
        while child:
            if gui.GetWindowLong(child, k.GWL_STYLE) & k.WS_VISIBLE:
                l, t, r, b = gui.GetWindowRect(child)
                if self.client_only:
                    cx, cy = gui.ClientToScreen(child, (0, 0))
                    _, _, w, h = gui.GetClientRect(child)
                    # Keep any native caption above the client while clipping the resize frame.
                    t = min(cy, t + max(cx-l, r-cx-w, b-cy-h, 0))
                    l, r, b = cx, cx+w, cy+h
                rect = (max(0, l-ox), max(0, t-oy), min(width, r-ox), min(height, b-oy))
                if rect[0] < rect[2] and rect[1] < rect[3]:
                    boxes.append(rect)
            child = gui.GetWindow(child, k.GW_HWNDNEXT)
        shape = tuple(sorted(boxes))
        if shape != self.shape:
            region = gdi32.CreateRectRgn(0, 0, 0, 0)
            if not region:
                return False
            try:
                for rect in shape:
                    part = gdi32.CreateRectRgn(*rect)
                    if not part:
                        return False
                    try:
                        if not gui.CombineRgn(region, region, part, k.RGN_OR):
                            return False
                    finally:
                        gui.DeleteObject(part)
                if not user32.SetWindowRgn(self.hwnd, region, True):
                    return False
                region = None  # Windows owns it after SetWindowRgn succeeds.
                self.shape = shape
            finally:
                if region:
                    gui.DeleteObject(region)
        return bool(shape)

    def show(self, bounds):
        x, y, width, height, view = map(float, bounds)
        if not all(map(math.isfinite, (x, y, width, height, view))) or min(width, height, view) <= 0:
            raise RuntimeError("窗口工作区尺寸无效")
        _, _, cw, ch = gui.GetClientRect(self.host)
        scale = cw / view
        left = max(0, min(cw, round(x * scale)))
        top = max(0, min(ch, round(y * scale)))
        right = min(cw, round((x + width) * scale))
        bottom = min(ch, round((y + height) * scale))
        if right <= left or bottom <= top:
            self.hide()
            return None
        self.rect = (left, top, right - left, bottom - top)
        return [0, 0, self.rect[2], self.rect[3], self.rect[2]]

    def hide(self):
        self.rect = None
