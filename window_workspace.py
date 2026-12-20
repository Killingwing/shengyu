"""A clipped Win32 work area that hosts native windows under a WebView toolbar."""
import math

import win32con as k
import win32gui as gui


class NativeWorkspace:
    def __init__(self, host):
        # Create on the host's UI thread, which owns the Windows message pump.
        self.host = host
        self.hwnd = gui.CreateWindowEx(
            0, "Static", "", k.WS_CHILD | k.WS_CLIPCHILDREN | k.WS_CLIPSIBLINGS,
            0, 0, 1, 1, host, 0, 0, None,
        )
        self.rect = None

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

        rect = left, top, right - left, bottom - top
        if rect != self.rect:
            gui.SetWindowPos(self.hwnd, k.HWND_TOP, *rect, k.SWP_NOACTIVATE | k.SWP_SHOWWINDOW)
            self.rect = rect
        return [0, 0, rect[2], rect[3], rect[2]]

    def hide(self):
        if self.rect is not None:
            gui.ShowWindow(self.hwnd, k.SW_HIDE)
            self.rect = None
