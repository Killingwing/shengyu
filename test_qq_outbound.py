"""Offline safety tests for the small-QQ outbound call adapter.

No real QQ window is opened here.  Fake controls verify that the call is only
placed after the requested conversation is confirmed in the right-hand pane.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import qq_outbound as qo


class Pattern:
    def __init__(self, fn):
        self.fn = fn
        self.DefaultAction = ""

    def Invoke(self):
        self.fn()

    def Select(self):
        self.fn()

    def DoDefaultAction(self):
        self.fn()

    def SetValue(self, value):
        self.fn(value)


class Control:
    def __init__(self, state, kind, name, x=100, editable=False):
        self.state, self.ControlTypeName, self.Name = state, kind, name
        self.ClassName = "Fake"
        self.AutomationId = ""
        self.BoundingRectangle = SimpleNamespace(left=x, right=x + 80, top=0, bottom=40)
        self.editable = editable

    def GetChildren(self):
        return self.state.children() if self is self.state.root else []

    def GetValuePattern(self):
        if not self.editable:
            return None
        return Pattern(lambda value: setattr(self.state, "search", value))

    def GetInvokePattern(self):
        if self.ControlTypeName not in ("ButtonControl", "ListItemControl"):
            return None
        if self.Name == "语音通话":
            return Pattern(self.state.start_call)
        if self.Name == "挂断":
            return Pattern(self.state.hang_up)
        if self.ControlTypeName == "ListItemControl":
            return Pattern(lambda: self.state.open_chat(self.Name))
        return None

    def GetSelectionItemPattern(self):
        return None

    def GetLegacyIAccessiblePattern(self):
        return None

    def Click(self, **kwargs):
        raise AssertionError("fake controls must use accessibility Invoke")


class State:
    def __init__(self, header_name="大号"):
        self.search = ""
        self.opened = None
        self.header_name = header_name
        self.calling = False
        self.invoked = []
        self.root = Control(self, "WindowControl", "QQ", 0)
        self.root.BoundingRectangle = SimpleNamespace(left=0, right=1000, top=0, bottom=800)
        self.edit = Control(self, "EditControl", "搜索", 80, editable=True)

    def open_chat(self, name):
        self.invoked.append(("open", name))
        self.opened = name

    def start_call(self):
        self.invoked.append(("call", "语音通话"))
        self.calling = True

    def hang_up(self):
        self.invoked.append(("hangup", "挂断"))
        self.calling = False

    def children(self):
        out = [self.edit, Control(self, "TextControl", "QQ")]
        if self.search:
            for name in ("大号", "大号的朋友"):
                if self.search in name:
                    out.append(Control(self, "ListItemControl", name, 60))
        if self.opened:
            out.append(Control(self, "TextControl", self.header_name, 650))
            out.append(Control(self, "ButtonControl", "语音通话", 760))
        if self.calling:
            out.append(Control(self, "ButtonControl", "挂断", 700))
            out.append(Control(self, "TextControl", "等待对方接听...", 700))
        return out


class OutboundSafety(unittest.TestCase):
    def setUp(self):
        self.state = State()
        self.auto = SimpleNamespace(ControlFromHandle=lambda hwnd: self.state.root)
        self.patches = [
            patch.object(qo, "_driver", return_value=self.auto),
            patch.object(qo, "_com_ready"),
            patch.object(qo, "sandbox_main_hwnd", return_value=(123, True)),
            patch.object(qo, "_call_windows", return_value=[]),
            patch.object(qo.time, "sleep", return_value=None),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])

    def test_search_refuses_typing_when_value_pattern_missing(self):
        with self.assertRaises(qo.OutboundError):
            qo._safe_set_search(Control(self.state, "EditControl", "搜索"), "大号")
        self.assertEqual(self.state.search, "")

    def test_left_pane_call_button_is_not_a_launcher(self):
        root = self.state.root
        left = SimpleNamespace(BoundingRectangle=SimpleNamespace(left=100, right=180))
        right = SimpleNamespace(BoundingRectangle=SimpleNamespace(left=700, right=780))
        nodes = [qo.Node(left, "ButtonControl", "语音通话", 3),
                 qo.Node(right, "ButtonControl", "语音通话", 4)]
        self.assertIs(qo._call_launcher(nodes, root).ctrl, right)
        self.assertEqual(qo._call_launcher(nodes[:1], root), None)

    def test_dry_run_locates_but_never_dials(self):
        result = qo.place_call("大号", timeout=0.2, dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertTrue(result["conversation"])
        self.assertEqual(result["call_button"], "语音通话")
        self.assertEqual(self.state.search, "大号")
        self.assertEqual(self.state.invoked, [("open", "大号")])
        self.assertFalse(self.state.calling)

    def test_call_only_after_exact_header_then_hang_up(self):
        result = qo.place_call("大号", timeout=0.2)
        self.assertTrue(result["ringing_or_active"])
        self.assertEqual(self.state.invoked, [("open", "大号"), ("call", "语音通话")])
        self.assertIn("挂断", result["call_controls"])
        ended = qo.hang_up(timeout=0.2)
        self.assertEqual(ended, {"hung_up": True, "button": "挂断", "invoke": "Invoke"})
        self.assertFalse(self.state.calling)

    def test_wrong_conversation_header_never_dials(self):
        self.state.header_name = "其他会话"
        with self.assertRaisesRegex(qo.OutboundError, "未能确认已打开"):
            qo.place_call("大号", timeout=0.003)
        self.assertEqual(self.state.invoked, [("open", "大号")])
        self.assertFalse(self.state.calling)

    def test_unknown_contact_never_dials(self):
        with self.assertRaisesRegex(qo.OutboundError, "没有在小号 QQ 搜索结果中找到"):
            qo.place_call("不存在的人", timeout=0.003)
        self.assertEqual(self.state.invoked, [])
        self.assertFalse(self.state.calling)

    def test_same_name_contacts_never_open_a_chat(self):
        with patch.object(self.state, "children", side_effect=[
            [self.state.edit, Control(self.state, "TextControl", "QQ")],
            [self.state.edit, Control(self.state, "ListItemControl", "大号"),
             Control(self.state, "ListItemControl", "大号")],
        ]):
            with self.assertRaisesRegex(qo.OutboundError, "多个同名联系人"):
                qo.place_call("大号", timeout=0.2)
        self.assertEqual(self.state.invoked, [])

    def test_existing_call_prevents_new_search(self):
        self.state.calling = True
        with self.assertRaisesRegex(qo.OutboundError, "已在通话界面"):
            qo.place_call("大号")
        self.assertEqual(self.state.search, "")
        self.assertEqual(self.state.invoked, [])

    def test_call_window_appearing_during_search_prevents_dial(self):
        with patch.object(qo, "_call_windows", side_effect=[[], [456]]):
            with self.assertRaisesRegex(qo.OutboundError, "已在通话界面"):
                qo.place_call("大号")
        self.assertEqual(self.state.invoked, [("open", "大号")])

    def test_bad_contact_input_rejected(self):
        for contact in ("", "a\nb", "x" * 41):
            with self.assertRaises(qo.OutboundError):
                qo.place_call(contact)
        self.assertEqual(self.state.search, "")


def _line(text, cx, cy):
    return {"text": text, "norm": qo._norm(text), "score": 0.99,
            "box": (cx - 20, cy - 8, cx + 20, cy + 8), "cx": cx, "cy": cy}


class VisualOutboundSafety(unittest.TestCase):
    """OCR geometry rules for the real sandboxed QQ, which exposes no UIA controls."""

    W, H = 1467, 870

    def test_search_ignores_recent_search_heading(self):
        lines = [_line("最近搜索", 160, 160), _line("Q 搜索", 150, 100)]
        self.assertEqual(qo._find_search_line(lines, self.W, self.H)["cy"], 100)
        self.assertIsNone(qo._find_search_line([_line("最近搜索", 160, 160)], self.W, self.H))

    def test_frequent_contact_card_requires_contact_subtitle(self):
        rows = [_line("最常使用", 160, 160), _line("大号", 213, 222),
                _line("联系人", 220, 252), _line("群聊", 142, 310)]
        self.assertEqual(qo._pick_contact_line(rows, "大号", self.W, self.H)["cy"], 222)
        self.assertIsNone(qo._pick_contact_line(rows[:2] + rows[3:], "大号", self.W, self.H))

    def test_group_results_never_count_as_a_contact(self):
        rows = [_line("联系人", 220, 150), _line("群聊", 142, 200),
                _line("大号", 200, 250), _line("包含：大号", 240, 270)]
        self.assertIsNone(qo._pick_contact_line(rows, "大号", self.W, self.H))

    def test_same_name_contact_results_are_ambiguous(self):
        rows = [_line("联系人", 220, 150), _line("大号", 200, 200), _line("大号", 200, 250)]
        with self.assertRaisesRegex(qo.OutboundError, "多个同名联系人"):
            qo._pick_contact_line(rows, "大号", self.W, self.H)

    def test_group_under_frequent_heading_is_not_a_contact(self):
        rows = [_line("最常使用", 160, 160), _line("群聊", 142, 190),
                _line("大号", 200, 222), _line("包含：大号", 240, 244)]
        self.assertIsNone(qo._pick_contact_line(rows, "大号", self.W, self.H))

    def test_contact_header_must_be_exact_and_right_of_sidebar(self):
        self.assertIsNotNone(qo._header_line([_line("大号", 406, 102)], "大号", self.W, self.H))
        self.assertIsNone(qo._header_line([_line("大号", 200, 268)], "大号", self.W, self.H))
        self.assertIsNone(qo._header_line([_line("大号的朋友", 406, 102)], "大号", self.W, self.H))

    def test_regular_contacts_section(self):
        rows = [_line("联系人", 200, 150), _line("大号", 210, 230), _line("群聊", 142, 310)]
        self.assertEqual(qo._pick_contact_line(rows, "大号", self.W, self.H)["cy"], 230)

    def test_rejected_chat_history_is_not_an_active_call(self):
        rows = [_line("通话时长 00:17", 1284, 502), _line("对方已拒绝", 1304, 502),
                _line("等待对方接听...", 700, 30), _line("退出通话", 900, 700)]
        self.assertEqual(qo._visual_call_words(rows), ["等待对方接听", "退出通话"])
        self.assertEqual(qo._visual_call_words(rows[:2]), [])

    def test_docked_hangup_dismisses_warning_before_pressing_red_button(self):
        warning = [_line("等待对方接听...", 700, 30), _line("我知道了", 900, 516)]
        ringing = [_line("等待对方接听...", 700, 30), _line("退出通话", 900, 700)]
        frames = iter([warning, ringing, []])
        clicks = []
        fake_auto = SimpleNamespace(Click=lambda x, y, waitTime=0: clicks.append((x, y)))
        with patch.object(qo, "_driver", return_value=fake_auto), \
                patch.object(qo, "_bring_to_front", return_value=123), \
                patch.object(qo, "_capture", return_value=(object(), (0, 0, self.W, self.H))), \
                patch.object(qo, "_ocr_lines", side_effect=lambda image: next(frames)), \
                patch.object(qo.time, "sleep", return_value=None):
            result = qo._hang_up_docked(123, timeout=0.5)
        self.assertTrue(result["hung_up"])
        self.assertTrue(result["dismissed_warning"])
        self.assertEqual(clicks[0], (900, 516))
        # Second click lands on the red button just above its "退出通话" label.
        self.assertEqual(clicks[1][0], 900)
        self.assertLess(clicks[1][1], 700)
        self.assertGreater(clicks[1][1], 670)


if __name__ == "__main__":
    unittest.main()
