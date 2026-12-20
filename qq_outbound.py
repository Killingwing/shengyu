"""Controlled outbound voice calls through the Sandboxie small-QQ window.

The desktop (big) QQ is deliberately never enumerated or operated here.  The
only hwnd accepted is one returned by :mod:`sandbox_qq` for the dedicated box.
The UI automation is intentionally conservative: it searches for an exact
contact, opens that conversation, presses its voice-call button and waits for
call controls to appear.  It does not send text or inspect chat messages.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time
import unicodedata

CALL_BUTTONS = ("语音通话", "语音电话")
ACTIVE_WORDS = ("挂断", "结束通话", "退出通话", "等待对方接听", "正在呼叫", "正在通话")
_lock = threading.Lock()


class OutboundError(RuntimeError):
    pass


@dataclass
class Node:
    ctrl: object
    kind: str
    name: str
    depth: int
    cls: str = ""
    aid: str = ""


def _norm(text):
    return "".join(unicodedata.normalize("NFKC", str(text or "")).split()).casefold()


def _com_ready():
    try:
        import comtypes
        comtypes.CoInitialize()
    except Exception:
        pass


def _driver():
    try:
        import uiautomation as auto
    except Exception as exc:
        raise OutboundError("缺少 UI 自动化依赖 uiautomation") from exc
    auto.SetGlobalSearchTimeout(0.25)
    return auto


def sandbox_main_hwnd():
    """Return (hwnd, docked) for the dedicated small QQ, never desktop QQ."""
    import sandbox_qq as sq
    ids = sq.pids()
    if not ids:
        raise OutboundError("小号 QQ 不在运行，未打开桌面大号")
    target = "Sandbox:%s:Chrome_WidgetWin_1" % sq.BOX
    found = []
    try:
        import win32gui as gui
        import win32process

        def check(h, top_level=False):
            try:
                if win32process.GetWindowThreadProcessId(h)[1] not in ids:
                    return
                if gui.GetClassName(h) != target or gui.GetWindowText(h) != "QQ":
                    return
                if not gui.IsWindowVisible(h) or gui.IsIconic(h):
                    return
                parent = gui.GetParent(h)
                if top_level and parent:
                    return
                if not top_level and not parent:
                    return
                x, y, r, b = gui.GetWindowRect(h)
                if r - x >= 480 and b - y >= 320:
                    found.append((h, bool(parent)))
            except Exception:
                return

        def visit(h, _):
            try:
                if not gui.IsWindowVisible(h):
                    return True
                check(h, top_level=True)
                gui.EnumChildWindows(h, check, None)
            except Exception:
                pass
            return True

        gui.EnumWindows(visit, None)
    except Exception:
        found = []
    if found:
        return found[0]
    hwnd = sq.minimized(ids)
    if hwnd:
        return hwnd, False
    raise OutboundError("小号 QQ 没有可用主窗口，请先在小号面板恢复窗口")


def _node(ctrl, depth):
    try:
        return Node(ctrl, ctrl.ControlTypeName, str(ctrl.Name or ""), depth,
                    str(ctrl.ClassName or ""), str(ctrl.AutomationId or ""))
    except Exception:
        return Node(ctrl, "", "", depth)


def _children(node):
    try:
        return node.ctrl.GetChildren()
    except Exception:
        return []


def snapshot(root, max_depth=45, limit=5000):
    """Breadth-first typed snapshot without reading text contents of messages."""
    queue = [_node(root, 0)]
    out = []
    while queue and len(out) < limit:
        node = queue.pop(0)
        out.append(node)
        if node.depth >= max_depth:
            continue
        queue.extend(_node(child, node.depth + 1) for child in _children(node))
    return out


def _root(hwnd, auto):
    root = auto.ControlFromHandle(hwnd)
    if not root or not getattr(root, "Exists", lambda *_: True)(0, 0):
        raise OutboundError("小号 QQ 主窗口已失效，请恢复窗口后重试")
    return root


def _search_edit(nodes):
    edits = [n for n in nodes if n.kind == "EditControl" and ("搜索" in n.name or n.name == "")]
    ranked = sorted(edits, key=lambda n: (n.name != "搜索", n.depth))
    if not ranked:
        raise OutboundError("没有找到小号 QQ 的搜索框")
    return ranked[0].ctrl


def _safe_set_search(edit, text):
    """Set search without sending chat messages or pressing Enter in a chat."""
    try:
        vp = edit.GetValuePattern()
        if vp is not None:
            vp.SetValue(text)
            return "value"
    except Exception:
        pass
    raise OutboundError("小号 QQ 搜索框不接受程序设置，已停止，未发送任何内容")


def _invoke(ctrl):
    """Prefer accessibility Invoke over physical mouse input."""
    for method in ("Invoke", "Select", "DoDefaultAction"):
        try:
            if method == "Invoke":
                pat = ctrl.GetInvokePattern()
                if pat is not None:
                    pat.Invoke()
                    return method
            elif method == "Select":
                pat = ctrl.GetSelectionItemPattern()
                if pat is not None:
                    pat.Select()
                    return method
            else:
                pat = ctrl.GetLegacyIAccessiblePattern()
                if pat is not None and pat.DefaultAction:
                    pat.DoDefaultAction()
                    return method
        except Exception:
            continue
    try:
        ctrl.Click(simulateMove=False, waitTime=0.15)
        return "Click"
    except Exception as exc:
        raise OutboundError("无法操作 QQ 控件") from exc


def _find_contact(nodes, contact):
    want = _norm(contact)
    candidates = [n for n in nodes if want and _norm(n.name) == want
                  and n.kind in ("ListItemControl", "ButtonControl", "PaneControl", "TreeItemControl")
                  and not (n.kind == "ButtonControl" and "头像" in want)]
    if len(candidates) > 1:
        raise OutboundError("找到多个同名联系人，请使用唯一的好友备注，未拨号")
    return candidates[0] if candidates else None


def _button_by_names(nodes, names, min_depth=0):
    wanted = {_norm(x) for x in names}
    hits = [n for n in nodes if n.kind == "ButtonControl" and _norm(n.name) in wanted and n.depth >= min_depth]
    return sorted(hits, key=lambda n: n.depth)[0] if hits else None


def _center_x(ctrl):
    try:
        rect = ctrl.BoundingRectangle
        return (float(rect.left) + float(rect.right)) / 2.0
    except Exception:
        return None


def _right_pane(ctrl, root):
    """Whether a control sits in the conversation pane, not the search list."""
    try:
        rr = root.BoundingRectangle
        x = _center_x(ctrl)
        # The small-QQ conversation pane starts at about 24% of the window.
        return x is not None and x > float(rr.left) + float(rr.right - rr.left) * 0.22
    except Exception:
        return False


def _opened_contact(nodes, contact, root):
    want = _norm(contact)
    for n in nodes:
        if n.kind == "TextControl" and _norm(n.name) == want and _right_pane(n.ctrl, root):
            return n
    return None


def _call_launcher(nodes, root):
    names = {_norm(x) for x in CALL_BUTTONS}
    hits = [n for n in nodes if n.kind == "ButtonControl" and _norm(n.name) in names and _right_pane(n.ctrl, root)]
    return sorted(hits, key=lambda n: n.depth)[0] if hits else None


def _active_call(nodes):
    """Visible call-window controls, not the chat header's call launcher."""
    names = [_norm(n.name) for n in nodes if n.name and n.kind in ("ButtonControl", "TextControl")]
    hits = []
    for n in names:
        for word in ACTIVE_WORDS:
            w = _norm(word)
            if w in n and not (n == "语音通话" or n == "视频通话"):
                hits.append(word)
                break
    return sorted(set(hits))


