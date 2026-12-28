"""Quiet audio room with optional local playback monitoring."""
from contextlib import ExitStack
from pathlib import Path
import os
import ctypes as c
import time
import threading

import bridge as b
import routing as r
import wasapi as w

HERE = Path(__file__).parent
KNOWN = {"chatgpt.exe", "deepseek harness.exe", "dot.exe", "doubao.exe", "豆包.exe", "qq.exe",
         "weixin.exe", "wechat.exe", "msedge.exe", "chrome.exe", "firefox.exe"}


def apps(state):
    sessions, procs = state
    visible=set()
    @c.WINFUNCTYPE(c.c_int,w.P,w.P)
    def collect(hwnd,_):
        user=c.windll.user32
        if user.IsWindowVisible(w.P(hwnd)) and user.GetWindowTextLengthW(w.P(hwnd)):
            pid=w.U()
            user.GetWindowThreadProcessId(w.P(hwnd),w.B(pid))
            visible.add(pid.value)
        return 1
    c.windll.user32.EnumWindows(collect,None)
    active = {pid for ids in sessions.values() for pid in ids}
    answer = {}
    for pid,(name,_) in procs.items():
        if pid == os.getpid() or name in ("system", "audiodg.exe"):
            continue
        if name not in KNOWN and pid not in active and pid not in visible:
            continue
        path = w.process_path(pid)
        if path == "?":
            continue
        if name not in answer or pid in active:
            answer[name] = pid
    return answer


def endpoints(state):
    pairs = b.ports(state[0])
    b.check_rates(pairs)
    (mouth, remote_mic), (remote_out, ear) = pairs
    return ((mouth, ear), (remote_out, remote_mic))


def fingerprint(ports):
    return tuple(d.id for pair in ports for d in pair)


class RoomDefaultDeviceError(RuntimeError):
    pass


def verify_defaults(ports, *, devices=None):
    enum = w.Com()
    w.check(w.ole.CoCreateInstance(w.guid("bcde0395-e52f-467c-8e3d-c4579291692e"),None,23,
                                   w.guid("a95664d2-9614-4f35-a746-de8db63617e6"),w.B(enum)))
    lines = fingerprint(ports)
    # Steam's virtual microphone can stay active without a physical mic.
    # Let Windows default to a room cable in that case. The session audit
    # and silent self-test still check who is using the room cables.
    no_external_capture = devices is not None and not any(
        d.flow == 1 and d.id not in lines
        and "steam streaming microphone" not in d.name.casefold()
        for d in devices
    )
    for flow, direction in enumerate(("播放设备", "麦克风")):
        if flow == 1 and no_external_capture:
            continue
        for role in range(3):
            d = w.Device(enum.get(4, flow, role),flow)
            if d.id in lines or "cable in 16ch" in d.name.lower():
                setting = "默认通信" if role == 2 else "默认"
                replacement = "扬声器或耳机" if flow == 0 else "房间虚拟线路以外的录音设备"
                raise RoomDefaultDeviceError(
                    f"Windows 的{setting}{direction}是 {d.name}。请改为{replacement}。"
                )


def occupied(state, names):
    sessions, procs = state
    return [d for d,ids in sessions.items() if any(procs.get(pid,("",))[0] in names for pid in ids)]


def effect_state(state, ports):
    # Windows also lists the process-loopback reader on the virtual render
    # endpoint. Exclude only our own session here, never the entire executable.
    sessions, procs = state
    out = ports[0][0]
    return {**sessions, out: sessions[out] - {os.getpid()}}, procs


def monitor_outputs(devices, ports):
    lines = fingerprint(ports)
    return [d for d in devices if not d.flow and d.id not in lines
            and not any(label in d.name.casefold() for label in ("cable", "steam streaming"))]


