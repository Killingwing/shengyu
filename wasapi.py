"""Small x64 Core Audio adapter. All interfaces owned by one MTA thread."""
import ctypes as c
import os
import re
import sys
import threading
import uuid

P, U, H, B = c.c_void_p, c.c_uint32, c.c_int32, c.byref
ole = c.windll.ole32
kernel = c.windll.kernel32
if c.sizeof(P) != 8:
    raise RuntimeError("需要 64 位 Python")


def guid(value):
    return c.create_string_buffer(uuid.UUID(value).bytes_le, 16)


def check(hr):
    if hr < 0:
        raise RuntimeError("WASAPI HRESULT 0x%08X" % (hr & 0xffffffff))


check(ole.CoInitializeEx(None, 0))
CLIENT = guid("1cb9ad4c-dbfa-4c32-b178-c2f568a703b2")
CAPTURE = guid("c8adbd64-e71e-48a0-a4de-185c395cd317")
RENDER = guid("f294acfc-3146-4483-a7bf-addca7c260e2")
MANAGER = guid("77aa99a0-1bd6-484f-8bc7-2c654c9a9b6f")
CONTROL = guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d")


class Com(P):
    def call(self, index, *args):
        if not self.value:
            raise RuntimeError("空 COM 接口")
        addr = c.cast(self, c.POINTER(c.POINTER(P)))[0][index]
        types = [U if isinstance(x, int) else type(x) if isinstance(x, c._SimpleCData) else P for x in args]
        hr=c.WINFUNCTYPE(H, P, *types)(addr)(self, *args)
        check(hr)
        return hr

    def get(self, index, *args):
        result = Com()
        self.call(index, *args, B(result))
        return result

    def close(self):
        if self.value:
            self.call(2)
            self.value = None

    def __del__(self):
        self.close()


def process_path(pid):
    kernel.OpenProcess.restype = P
    handle = P(kernel.OpenProcess(0x1000, False, pid))
    if not handle:
        return "?"
    try:
        buf = c.create_unicode_buffer(32768)
        if kernel.QueryFullProcessImageNameW(handle, 0, buf, B(U(len(buf)))):
            return buf.value
        return "?"
    finally:
        kernel.CloseHandle(handle)


def session_id(pid):
    """Windows logon session for a process, if accessible."""
    value = U()
    if kernel.ProcessIdToSessionId(pid, B(value)):
        return value.value
    return None


def process_start(pid):
    """Creation time distinguishes a process from a later reuse of its PID."""
    kernel.OpenProcess.restype = P
    handle = P(kernel.OpenProcess(0x1000, False, pid))
    if not handle:
        return None
    try:
        times = [c.c_uint64() for _ in range(4)]
        if kernel.GetProcessTimes(handle, *(B(t) for t in times)):
            return times[0].value
    finally:
        kernel.CloseHandle(handle)


class Device:
    def __init__(self, obj, flow):
        self.obj, self.flow = obj, flow
        raw = P()
        obj.call(5, B(raw))
        try:
            self.id = c.wstring_at(raw)
        finally:
            ole.CoTaskMemFree(raw)
        store = obj.get(4, 0)
        key = c.create_string_buffer(guid("a45c254e-df1c-4efd-8020-67d146a850e0").raw + bytes(U(14)), 20)
        value = c.create_string_buffer(24)
        store.call(5, key, value)
        try:
            if value[0] != b"\x1f":
                raise RuntimeError("无法读取设备名称")
            self.name = c.wstring_at(P.from_buffer(value, 8))
        finally:
            ole.PropVariantClear(value)

    def activate(self, iid):
        return self.obj.get(3, iid, 23, None)

    def mix_rate(self):
        fmt = P()
        self.activate(CLIENT).call(8, B(fmt))
        try:
            return U.from_address(fmt.value + 4).value
        finally:
            ole.CoTaskMemFree(fmt)

    def session_controls(self):
        enum = self.activate(MANAGER).get(5)
        count = U()
        enum.call(3, B(count))
        for i in range(count.value):
            control = enum.get(4, i).get(0, CONTROL)
            state, pid = U(), U()
            control.call(3, B(state))
            if state.value != 1:
                continue
            try:
                single = control.call(14, B(pid)) == 0 and pid.value > 0
            except RuntimeError:
                # GetProcessId 可能因受保护/沙箱进程而返回失败，交给下面回退。
                single = False
            if not single:
                # Some protected/sandboxed audio services refuse GetProcessId.
                # The instance identifier still ends with the owning pid.
                raw = P()
                try:
                    try:
                        ok = control.call(13, B(raw)) == 0
                    except RuntimeError:
                        ok = False
                    if ok and raw.value:
                        found = re.search(r"%b(\d+)$", c.wstring_at(raw.value))
                        if found and int(found.group(1)) > 0:
                            pid.value = int(found.group(1))
                            single = True
                finally:
                    if raw.value:
                        ole.CoTaskMemFree(raw)
            yield pid.value, control, single

    def sessions(self):
        return {pid for pid,_,single in self.session_controls() if single}