def _wait_for(predicate, timeout, interval=0.25):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    return last


# ---------------------------------------------------------------------------
# Visual fallback for the real sandboxed QQ build
#
# Its embedded Chromium exposes only a window and a "Chrome Legacy Window"
# pane through UIA/MSAA, so there is no search Edit or InvokePattern to use.
# The helpers below only read pixels of the dedicated small-QQ window, paste a
# query into the search box (never into a chat composer), click an exact
# contact result, verify the conversation header, and operate call controls.
# ---------------------------------------------------------------------------

_OCR_ENGINE = None


def _norm_lines(ocr_result):
    """Turn RapidOCR output into coordinate-bearing plain records."""
    lines = []
    for item in ocr_result or []:
        try:
            box, text, score = item
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            raw = str(text or "")
            lines.append({
                "text": raw,
                "norm": _norm(raw),
                "score": float(score),
                "box": (min(xs), min(ys), max(xs), max(ys)),
                "cx": (min(xs) + max(xs)) / 2.0,
                "cy": (min(ys) + max(ys)) / 2.0,
            })
        except Exception:
            continue
    return lines


def _ocr_lines(image):
    global _OCR_ENGINE
    try:
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR
    except Exception as exc:
        raise OutboundError("小号 QQ 未开放无障碍控件，且本机缺少离线 OCR 依赖") from exc
    if _OCR_ENGINE is None:
        _OCR_ENGINE = RapidOCR()
    # PIL is RGB; OpenCV/RapidOCR's ndarray convention is BGR.
    try:
        result, _ = _OCR_ENGINE(np.array(image)[:, :, ::-1])
    except Exception as exc:
        raise OutboundError("小号界面文字识别失败") from exc
    return _norm_lines(result)