class Monitor:
    def __init__(self, ports, output):
        self.ids = tuple(pair[1].id for pair in ports)
        self.output = output
        self.ready = False
        self.error = ""
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.run, daemon=True)

    def run(self):
        try:
            w.check(w.ole.CoInitializeEx(None, 0))
            try:
                devices = w.devices()
                ports = endpoints((devices, {}))
                b.require(tuple(pair[1].id for pair in ports) == self.ids, "通话线路已变化")
                output = next(d for d in monitor_outputs(devices, ports) if d.id == self.output)
                with ExitStack() as stack:
                    taps = [stack.enter_context(w.Stream(mic)) for _, mic in ports]
                    pipes = [b.Pipe(stack.enter_context(w.Stream(output))) for _ in taps]
                    self.ready = True
                    while not self.stop.wait(.005):
                        for tap, pipe in zip(taps, pipes):
                            pipe.pump(tap.read())
            finally:
                w.ole.CoUninitialize()
        except Exception:
            self.error = "监听已中断，请检查所选扬声器、耳机和线路后重试"
        finally:
            self.ready = False

    def close(self):
        self.stop.set()
        self.worker.join(3)
        b.require(not self.worker.is_alive(), "正在释放监听设备")


def qq_warning(state, pair, root, manual_name="qq.exe"):
    sessions,procs=state
    wrong=[]
    for device,ids in sessions.items():
        # 外放回铃音由 SpeakerGuard 自动静音；这里只提示选错的麦克风，
        # 避免拨号时把已经选对的设备误报成故障。
        if device.flow and device.id!=pair[1].id and any(manual_process_root(procs,p,manual_name)==root for p in ids):
            wrong.append("麦克风正在用 "+device.name+"，请改为 "+pair[1].name.split(" (")[0])
    return "请先将小号通话静音。小号"+"；".join(wrong) if wrong else ""


def audit(state, ports, names, manual_root=None, manual_name="qq.exe"):
    """Return render/capture activity. Never infer isolation from preferences alone."""
    sessions, procs = state
    allowed = {d.id: names[i] if i < len(names) else None
               for i,pair in enumerate(ports) for d in pair}
    found = set()
    for d, ids in sessions.items():
        for pid in ids:
            name = procs.get(pid, ("?",))[0]
            if d.id in allowed:
                if manual_root and d in ports[1]:
                    b.require(manual_process_root(procs,pid,manual_name)==manual_root,
                              "非指定小号占用了线路，请结束冲突音频")
                else:
                    b.require(name == allowed[d.id], f"{d.name} 正被 {name} 使用，请结束冲突音频")
                found.add(d.id)
            elif "cable in 16ch" in d.name.lower():
                raise RuntimeError("标准线的 16 声道入口被占用")
            elif name in names:
                raise RuntimeError(f"{name} 正在使用房间外设备 {d.name}，请立即结束语音")
    return tuple(tuple(d.id in found for d in pair) for pair in ports)


def quiet_test(cancel=None):
    import probe
    state = b.snapshot()
    ports = endpoints(state)
    verify_defaults(ports, devices=state[0])
    audit(state, ports, ())
    with ExitStack() as stack:
        taps = [stack.enter_context(w.Stream(mic)) for _,mic in ports]
        sinks = [stack.enter_context(w.Stream(out)) for out,_ in ports]
        data = [probe.tone(730), probe.tone(1570)]
        samples = [bytearray(), bytearray()]
        until = time.monotonic()+2.45
        due = 0
        while time.monotonic() < until:
            if cancel and cancel.is_set():
                raise RuntimeError("已取消自检")
            if time.monotonic() >= due:
                for d in w.devices():
                    ids = d.sessions()
                    if d.id in fingerprint(ports) or "cable in 16ch" in d.name.lower():
                        b.require(not ids - {os.getpid()}, "测试时线路被占用")
                    else:
                        b.require(os.getpid() not in ids, "检测到测试进程使用了外部设备")
                due = time.monotonic()+.25
            for i in range(2):
                sinks[i].write(data[i])
                samples[i].extend(taps[i].read())
            time.sleep(.005)
        for i in range(2):
            probe.check(samples[i], 1-i)
    return fingerprint(ports)


def qq_root(procs,pid):
    seen=set()
    while pid in procs and procs[pid][0]=="qq.exe" and pid not in seen:
        seen.add(pid)
        parent=procs[pid][1]
        if procs.get(parent,("",))[0]!="qq.exe":
            return pid
        pid=parent