def devices():
    enum = Com()
    check(ole.CoCreateInstance(guid("bcde0395-e52f-467c-8e3d-c4579291692e"), None, 23,
                               guid("a95664d2-9614-4f35-a746-de8db63617e6"), B(enum)))
    result = []
    for flow in (0, 1):
        items = enum.get(3, flow, 1)
        n = U()
        items.call(3, B(n))
        result.extend(Device(items.get(4, i), flow) for i in range(n.value))
    return result


def process_client(pid):
    if sys.getwindowsversion().build < 19041 or pid <= 0:
        raise RuntimeError("系统过旧或进程号无效")
    # IActivateAudioInterfaceCompletionHandler with IAgileObject marker.
    done = threading.Event()
    result, status = Com(), H(-1)
    accepted = {guid(x).raw for x in (
        "00000000-0000-0000-c000-000000000046", "94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90",
        "41d949ab-9862-444a-80f6-c261334da5eb")}
    refs = [1]

    @c.WINFUNCTYPE(H, P, P, c.POINTER(P))
    def query(this, iid, out):
        if c.string_at(iid, 16) not in accepted:
            out[0] = None
            return -2147467262
        out[0] = this
        refs[0] += 1
        return 0

    @c.WINFUNCTYPE(U, P)
    def add(this):
        refs[0] += 1
        return refs[0]

    @c.WINFUNCTYPE(U, P)
    def release(this):
        refs[0] -= 1
        return refs[0]

    @c.WINFUNCTYPE(H, P, P)
    def complete(this, op):
        borrowed = Com(op)
        try:
            borrowed.call(3, B(status), B(result))
        finally:
            borrowed.value = None
            done.set()
        return 0

    table = (P * 4)(*[c.cast(f, P) for f in (query, add, release, complete)])
    handler = P(c.addressof(table))
    params = (U * 3)(1, pid, 0)  # PROCESS_LOOPBACK / INCLUDE_TARGET_PROCESS_TREE
    prop = (c.c_uint64 * 3)(65, 12, c.addressof(params))  # VT_BLOB
    operation = Com()
    _callbacks.append((handler, table, query, add, release, complete, params, prop))
    check(c.windll.Mmdevapi.ActivateAudioInterfaceAsync(
        c.c_wchar_p(r"VAD\Process_Loopback"), CLIENT, prop, B(handler), B(operation)))
    if not done.wait(5):
        raise RuntimeError("进程回环激活超时")
    check(status.value)
    try:
        return result.get(0, CLIENT)
    finally:
        result.close()


_callbacks = []  # Keep callback memory alive until process exit, even on timeout.


class Stream:
    def __init__(self, device=None, *, pid=None, buffer_ms=60):
        import struct
        self.capture = pid is not None or device.flow == 1
        self.client = process_client(pid) if pid is not None else device.activate(CLIENT)
        fmt = c.create_string_buffer(struct.pack("<HHIIHHH", 1, 1, 24000, 48000, 2, 16, 0))
        flags = 0x88000000 | (0x20000 if pid is not None else 0)
        self.client.call(3, 0, flags, c.c_int64(buffer_ms*10000), c.c_int64(0), fmt, None)
        size = U()
        if not self.capture:
            self.client.call(4, B(size))
        self.size = size.value
        self.io = self.client.get(14, CAPTURE if self.capture else RENDER)
        self.client.call(10)

    def read(self):
        assert self.capture
        out = bytearray()
        n, flags, ptr = U(), U(), P()
        while True:
            self.io.call(5, B(n))
            if not n.value:
                return bytes(out)
            self.io.call(3, B(ptr), B(n), B(flags), None, None)
            try:
                out.extend(bytes(n.value*2) if flags.value & 2 else c.string_at(ptr, n.value*2))
            finally:
                self.io.call(4, n)

    def padding(self):
        n = U()
        self.client.call(6, B(n))
        return n.value

    def write(self, data):
        assert not self.capture
        n = min(len(data)//2, self.size - self.padding())
        if n > 0:
            ptr = P()
            self.io.call(3, n, B(ptr))
            c.memmove(ptr, bytes(data[:2*n]), 2*n)
            self.io.call(4, n, 0)
            del data[:2*n]
        return max(0, n)

    def flush(self):
        self.client.call(11)
        self.client.call(12)
        self.client.call(10)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.client.call(11)
        finally:
            self.io.close()
            self.client.close()