def _capture(hwnd):
    try:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
        import win32gui as gui
        from PIL import ImageGrab
        if not gui.IsWindow(hwnd) or not gui.IsWindowVisible(hwnd):
            raise OutboundError("小号 QQ 窗口不可见，请先恢复窗口")
        rect = gui.GetWindowRect(hwnd)
        if rect[2] - rect[0] < 100 or rect[3] - rect[1] < 100:
            raise OutboundError("小号 QQ 窗口尺寸异常，请先恢复窗口")
        return ImageGrab.grab(bbox=rect), rect
    except OutboundError:
        raise
    except Exception as exc:
        raise OutboundError("无法截取小号 QQ 窗口") from exc


def _bring_to_front(hwnd, auto=None):
    try:
        import win32gui as gui
        top = gui.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT: studio when docked
        if gui.IsIconic(top):
            gui.ShowWindow(top, 9)  # SW_RESTORE
        try:
            gui.SetForegroundWindow(top)
        except Exception:
            pass
        time.sleep(0.25)
        if gui.GetForegroundWindow() != top:
            raise OutboundError("无法把小号 QQ 窗口带到前台，未执行点击")
        return top
    except OutboundError:
        raise
    except Exception as exc:
        raise OutboundError("无法激活小号 QQ 窗口，未执行点击") from exc


def _visit_sandbox_windows(ids, callback):
    """Visit visible top-level and embedded Sandboxie small-QQ windows."""
    import win32gui as gui
    import win32process
    visited = set()

    def check(h, _=None):
        if h in visited:
            return
        try:
            if win32process.GetWindowThreadProcessId(h)[1] not in ids:
                return
            cls = gui.GetClassName(h)
            if not cls.startswith("Sandbox:") or ":Chrome_WidgetWin_" not in cls:
                return
            if not gui.IsWindowVisible(h):
                return
            visited.add(h)
            callback(h, gui.GetWindowText(h))
        except Exception:
            pass

    def top(h, _):
        try:
            if gui.IsWindowVisible(h):
                check(h)
                gui.EnumChildWindows(h, check, None)
        except Exception:
            pass
        return True

    gui.EnumWindows(top, None)