def manual_process_root(procs,pid,name):
    if name=="qq.exe":
        return qq_root(procs,pid)
    root=None
    seen=set()
    while pid in procs and pid not in seen:
        seen.add(pid)
        process,parent=procs[pid]
        if process==name:
            root=pid
        pid=parent
    return root


class SpeakerGuard:
    """Mute only render sessions owned by the selected small account outside its line."""
    def __init__(self,root,allowed,manual_name="qq.exe"):
        self.root=root
        self.manual_name=manual_name
        self.allowed=allowed
        self.stop=threading.Event()
        self.muted=[]
        self.events=0
        self.last=0.0
        self.error=""
        self.worker=threading.Thread(target=self.run,daemon=True)

    def scan(self,devices,procs):
        failures=[]
        for d in devices:
            if d.flow or d.id==self.allowed:
                continue
            try:
                for pid,ctl,single in d.session_controls():
                    if not single or manual_process_root(procs,pid,self.manual_name)!=self.root:
                        continue
                    volume=ctl.get(0,w.guid("87ce5498-68d6-44e5-9215-6da47ef883d8"))
                    try:
                        muted=w.U()
                        volume.call(6,w.B(muted))
                        if not muted.value:
                            volume.call(5,1,w.P())
                            self.muted.append(volume)
                            self.events+=1
                            self.last=time.monotonic()
                        else:
                            volume.close()
                    except Exception:
                        volume.close()
                        raise
            except Exception as exc:
                # One unreadable endpoint must not skip protection on the others.
                failures.append((d.name,str(exc)))
        return failures

    def run(self):
        devices=[]
        initialized=False
        try:
            w.check(w.ole.CoInitializeEx(None,0))
            initialized=True
            refresh=0
            started=w.process_start(self.root)
            while not self.stop.is_set():
                try:
                    if not started or started!=w.process_start(self.root):
                        break
                    now=time.monotonic()
                    if now>=refresh:
                        devices=[d for d in w.devices() if not d.flow]
                        refresh=now+1.0
                    failures=self.scan(devices,b.processes())
                    self.error=("小号外放保护检查失败："+failures[0][0]+"，请暂停通话") if failures else ""
                except Exception:
                    self.error="小号外放保护检查失败，请暂停通话"
                    refresh=0
                self.stop.wait(.015)
            if not self.stop.is_set():
                self.error="小号进程已关闭或外放保护已停止，请暂停通话"
        except Exception:
            self.error="小号外放保护检查失败，请暂停通话"
        finally:
            if initialized:
                for volume in self.muted:
                    try:
                        volume.call(5,0,w.P())
                    except Exception:
                        pass
                    try:
                        volume.close()
                    except Exception:
                        pass
                self.muted.clear()
                devices.clear()
                w.ole.CoUninitialize()

    def close(self):
        self.stop.set()
        self.worker.join(3)
        b.require(not self.worker.is_alive(),"正在恢复小号音量")


