"""24 kHz mono streaming pitch shift. Resampled, phase-aligned overlapping grains."""
import os
import threading
import time
import wasapi as w
from bridge import Pipe,require


class Shift:
    def __init__(self, semitones):
        import numpy as np
        self.np=np
        require(0 < abs(semitones) <= 5, "请选择 1 至 5 个半音")
        self.pos=np.arange(720)*2**(semitones/12)
        self.fade=.5-.5*np.cos(np.pi*np.arange(240)/240)
        self.tail=np.zeros(240)
        self.samples=np.zeros(0)
        self.axis=np.arange(1440)

    def feed(self,data):
        np=self.np
        x=np.concatenate((self.samples,np.frombuffer(data,dtype='<i2')))
        out=[]
        while len(x)>=1440:
            # Search +/-10 ms for a waveform-continuous join. Keep a fixed 20 ms hop.
            ref=np.interp(np.arange(int(self.pos[239])+1),self.pos[:240],self.tail)
            xx=x[:480+len(ref)]
            e=np.cumsum(np.r_[0.,xx*xx])
            corr=2*np.correlate(xx,ref)/(e[len(ref):]-e[:-len(ref)]+ref@ref+1)
            offset=np.argmax(corr-.04*((np.arange(481)-240)/240)**2)
            grain=np.interp(self.pos+offset,self.axis,x[:1440])
            grain[:240]=self.tail+(grain[:240]-self.tail)*self.fade
            self.tail=grain[480:]
            out.append(grain[:480].astype('<i2').tobytes())
            x=x[480:]
        self.samples=x.copy()
        return b''.join(out)


def virtual(state):
    devices=[d for d in state[0] if d.name.endswith('(Steam Streaming Microphone)')]
    require(len(devices)==2 and {d.flow for d in devices}=={0,1},"需要独立的 Steam Streaming Microphone 虚拟线")
    out,mic=sorted(devices,key=lambda d:d.flow)
    require(not state[0][mic],"中转麦克风被占用，请先关闭串流或监听")
    return out,mic


class Effect:
    def __init__(self,pitch,sink):
        self.pitch=pitch
        self.sink=sink.id
        self.pid=None
        self.stop=threading.Event()
        self.failure=None
        self.thread=None
        self.peak_ms=0
        Shift(pitch)

    def process(self,pid):
        try:
            w.check(w.ole.CoInitializeEx(None,0))
            try:
                dsp=Shift(self.pitch)
                target=next(d for d in w.devices() if d.id==self.sink)
                with w.Stream(pid=pid,buffer_ms=20) as src,w.Stream(target,buffer_ms=20) as dst:
                    pipe=Pipe(dst)
                    while not self.stop.wait(.004):
                        data=src.read()
                        start=time.perf_counter()
                        block=dsp.feed(data) if data else b''
                        self.peak_ms=max(self.peak_ms,(time.perf_counter()-start)*1000)
                        pipe.pump(block)
            finally:
                w.ole.CoUninitialize()
        except Exception:
            self.failure="变声通道中断，请结束语音并重新进房"

    def update(self,ids):
        require(len(ids)<=1,"多个发声进程，请关闭额外窗口")
        if self.failure:
            raise RuntimeError(self.failure)
        pid=next(iter(ids),None)
        if pid!=self.pid:
            self.close()
            if pid:
                self.pid=pid
                self.stop.clear()
                self.thread=threading.Thread(target=self.process,args=(pid,),daemon=True)
                self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(6)
            require(not self.thread.is_alive(),"正在等待变声通道释放")
        self.thread=self.pid=None