def _call_windows(ids=None):
    """Visible small-QQ voice/video call windows (docked or standalone)."""
    if ids is None:
        import sandbox_qq as sq
        ids = sq.pids()
    if not ids:
        return []
    found = []

    def remember(h, title):
        if _norm(title) in (_norm("语音通话"), _norm("视频通话")):
            found.append(h)

    _visit_sandbox_windows(ids, remember)
    return found


def _visual_call_words(lines):
    """Active-call labels rendered inside the docked small-QQ main window."""
    found = []
    for line in lines:
        text = line["norm"]
        for word in ACTIVE_WORDS:
            w = _norm(word)
            if w and w in text:
                found.append(word)
                break
    return sorted(set(found))


def _active_call_visual(hwnd):
    try:
        image, _ = _capture(hwnd)
        return _visual_call_words(_ocr_lines(image))
    except OutboundError:
        return []


def _find_search_line(lines, width, height):
    hits = [l for l in lines
            if "搜索" in l["norm"] and l["cx"] < width * 0.30 and l["cy"] < height * 0.14
            and not any(x in l["norm"] for x in ("最近", "综合", "进入", "更多"))]
    return min(hits, key=lambda l: l["cy"]) if hits else None


def _pick_contact_line(lines, contact, width, height):
    """Pick an exact *contact* result, never a group or a chat-history item."""
    want = _norm(contact)
    if not want:
        return None
    ordered = sorted(lines, key=lambda l: l["cy"])
    left = [l for l in ordered if l["cx"] < width * 0.45]
    group_heads = [l for l in left if l["norm"].startswith("群聊") or l["norm"] == "文件"]
    candidates = []
    for line in ordered:
        if line["norm"] != want or line["cx"] >= width * 0.45 or line["cy"] >= height * 0.70:
            continue
        if line["cy"] < height * 0.10:
            continue
        # Anything below the first group/file heading belongs to those sections.
        if any(g["cy"] > line["cy"] - height * 0.01 and g["cy"] < line["cy"] + height * 0.03 for g in group_heads):
            continue
        if any(g["cy"] > height * 0.17 and g["cy"] < line["cy"] for g in group_heads):
            continue
        above = [l for l in left if 4 < line["cy"] - l["cy"] < height * 0.30]
        # Regular contacts section: a "联系人" heading above the result, with
        # no group heading between them.
        direct = [l for l in above if l["norm"] == "联系人"
                  and not any(l["cy"] < g["cy"] < line["cy"] for g in group_heads)]
        # Real QQ 9.x may show a "最常使用" contact card instead. Its subtitle
        # literally reads "联系人", while group rows read "包含：xxx".
        frequent = [l for l in above if l["norm"] in ("最常使用", "最近使用")]
        subtitle = [l for l in left if l["norm"] == "联系人"
                    and line["cy"] < l["cy"] < line["cy"] + height * 0.09
                    and abs(l["cx"] - line["cx"]) < width * 0.16]
        if direct or (frequent and subtitle):
            candidates.append(line)
    if len(candidates) > 1:
        raise OutboundError("找到多个同名联系人，请使用唯一的好友备注，未拨号")
    return candidates[0] if candidates else None


def _header_line(lines, contact, width, height):
    want = _norm(contact)
    hits = [l for l in lines
            if l["norm"] == want and l["cx"] > width * 0.22 and l["cy"] < height * 0.23]
    return min(hits, key=lambda l: l["cy"]) if hits else None


def _click_line(auto, line, rect):
    auto.Click(int(round(rect[0] + line["cx"])), int(round(rect[1] + line["cy"])), waitTime=0.25)


