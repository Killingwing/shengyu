import ctypes as c
import unittest
from unittest.mock import Mock, patch

import wasapi as w


class FakeControl:
    def __init__(self, pid=None, pid_error=False, instance=None, instance_error=False):
        self.pid = pid
        self.pid_error = pid_error
        self.instance = instance
        self.instance_error = instance_error
        self.buf = c.create_unicode_buffer(instance) if instance is not None else None

    def call(self, index, *args):
        if index == 3:
            args[0]._obj.value = 1
            return 0
        if index == 14:
            if self.pid_error:
                raise RuntimeError("GetProcessId 被拒绝")
            args[0]._obj.value = self.pid or 0
            return 0
        if index == 13:
            if self.instance_error:
                raise RuntimeError("GetSessionInstanceIdentifier 被拒绝")
            if self.buf is not None:
                args[0]._obj.value = c.addressof(self.buf)
            return 0
        raise AssertionError("unexpected method %s" % index)

    def get(self, index, *args):
        if index == 0:
            return self
        raise AssertionError("unexpected get %s" % index)


class FakeEnum:
    def __init__(self, control):
        self.control = control

    def call(self, index, *args):
        if index == 3:
            args[0]._obj.value = 1
            return 0
        raise AssertionError("unexpected enum call %s" % index)

    def get(self, index, *args):
        if index == 4:
            return self.control
        raise AssertionError("unexpected enum get %s" % index)


def device(control):
    item = object.__new__(w.Device)
    item.flow = 0
    manager = Mock()
    manager.get.return_value = FakeEnum(control)
    item.activate = Mock(return_value=manager)
    return item


class SessionControlTests(unittest.TestCase):
    def test_get_process_id_success(self):
        control = FakeControl(pid=4321)
        self.assertEqual([(4321, control, True)], list(device(control).session_controls()))

    def test_denied_process_id_falls_back_to_instance_id(self):
        control = FakeControl(pid_error=True, instance=r"{0.0.0.00000000}.{abc}|1%b4321")
        with patch.object(w, "ole") as ole:
            self.assertEqual([(4321, control, True)], list(device(control).session_controls()))
        ole.CoTaskMemFree.assert_called_once()

    def test_denied_getters_skip_unknown_session_without_raising(self):
        control = FakeControl(pid_error=True, instance_error=True)
        with patch.object(w, "ole"):
            self.assertEqual([(0, control, False)], list(device(control).session_controls()))

    def test_instance_id_without_pid_is_ignored(self):
        control = FakeControl(pid=0, instance="no-process-id-here")
        with patch.object(w, "ole"):
            self.assertEqual([(0, control, False)], list(device(control).session_controls()))


if __name__ == "__main__":
    unittest.main()
