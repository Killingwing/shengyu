"""Keep native application focus separate from the WebView's input queue."""
from concurrent.futures import Future
import math
import threading
import time

import win32con as k
import win32gui as gui


class NativeWorkspace:
    def __init__(self, host):
        self.host = host
        self.rect = None
        self.shown = None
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
            while gui.IsWindow(self.host):
                if gui.PumpWaitingMessages():
                    break
                self._sync()
                time.sleep(.035)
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
        if placement != self.shown:
            gui.SetWindowPos(self.hwnd, k.HWND_TOP, *placement[:4], k.SWP_NOACTIVATE | k.SWP_SHOWWINDOW)
            self.shown = placement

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