def _place_call_visual(hwnd, contact, *, timeout, dry_run):
    import sandbox_qq as sq
    auto = _driver()
    ids = sq.pids()
    if _call_windows(ids) or _active_call_visual(hwnd):
        raise OutboundError("小号 QQ 已在通话界面，请先挂断再拨号")
    _bring_to_front(hwnd)
    image, rect = _capture(hwnd)
    width, height = rect[2] - rect[0], rect[3] - rect[1]
    lines = _ocr_lines(image)
    search_line = _find_search_line(lines, width, height)
    # The sandboxed Chromium ignores injected keyboard events.  Right-clicking
    # the search box and choosing its own "全部选择" / "粘贴" menu items uses
    # real mouse input only.  This is still the top-left search box, never the
    # chat composer.
    sx = rect[0] + int(round(search_line["cx"] if search_line else max(150, width * 0.105)))
    sy = rect[1] + int(round(search_line["cy"] if search_line else min(100, height * 0.115)))
    old_clipboard = None
    try:
        old_clipboard = auto.GetClipboardText()
    except Exception:
        old_clipboard = None
    try:
        if not auto.SetClipboardText(contact):
            raise OutboundError("无法准备搜索文字，未拨号")
        for menu_name in ("全部选择", "粘贴"):
            auto.RightClick(sx, sy, waitTime=0.3)
            picked = None
            menu_deadline = time.monotonic() + 3.5
            while time.monotonic() < menu_deadline:
                time.sleep(0.35)
                try:
                    menu_image, menu_rect = _capture(hwnd)
                except OutboundError:
                    continue
                menu_lines = _ocr_lines(menu_image)
                names = {_norm(menu_name)}
                if menu_name == "全部选择":
                    names.add(_norm("全选"))
                picked = next((l for l in menu_lines if l["norm"] in names and l["cx"] < width * 0.40), None)
                if picked:
                    _click_line(auto, picked, menu_rect)
                    break
            if not picked:
                raise OutboundError("没有找到小号 QQ 搜索框的“%s”菜单，未拨号" % menu_name)
            time.sleep(0.35)
    finally:
        if old_clipboard is not None:
            try:
                auto.SetClipboardText(old_clipboard)
            except Exception:
                pass

    deadline = time.monotonic() + min(timeout, 15.0)
    chosen = None
    pick_rect = rect
    while time.monotonic() < deadline:
        time.sleep(0.45)
        try:
            image, pick_rect = _capture(hwnd)
        except OutboundError:
            continue
        lines = _ocr_lines(image)
        chosen = _pick_contact_line(lines, contact, width, height)
        if chosen:
            break
    if not chosen:
        raise OutboundError("没有在小号 QQ 搜索结果中找到该联系人，未拨号")
    _click_line(auto, chosen, pick_rect)

    header = None
    header_rect = pick_rect
    header_deadline = time.monotonic() + min(timeout, 12.0)
    while time.monotonic() < header_deadline:
        time.sleep(0.45)
        try:
            image, header_rect = _capture(hwnd)
        except OutboundError:
            continue
        header = _header_line(_ocr_lines(image), contact, width, height)
        if header:
            break
    if not header:
        raise OutboundError("未能确认已打开该联系人的聊天窗口，未拨号")
    result = {
        "contact": contact,
        "searched_by": "context-menu-paste",
        "select": "physical-click",
        "conversation": _norm(header["text"]) == _norm(contact),
        "call_button": "语音通话",
        "dry_run": bool(dry_run),
        "mode": "visual-ocr",
    }
    if dry_run:
        return result
    if _call_windows(ids) or _active_call_visual(hwnd):
        raise OutboundError("小号 QQ 已在通话界面，请先挂断再拨号")
    _bring_to_front(hwnd)
    # Both standalone and docked layouts right-align the header call icon.
    call_x = int(header_rect[2] - 329)
    call_y = int(header_rect[1] + 97)
    auto.Click(call_x, call_y, waitTime=0.25)
    result["invoke"] = "physical-click"
    active = _wait_for(lambda: _call_windows(ids) or _active_call_visual(hwnd), min(timeout, 15.0), 0.5)
    result["ringing_or_active"] = bool(active)
    result["call_controls"] = (active if isinstance(active, list) and active and isinstance(active[0], str)
                               else (["语音通话界面"] if active else []))
    if not active:
        raise RuntimeError("已点击语音通话，但未检测到通话界面，请检查小号 QQ 状态")
    return result