class Room:
    def __init__(self, folder=HERE):
        self.leases = [r.Lease(folder / (".room-"+label+".json"),
                        lambda flow=flow:r.Policy(flow), flow)
                       for flow,label in enumerate(("play","mic"))]
        self.names = ()
        self.paths = ()
        self.ids = ()
        self.manual_root = None
        self.manual_name = "qq.exe"
        self.manual_started = None
        self.manual_auto = False
        self.guard=None
        self.fx = None
        self.monitor = None

    def set_monitor(self, output=None):
        if output is not None:
            b.require(self.names and (self.manual_root or len(self.names) == 2), "请先连接外部通道并进入房间")
            self.verify()
            state = b.snapshot()
            ports = endpoints(state)
            b.require(any(d.id == output for d in monitor_outputs(state[0], ports)), "请选择可用的扬声器或耳机")
        if self.monitor:
            self.monitor.close()
            self.monitor = None
        if output is not None:
            monitor = Monitor(ports, output)
            monitor.worker.start()
            self.monitor = monitor

    def effect_ports(self,state,ports):
        import voice_fx
        out,mic=voice_fx.virtual(state)
        verify_defaults(((out,mic),))
        require_sink=ports[0][0]
        b.require(require_sink.id==self.fx.sink and not state[0][require_sink]-{os.getpid()},
                  "变声输出线路异常，已停止处理")
        return ((out,ports[0][1]),ports[1])

    def pending(self):
        return any(l.file.exists() for l in self.leases)

    def enter(self, names, tested, manual_root=None, pitch=0, voice=None, rvc_pitch=0, manual_name="qq.exe"):
        b.require(not self.names and not self.pending(), "请先退出上一个房间并恢复设置")
        b.require(not r.JOURNAL.exists(), "旧语音桥有待恢复设置，请先在旧窗口恢复")
        b.require(1 <= len(names) <= 2 and len(set(names)) == len(names), "请选择不同的应用")
        state = b.snapshot()
        roots={qq_root(state[1],p) for p,(n,_) in state[1].items() if n=='qq.exe'}
        started=None
        if manual_root:
            b.require(len(names)==1 and manual_name not in names
                      and state[1].get(manual_root, ("",))[0]==manual_name
                      and manual_process_root(state[1],manual_root,manual_name)==manual_root,"请核对小号窗口")
            if manual_name!="qq.exe":
                started=w.process_start(manual_root)
                b.require(started,"无法确认微信小号进程，请重新打开小号")
        if 'qq.exe' in names:
            b.require(len(roots)==1,"多个 QQ 共用系统偏好，请使用小号独立模式")
        ports = endpoints(state)
        verify_defaults(ports, devices=state[0])
        b.require(tested == fingerprint(ports), "请先运行静音自检")
        candidates = apps(state)
        b.require(all(n in candidates for n in names), "请先打开选定应用并刷新")
        audit(state, ports, ())
        b.require(not any(d.flow for d in occupied(state,names)), "请先结束语音或通话，再进入房间")
        if manual_root:
            b.require(not any(d.flow and any(manual_process_root(state[1],pid,manual_name)==manual_root
                                            for pid in owners) for d,owners in state[0].items()),
                      "请先结束小号通话，再进入房间")
        pids = [candidates[n] for n in names]
        paths = tuple(w.process_path(p).casefold() for p in pids)
        b.require(all(os.path.basename(p)==n for p,n in zip(paths,names)), "进程已变化，请刷新")
        try:
            if voice:
                import math
                import voice_fx
                shift = float(rvc_pitch or 0)
                b.require(math.isfinite(shift) and abs(shift) <= 12, "变调范围需要在 ±12 个半音以内")
                self.fx=voice_fx.RvcEffect(voice,ports[0][0],shift)
                self.fx.start()
                ports=self.effect_ports(state,ports)
                audit(state,ports,())
            elif pitch:
                import voice_fx
                self.fx=voice_fx.Effect(pitch,ports[0][0])
                ports=self.effect_ports(state,ports)
                audit(state,ports,())
            for flow, lease in enumerate(self.leases):
                lease.prepare([(pid,ports[i][flow]) for i,pid in enumerate(pids)])
            self.names, self.paths, self.ids = tuple(names), paths, tested
            self.manual_root=manual_root
            self.manual_name=manual_name
            self.manual_started=started
            self.manual_auto=False
            self.verify()
            if manual_root:
                self.guard=SpeakerGuard(manual_root,ports[1][0].id,manual_name)
                self.guard.worker.start()
        except Exception:
            self.leave()
            raise

    def adopt_small(self, root):
        """Bind the dedicated sandbox QQ when a single-app room is already on.

        Only the small-QQ lines become available to that process tree. Other
        QQ processes still fail the audit; renders sent elsewhere are muted by
        SpeakerGuard. Returns True only when this call created the binding.
        """
        if (not root or self.manual_root or len(self.names)!=1
                or 'qq.exe' in self.names):
            return False
        state=b.snapshot()
        roots={qq_root(state[1],p) for p,(n,_) in state[1].items() if n=='qq.exe'}
        b.require(root in roots,"小号进程已改变，请重新打开小号")
        ports=endpoints(state)
        guard=SpeakerGuard(root,ports[1][0].id)
        guard.worker.start()
        self.manual_root=root
        self.manual_auto=True
        self.guard=guard
        return True

    def verify(self):
        try:
            return self._verify()
        except Exception:
            self.set_monitor()
            if self.fx:
                self.fx.close()
            raise

    def _verify(self):
        state = b.snapshot()
        ports = endpoints(state)
        verify_defaults(ports, devices=state[0])
        b.require(self.ids == fingerprint(ports), "设备变化，请结束语音后退出房间")
        if self.manual_root:
            if (manual_process_root(state[1],self.manual_root,self.manual_name)!=self.manual_root
                    or (self.manual_started and w.process_start(self.manual_root)!=self.manual_started)):
                if not self.manual_auto:
                    raise RuntimeError("小号进程已关闭，请退出房间")
                guard,self.guard=self.guard,None
                self.manual_root=None
                self.manual_name="qq.exe"
                self.manual_started=None
                self.manual_auto=False
                self.set_monitor()
                if guard:
                    guard.close()
            # An automatically bound small QQ may exit independently. Its
            # binding is dropped above and the AI-only room stays usable.
        if self.fx:
            ports=self.effect_ports(state,ports)
            state=effect_state(state,ports)
        if self.monitor:
            sessions, procs = state
            state = ({d: ids - {os.getpid()} if d.id in self.monitor.ids else ids
                      for d, ids in sessions.items()}, procs)
        activity = audit(state, ports, self.names,self.manual_root,self.manual_name)
        candidates = apps(state)
        for i,name in enumerate(self.names):
            pid = candidates.get(name)
            b.require(pid and w.process_path(pid).casefold()==self.paths[i],
                      name+" 已退出或进程改变，请重新打开后恢复")
            for flow,dev in enumerate(ports[i]):
                policy = r.Policy(flow)
                b.require(all(r.same(policy.get(pid, role), r.target(dev)) for role in range(3)),
                          name+" 的 Windows 设备偏好变更，请结束语音")
        if self.fx:
            ids=state[0][ports[0][0]]
            if not ids:
                # Pre-arm the single application tree before its first syllable.
                roots={pid for pid,(name,parent) in state[1].items()
                       if name==self.names[0] and state[1].get(parent,("",))[0]!=name
                       and w.process_path(pid).casefold()==self.paths[0]}
                if len(roots)==1:
                    ids=roots
            elif len(ids)==1 and self.fx.pid:
                node=next(iter(ids))
                for _ in range(32):
                    if node==self.fx.pid:
                        ids={node}
                        break
                    node=state[1].get(node,("",0))[1]
            self.fx.update(ids)
        return activity

    def leave(self):
        self.set_monitor()
        if not self.names and not self.pending():
            if self.fx:
                self.fx.close()
                self.fx=None
            return
        names = set(self.names)
        for lease in self.leases:
            names.update(os.path.basename(e["path"]).lower() for e in lease.entries())
        state=b.snapshot()
        b.require(not any(d.flow for d in occupied(state,names)),
                  "仍有应用使用麦克风。请先结束语音和通话，保持软件打开，再恢复。")
        if self.manual_root:
            b.require(not any(d.flow and any(manual_process_root(state[1],pid,self.manual_name)==self.manual_root
                                            for pid in owners) for d,owners in state[0].items()),
                      "小号仍在使用麦克风，请先挂断通话。")
        if self.fx:
            self.fx.close()
            self.fx=None
        if self.guard:
            self.guard.close()
            self.guard=None
        errors = []
        for lease in reversed(self.leases):
            try:
                lease.restore()
            except Exception as exc:
                errors.append(str(exc))
        b.require(not errors, " / ".join(dict.fromkeys(errors)))
        self.names = self.paths = self.ids = ()
        self.manual_root = None
        self.manual_name = "qq.exe"
        self.manual_started = None
        self.manual_auto = False
