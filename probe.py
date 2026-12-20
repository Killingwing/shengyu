"""Synthetic test only. No live application audio sources."""
from contextlib import ExitStack
import math
import subprocess
import sys
from pathlib import Path
import time
from array import array

import wasapi as w


def tone(freq):
    return bytearray(array("h", (round(400*math.sin(2*math.pi*freq*i/24000))
                                 for i in range(48000))).tobytes())


def emit(index, name, freq):
    data = tone(freq)
    d = w.devices()[index]
    if d.flow or d.name != name or "cable" in name.lower():
        raise RuntimeError("播放设备已变化")
    with w.Stream(d) as sink:
        print("ready", flush=True)
        if sys.stdin.buffer.read(1) != b"x":
            return
        deadline = time.monotonic()+5
        while data or sink.padding():
            if time.monotonic() > deadline:
                raise RuntimeError("合成音播放超时")
            sink.write(data)
            time.sleep(.004)
        sys.stdin.buffer.read(1)


def levels(data):
    a = memoryview(data).cast("h")
    if len(a) < 24000:
        raise RuntimeError("合成音采样不足")
    def magnitude(freq):
        # Two Goertzel bins suffice for the isolation test.
        coeff = 2*math.cos(2*math.pi*freq/24000)
        values = []
        for start in range(0, len(a)-2399, 2400):
            x = y = 0.
            for sample in a[start:start+2400]:
                x, y = sample + coeff*x - y, x
            values.append(math.sqrt(max(0., x*x + y*y - coeff*x*y))/1200)
        return sorted(values)[3*len(values)//4]
    return [magnitude(f) for f in (730,1570)]


def check(data, expected):
    values = levels(data)
    print("730 / 1570 Hz", [round(x, 2) for x in values])
    if values[expected] < 10 or values[1-expected] > values[expected]*.03:
        raise RuntimeError("合成音缺失或串音")


def cleanup(p):
    p.stdin.close()
    try:
        p.wait(timeout=2)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    p.stdout.close()


def run(index, full=False, stop=None):
    ds = w.devices()
    device = ds[index]
    if index < 0 or device.flow or "cable" in device.name.lower():
        raise RuntimeError("请选择普通耳机播放设备")
    with ExitStack() as stack:
        if full:
            from bridge import ports, Pipe, check_rates
            qq, agent = ports(ds)
            check_rates((qq, agent))
            if any(d.sessions() for d in (*qq, *agent)):
                raise RuntimeError("请先关闭使用虚拟线的应用")
            sinks = [stack.enter_context(w.Stream(pair[0])) for pair in (agent, qq)]
            taps = [stack.enter_context(w.Stream(pair[1])) for pair in (agent, qq)]
            pipes = [Pipe(s) for s in sinks]
        sources, children = [], []
        for f in (730, 1570):
            exe = Path(sys.executable).with_name("python.exe")
            p = subprocess.Popen([str(exe), "-B", __file__, "emit", str(index),
                                  device.name, str(f)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            stack.callback(cleanup, p)
            if p.stdout.readline().strip() != b"ready":
                raise RuntimeError("测试音子进程启动失败")
            children.append(p)
            sources.append(stack.enter_context(w.Stream(pid=p.pid)))
        for p in children:
            p.stdin.write(b"x")
            p.stdin.flush()
        captured, returned = [bytearray(), bytearray()], [bytearray(), bytearray()]
        end = time.monotonic()+2.6
        while time.monotonic() < end:
            if stop and stop.is_set():
                raise RuntimeError("测试已取消")
            for i, src in enumerate(sources):
                data = src.read()
                captured[i].extend(data)
                if full:
                    pipes[i].pump(data)
                    returned[i].extend(taps[i].read())
            time.sleep(.004)
        for i in range(2):
            check(captured[i], i)
        if full:
            for i in range(2):
                check(returned[i], i)
    print("双向虚拟线路由通过" if full else "双进程隔离通过（未测虚拟线）")


if __name__ == "__main__":
    if sys.argv[1] == "emit":
        emit(int(sys.argv[2]), sys.argv[3], int(sys.argv[4]))
    else:
        try:
            run(int(sys.argv[1]), "--full" in sys.argv)
        except RuntimeError as exc:
            sys.exit(str(exc))