def _hang_up_visual(hwnd, *, timeout):
    import win32gui as gui
    auto = _driver()
    deadline = time.monotonic() + max(1.0, timeout)
    dismissed = False
    clicked = 0
    last_click = 0.0
    while time.monotonic() < deadline:
        if not gui.IsWindow(hwnd) or not gui.IsWindowVisible(hwnd):
            return {"hung_up": True, "button": "退出通话", "invoke": "visual-click",
                    "dismissed_warning": dismissed}
        try:
            image, rect = _capture(hwnd)
            width, height = rect[2] - rect[0], rect[3] - rect[1]
            lines = _ocr_lines(image)
        except OutboundError:
            time.sleep(0.3)
            continue
        warnings = [l for l in lines
                    if any(w in l["norm"] for w in ("我知道了", "知道了", "关闭提示"))]
        if warnings:
            _bring_to_front(hwnd, auto)
            _click_line(auto, warnings[0], rect)
            dismissed = True
            time.sleep(0.4)
            continue
        now = time.monotonic()
        if now - last_click > 1.5:
            # The red end-call button is at roughly (80.6%, 80.6%) of the
            # small-QQ call window.  OCR locates its label when available.
            label = next((l for l in lines if any(w in l["norm"] for w in ("退出通话", "挂断", "结束通话"))), None)
            _bring_to_front(hwnd, auto)
            x = int(rect[0] + (label["cx"] if label else width * 0.806))
            y = int(rect[1] + height * 0.806)
            auto.Click(x, y, waitTime=0.2)
            clicked += 1
            last_click = now
        time.sleep(0.35)
    if not gui.IsWindow(hwnd) or not gui.IsWindowVisible(hwnd):
        return {"hung_up": True, "button": "退出通话", "invoke": "visual-click",
                "dismissed_warning": dismissed}
    return {"hung_up": False, "note": "已点击退出通话，但小号通话窗口仍在", "invoke": "visual-click"}


def _hang_up_docked(hwnd, *, timeout):
    """End a call drawn inside the docked main QQ window (no separate hwnd)."""
    auto = _driver()
    deadline = time.monotonic() + max(1.0, timeout)
    dismissed = False
    clicked = 0
    last_click = 0.0
    while time.monotonic() < deadline:
        try:
            image, rect = _capture(hwnd)
        except OutboundError:
            time.sleep(0.3)
            continue
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        lines = _ocr_lines(image)
        if not _visual_call_words(lines):
            return {"hung_up": True, "button": "退出通话", "invoke": "visual-click",
                    "dismissed_warning": dismissed, "mode": "visual-ocr"}
        warnings = [l for l in lines
                    if any(w in l["norm"] for w in ("我知道了", "知道了", "关闭提示"))]
        _bring_to_front(hwnd, auto)
        if warnings:
            _click_line(auto, warnings[0], rect)
            dismissed = True
            time.sleep(0.45)
            continue
        now = time.monotonic()
        if now - last_click > 1.6:
            labels = [l for l in lines
                      if any(w == l["norm"] or w in l["norm"] for w in ("退出通话", "挂断", "结束通话"))
                      and l["cx"] > width * 0.25 and l["cy"] > height * 0.40]
            if labels:
                label = max(labels, key=lambda l: l["cy"])
                x, y = rect[0] + int(round(label["cx"])), rect[1] + int(round(label["cy"]))
                # The visible label sits on the lower edge of the red button;
                # prefer the button body a few pixels above it.
                y -= max(8, int(round(height * 0.022)))
            else:
                x, y = rect[0] + int(round(width * 0.613)), rect[1] + int(round(height * 0.770))
            auto.Click(x, y, waitTime=0.2)
            clicked += 1
            last_click = now
        time.sleep(0.35)
    if not _active_call_visual(hwnd):
        return {"hung_up": True, "button": "退出通话", "invoke": "visual-click",
                "dismissed_warning": dismissed, "mode": "visual-ocr"}
    return {"hung_up": False, "note": "已点击退出通话，但小号通话界面仍在",
            "invoke": "visual-click", "clicks": clicked}


