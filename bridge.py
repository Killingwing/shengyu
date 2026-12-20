"""QQ <-> desktop voice application. No network or model integration."""
import ctypes as c
import os
import re
import sys
import time
from contextlib import ExitStack
from dataclasses import dataclass

import wasapi as w


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def ports(devices):
    # Match stock VB-CABLE and A/B/C/D pairs by both endpoint and product.
    groups = {}
    for d in devices:
        label = "Output" if d.flow else "Input"
        if re.fullmatch(r"Hi[- ]?Fi Cable " + label +
                        r" \(VB-Audio Hi[- ]?Fi Cable\)", d.name, re.I):
            group = groups.setdefault("1-HIFI", [None, None])
            require(group[d.flow] is None, "Hi-Fi 虚拟线重名")
            group[d.flow] = d
            continue
        match = re.fullmatch(r"CABLE(?:-([A-D]))? " + label +
                             r" \(VB-Audio (Virtual Cable|Cable [A-D])\)", d.name, re.I)
        if not match:
            continue
        line = (match[1] or "").upper()
        expected = "Cable " + line if line else "Virtual Cable"
        if expected.lower() != match[2].lower():
            continue
        group = groups.setdefault(line, [None, None])
        require(group[d.flow] is None, "虚拟线重名，请检查设备")
        group[d.flow] = d
    pairs = [tuple(groups[k]) for k in sorted(groups) if all(groups[k])]
    require(len(pairs) >= 2, "需要两条线路，请检查 VB-CABLE 标准版和 Hi-Fi Cable。")
    return pairs[:2]


def check_rates(pairs):
    for sink, mic in pairs:
        if "hifi" in re.sub("[- ]", "", mic.name.lower()):
            require(sink.mix_rate() == mic.mix_rate(),
                    "请在 Windows 声音设置中将 Hi-Fi 播放和录音设备设为相同采样率")


class Entry(c.Structure):
    _fields_ = [("size", w.U), ("usage", w.U), ("pid", w.U), ("heap", c.c_size_t),
                ("module", w.U), ("threads", w.U), ("parent", w.U), ("priority", w.H),
                ("flags", w.U), ("name", c.c_wchar * 260)]


def processes():
    k = w.kernel
    k.CreateToolhelp32Snapshot.restype = w.P
    handle = w.P(k.CreateToolhelp32Snapshot(2, 0))
    require(handle.value != w.P(-1).value, "无法枚举进程")
    try:
        entry = Entry()
        entry.size = c.sizeof(entry)
        result = {}
        ok = k.Process32FirstW(handle, c.byref(entry))
        while ok:
            result[entry.pid] = (entry.name.lower(), entry.parent)
            ok = k.Process32NextW(handle, c.byref(entry))
        return result
    finally:
        k.CloseHandle(handle)


def snapshot():
    return {d: d.sessions() for d in w.devices()}, processes()


def renders(state):
    sessions, procs = state
    return {p: procs[p][0] for d, ids in sessions.items()
            if not d.flow and "cable" not in d.name.lower()
            for p in ids if p and p in procs and p != os.getpid()}


@dataclass(frozen=True)
class Link:
    qq: int
    agent: int
    name: str
    mics: tuple
    endpoints: tuple


def inspect(state, qq, agent):
    sessions, procs = state
    active = renders(state)
    require(active.get(qq) == "qq.exe", "QQ 播放已停止或选错进程")
    require(agent in active and active[agent] != "qq.exe", "语音软件未播放或选错进程")
    pairs = ports(sessions)
    mics = []
    for pid, (sink, mic) in zip((qq, agent), pairs):
        require(not sessions[sink] - {os.getpid()}, sink.name + " 被其他程序占用")
        require(len(sessions[mic]) == 1, "请让 " + active[pid] + " 单独使用 " + mic.name)
        owner = next(iter(sessions[mic]))
        require(owner in procs and procs[owner][0] == active[pid],
                "麦克风使用者与播放程序不符，请检查 " + mic.name)
        mics.append(owner)
        for d, ids in sessions.items():
            if d.flow and d != mic:
                require(not any(p in procs and procs[p][0] == active[pid] for p in ids),
                        active[pid] + " 正在使用其他麦克风，已停止")
        # Process loopback includes children. Reject other active child streams.
        for child in active:
            node, seen = child, set()
            while node in procs and node not in seen and node:
                seen.add(node)
                node = procs[node][1]
                require(node != pid, "选中的进程树包含其他播放进程，请关闭额外声音")
    return Link(qq, agent, active[agent], tuple(mics),
                tuple(d.name for pair in pairs for d in pair))


class Pipe:
    def __init__(self, sink):
        self.sink = sink
        self.pending = bytearray()
        self.last = time.monotonic()
        self.heard = False
        self.peak = 0

    def pump(self, data):
        if data:
            self.last = time.monotonic()
            peak = max(map(abs, memoryview(data).cast("h")), default=0)
            self.peak = max(peak, self.peak)
            self.heard |= peak > 32
            self.pending.extend(data)
            # At 24 kHz mono PCM16, keep at most 120 ms after a stall.
            if len(self.pending) > 5760:
                del self.pending[:-5760]
        if self.pending:
            self.sink.write(self.pending)


def relay(link, stop, notify):
    state = snapshot()
    require(inspect(state, link.qq, link.agent) == link, "设备或进程变化，请刷新")
    qq, agent = ports(state[0])
    check_rates((qq, agent))
    with ExitStack() as stack:
        sources = [stack.enter_context(w.Stream(pid=pid)) for pid in (link.qq, link.agent)]
        pipes = [Pipe(stack.enter_context(w.Stream(pair[0]))) for pair in (agent, qq)]
        start = time.monotonic()
        due = start
        while not stop.is_set():
            now = time.monotonic()
            if now >= due:
                require(inspect(snapshot(), link.qq, link.agent) == link,
                        "麦克风或进程变化，已断开")
                notify(tuple(p.peak for p in pipes))
                for p in pipes:
                    p.peak = 0
                due = now + .25
            for label, source, pipe in zip(("QQ", link.name), sources, pipes):
                pipe.pump(source.read())
                require(time.monotonic()-pipe.last < 3, label + " 回环无数据")
                require(pipe.heard or now-start < 25, label + " 持续静音，请核对进程")
            stop.wait(.005)


def doctor():
    print("Windows build", sys.getwindowsversion().build)
    sessions, procs = snapshot()
    for i, (d, ids) in enumerate(sessions.items()):
        print(i, "录音" if d.flow else "播放", d.name,
              [(pid, procs.get(pid, ("?",))[0]) for pid in ids])
    for label, pair in zip(("QQ", "Agent"), ports(sessions)):
        print(label, "麦克风选", pair[1].name)


if __name__ == "__main__":
    if sys.argv[1:] == ["doctor"]:
        try:
            doctor()
        except RuntimeError as exc:
            print(exc)
            sys.exit(1)
    else:
        from panel import main
        main()