class RvcEffect:
    """Stream the AI's outbound audio through an isolated neural RVC worker.

    Failures keep the virtual route in place and stop sending audio: the raw
    AI voice is never used as a fallback when the converter goes away.
    """
    BLOCK = 480                 # 20 ms at 24 kHz mono
    NOISE_GATE = 10 ** (-55 / 20)
    MAX_BACKLOG = BLOCK * 6     # Bound queueing delay to 120 ms.

    def __init__(self, model_id, sink, pitch=0):
        from rvc_backend import RvcEngine
        self.engine = RvcEngine(model_id, pitch)
        self.model = self.engine.model
        self.pitch = float(pitch)
        self.sink = sink.id
        self.pid = None
        self.stop = threading.Event()
        self.failure = None
        self.thread = None
        self.peak_ms = 0.0
        self.silent_blocks = 0
        self.dropped_blocks = 0
        self.info = {}

    def start(self):
        try:
            self.info = self.engine.start()
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError("RVC 变声模型启动失败：" + str(exc)) from exc
        return self.info

    def describe(self):
        stats = self.engine.stats()
        return {
            "mode": "rvc",
            "model": self.model["name"],
            "model_id": self.model["id"],
            "shift": self.pitch,
            "block_ms": self.info.get("block_ms", 20.0),
            "extra_ms": self.info.get("extra_ms", 500),
            "prewarm_s": self.info.get("prewarm_s", 0.0),
            "calls": stats["calls"],
            "avg_ms": round(stats["avg_ms"], 2),
            "peak_ms": round(stats["peak_ms"], 2),
            "silent_blocks": self.silent_blocks,
            "dropped_blocks": self.dropped_blocks,
        }

    def process(self, pid):
        import numpy as np
        try:
            w.check(w.ole.CoInitializeEx(None, 0))
            try:
                target = next(d for d in w.devices() if d.id == self.sink)
                pending = np.zeros(0, dtype=np.float32)
                with w.Stream(pid=pid, buffer_ms=20) as src, w.Stream(target, buffer_ms=20) as dst:
                    pipe = Pipe(dst)
                    while not self.stop.is_set():
                        data = src.read()
                        if not data:
                            self.stop.wait(.004)
                            continue
                        pcm = np.frombuffer(data, dtype="<i2").astype(np.float32) * (1 / 32768.0)
                        pending = np.concatenate((pending, pcm))
                        if len(pending) > self.MAX_BACKLOG:
                            drop = (len(pending) - self.BLOCK * 4) // self.BLOCK
                            pending = pending[drop * self.BLOCK:]
                            self.dropped_blocks += drop
                        while len(pending) >= self.BLOCK and not self.stop.is_set():
                            block = pending[:self.BLOCK]
                            pending = pending[self.BLOCK:]
                            started = time.perf_counter()
                            output = self.engine.process(block)
                            self.peak_ms = max(self.peak_ms, (time.perf_counter() - started) * 1000)
                            if float(np.sqrt(np.mean(block * block))) < self.NOISE_GATE:
                                # Zero input still produces small RVC codec noise;
                                # never send that hiss into a live call.
                                output.fill(0.0)
                                self.silent_blocks += 1
                            output = np.rint(np.clip(output, -1.0, 1.0) * 32767).astype("<i2")
                            pipe.pump(output.tobytes())
            finally:
                w.ole.CoUninitialize()
        except Exception as exc:
            if not self.stop.is_set():
                self.failure = "RVC 变声中断，输出已静音。请结束通话，离开房间后重试"
                try:
                    self.engine._log_failure(str(exc))
                except Exception:
                    pass

    def update(self, ids):
        require(len(ids) <= 1, "多个发声进程，请关闭额外窗口")
        if self.failure:
            raise RuntimeError(self.failure)
        if self.thread and not self.thread.is_alive() and not self.stop.is_set():
            self.failure = "RVC 变声中断，输出已静音。请结束通话，离开房间后重试"
            raise RuntimeError(self.failure)
        pid = next(iter(ids), None)
        if pid != self.pid:
            thread = self._stop_audio()
            require(not thread or not thread.is_alive(), "正在等待变声通道释放")
            if pid:
                self.pid = pid
                self.stop.clear()
                self.thread = threading.Thread(target=self.process, args=(pid,), daemon=True, name="rvc-audio")
                self.thread.start()

    def _stop_audio(self):
        self.stop.set()
        thread, self.thread = self.thread, None
        self.pid = None
        if thread:
            thread.join(6)
        return thread

    def close(self):
        thread = self._stop_audio()
        # Always release the GPU process, even if an audio thread was stuck.
        try:
            self.engine.stop(grace=3)
        finally:
            if thread and thread.is_alive():
                thread.join(1)
        require(not thread or not thread.is_alive(), "正在等待变声通道释放")