def status(wait=0.0):
    auto = _driver()
    hwnd, docked = sandbox_main_hwnd()
    root = _root(hwnd, auto)
    nodes = snapshot(root)
    if len(nodes) <= 2:
        active = _call_windows() or _active_call_visual(hwnd)
        return {
            "small_qq": "docked" if docked else "windowed",
            "call_controls": (active if isinstance(active, list) and active and isinstance(active[0], str)
                              else (["通话界面"] if active else [])),
            "has_search": False,
            "mode": "visual-ocr",
        }
    return {
        "small_qq": "docked" if docked else "windowed",
        "call_controls": _active_call(nodes),
        "has_search": bool([n for n in nodes if n.kind == "EditControl"]),
        "mode": "uia",
    }


def inspect_controls(include_text=False):
    """Diagnostic snapshot: only controls, never message text unless requested."""
    auto = _driver()
    hwnd, docked = sandbox_main_hwnd()
    nodes = snapshot(_root(hwnd, auto))
    if len(nodes) <= 2:
        return {
            "small_qq": "docked" if docked else "windowed",
            "controls": [(0, "WindowControl", "QQ（小号未暴露无障碍控件，将使用视觉回退）", "", "")],
            "mode": "visual-ocr",
        }
    kinds = {"ButtonControl", "EditControl", "ListItemControl", "TabItemControl", "TreeItemControl"} if not include_text else None
    return {
        "small_qq": "docked" if docked else "windowed",
        "controls": [(n.depth, n.kind, n.name[:120], n.cls, n.aid) for n in nodes if kinds is None or n.kind in kinds],
        "mode": "uia",
    }


def place_call(contact, *, timeout=18.0, dry_run=False):
    """Open an exact contact search result and press its voice-call button.

    Returns an audit dictionary.  ``dry_run`` only selects the conversation /
    locates the call button; it never presses the call button.
    """
    contact = str(contact or "").strip()
    if not contact or len(contact) > 40 or any(c in contact for c in "\r\n\t"):
        raise OutboundError("请给出要呼叫的好友昵称或备注（1–40 个字符）")
    with _lock:
        _com_ready()
        auto = _driver()
        hwnd, docked = sandbox_main_hwnd()
        root = _root(hwnd, auto)
        nodes = snapshot(root)
        if len(nodes) <= 2:
            result = _place_call_visual(hwnd, contact, timeout=timeout, dry_run=dry_run)
            result["small_qq"] = "docked" if docked else "windowed"
            return result
        if _active_call(nodes) or _call_windows():
            raise OutboundError("小号 QQ 已在通话界面，请先挂断再拨号")
        edit = _search_edit(nodes)
        method = _safe_set_search(edit, contact)
        time.sleep(0.35)
        deadline = time.monotonic() + min(timeout, 12.0)
        contact_node = None
        while time.monotonic() < deadline:
            nodes = snapshot(root)
            contact_node = contact_node or _find_contact(nodes, contact)
            if contact_node:
                break
            time.sleep(0.3)
        if not contact_node:
            raise OutboundError("没有在小号 QQ 搜索结果中找到该联系人，未拨号")
        select_method = _invoke(contact_node.ctrl)

        # Never trust a call button that was already showing in a previous
        # chat.  Require the requested contact's header in the right pane.
        def located():
            current = snapshot(root)
            if _active_call(current):
                raise OutboundError("小号 QQ 已在通话界面，请先挂断再拨号")
            header = _opened_contact(current, contact, root)
            launcher = _call_launcher(current, root)
            return (header, launcher) if header and launcher else None

        found = _wait_for(located, min(timeout, 12.0), 0.3)
        if not found:
            raise OutboundError("未能确认已打开该联系人的聊天窗口，未拨号")
        header, call_node = found
        if not call_node:
            raise OutboundError("已选择联系人，但没有找到语音通话按钮，未拨号")
        result = {
            "contact": contact,
            "searched_by": method,
            "select": select_method,
            "conversation": _norm(header.name) == _norm(contact),
            "call_button": call_node.name,
            "dry_run": bool(dry_run),
        }
        if dry_run:
            return result
        if _call_windows():
            raise OutboundError("小号 QQ 已在通话界面，请先挂断再拨号")
        result["invoke"] = _invoke(call_node.ctrl)
        # The call UI can take a few seconds to appear / ring.
        active = _wait_for(lambda: _active_call(snapshot(root)), min(timeout, 15.0), 0.35)
        result["ringing_or_active"] = bool(active)
        result["call_controls"] = active or []
        if not active:
            raise RuntimeError("已点击语音通话，但未检测到通话界面，请检查小号 QQ 状态")
        return result


def hang_up(*, timeout=12.0):
    """Press an end/hang-up control in the small QQ call UI."""
    with _lock:
        _com_ready()
        auto = _driver()
        hwnd, docked = sandbox_main_hwnd()
        root = _root(hwnd, auto)
        nodes = snapshot(root)
        if len(nodes) <= 2:
            calls = _call_windows()
            if calls:
                return _hang_up_visual(calls[0], timeout=timeout)
            if not _active_call_visual(hwnd):
                return {"hung_up": False, "note": "当前检测不到小号通话"}
            return _hang_up_docked(hwnd, timeout=timeout)
        active = _active_call(nodes)
        if not active:
            return {"hung_up": False, "note": "当前检测不到小号通话"}
        # Prefer the explicit end controls over the window-close chrome.
        candidates = [n for n in nodes if n.kind == "ButtonControl" and _norm(n.name) in {_norm(x) for x in ("挂断", "结束通话", "退出通话")}]
        if not candidates:
            raise OutboundError("检测到通话，但未找到挂断按钮")
        target = sorted(candidates, key=lambda n: (0 if "结束通话" in n.name or "挂断" in n.name else 1, -n.depth))[0]
        via = _invoke(target.ctrl)
        gone = _wait_for(lambda: not _active_call(snapshot(root)), timeout, 0.35)
        return {"hung_up": bool(gone), "button": target.name, "invoke": via}


def tool(args):
    """Entry used by AstrBot's qq_call tool; returns plain Chinese text."""
    action = str((args or {}).get("action") or "call").strip().lower()
    if action == "status":
        s = status()
        return "小号 QQ：%s；%s" % (("已嵌入声屿" if s["small_qq"] == "docked" else "独立窗口"),
                                 "检测到通话界面" if s["call_controls"] else "当前没有检测到通话")
    if action in ("hangup", "hang_up", "挂断"):
        r = hang_up()
        return "已挂断。" if r.get("hung_up") else r.get("note", "未挂断")
    if action not in ("call", "dial", "外呼", "拨打"):
        raise OutboundError("action 只能是 call、hangup 或 status")
    contact = str(args.get("contact") or args.get("name") or "").strip()
    result = place_call(contact, dry_run=bool(args.get("dry_run")))
    if result.get("dry_run"):
        return "预演成功：已找到联系人“%s”和“%s”按钮，未拨打。" % (contact, result["call_button"])
    return "已通过小号 QQ 向“%s”发起语音通话，检测到通话界面。" % contact
