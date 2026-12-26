"""Temporary per-application playback and recording preferences."""
import ctypes as c
import json
import os
from pathlib import Path
import sys
import tempfile

import wasapi as w

JOURNAL = Path(__file__).with_name(".restore-mics.json")
rt = c.windll.combase
rt.WindowsGetStringRawBuffer.restype = c.c_wchar_p


def string(text):
    handle = w.P()
    if text:
        w.check(rt.WindowsCreateString(c.c_wchar_p(text), len(text), c.byref(handle)))
    return handle


def target(device):
    if device.flow not in (0, 1) or not device.id.startswith("{0.0." + str(device.flow) + "."):
        raise RuntimeError("音频设备标识无效")
    suffix = ("e6327cad-dcec-4949-ae8a-991e976a79d2", "2eef81be-33fa-4800-9670-1cd474972c3f")
    return r"\\?\SWD#MMDEVAPI#" + device.id + "#{" + suffix[device.flow] + "}"


class Policy:
    def __init__(self, flow=1):
        self.flow = flow
        self.audio_pid = {}
        iid = ("ab3d4648-e242-459f-b02f-541c70306324" if sys.getwindowsversion().build >= 21390
               else "2a59116d-6c4f-45e0-a74f-707e3fef9258")
        self.obj = w.Com()
        name = string("Windows.Media.Internal.AudioPolicyConfig")
        try:
            w.check(rt.RoGetActivationFactory(name, w.guid(iid), c.byref(self.obj)))
        finally:
            rt.WindowsDeleteString(name)

    def get(self, pid, role):
        cached = self.audio_pid.get(pid)
        candidate = cached[0] if cached and self._same_process(pid, *cached) else pid
        if candidate == pid:
            self.audio_pid.pop(pid, None)
        try:
            return self._get(candidate, role)
        except RuntimeError as exc:
            if "80070057" not in str(exc):
                raise
            self.audio_pid.pop(pid, None)
            from bridge import processes
            path, session = w.process_path(pid), w.session_id(pid)
            if path == "?" or session is None or session != w.session_id(os.getpid()):
                raise
            name = os.path.basename(path)
            for peer, (exe, _) in processes().items():
                if (peer == candidate or not same(exe, name) or w.session_id(peer) != session
                        or not same(w.process_path(peer), path)):
                    continue
                try:
                    result = self._get(peer, role)
                except RuntimeError as retry:
                    if "80070057" not in str(retry):
                        raise
                    continue
                self.audio_pid[pid] = peer, path, session
                return result
            raise

    @staticmethod
    def _same_process(pid, peer, path, session):
        return (same(w.process_path(pid), path) and same(w.process_path(peer), path)
                and w.session_id(pid) == w.session_id(peer) == session)

    def _get(self, pid, role):
        result = w.P()
        try:
            self.obj.call(26, pid, self.flow, role, c.byref(result))
            return rt.WindowsGetStringRawBuffer(result, None) or ""
        finally:
            rt.WindowsDeleteString(result)

    def set(self, pid, role, value):
        cached = self.audio_pid.get(pid)
        if cached and not self._same_process(pid, *cached):
            raise RuntimeError("音频进程已变化，请重试")
        handle = string(value)
        try:
            self.obj.call(25, cached[0] if cached else pid, self.flow, role, handle)
        finally:
            rt.WindowsDeleteString(handle)


def same(a, b):
    return a.casefold() == b.casefold()


class Lease:
    def __init__(self, file=JOURNAL, factory=Policy, flow=1):
        self.file, self.factory, self.flow = file, factory, flow

    def entries(self):
        if not self.file.exists():
            return []
        try:
            entries = json.loads(self.file.read_text(encoding="utf-8"))
            if not isinstance(entries, list) or not 1 <= len(entries) <= 2:
                raise ValueError
            for entry in entries:
                if (not isinstance(entry, dict) or type(entry.get("pid")) is not int
                        or entry["pid"] <= 0 or not isinstance(entry.get("path"), str)
                        or not entry["path"] or entry["path"] == "?"
                        or not isinstance(entry.get("new"), str)
                        or not entry["new"].startswith(r"\\?\SWD#MMDEVAPI#{0.0." + str(self.flow) + ".")
                        or not isinstance(entry.get("old"), list)
                        or len(entry["old"]) != 3
                        or any(not isinstance(value, str) for value in entry["old"])):
                    raise ValueError
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError("恢复记录损坏，已停止修改 Windows 音频设置") from exc
        return entries

    def _save(self, entries, *, update=False):
        # Commit a complete snapshot before touching Windows. A crash during a
        # partial retry will still leave a usable snapshot of the previous state.
        self.file.parent.mkdir(parents=True, exist_ok=True)
        out = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.file.parent,
                                         prefix=".restore-", suffix=".tmp", delete=False)
        try:
            with out:
                json.dump(entries, out)
                out.flush()
                os.fsync(out.fileno())
            if update:
                os.replace(out.name, self.file)
            else:
                os.rename(out.name, self.file)  # no overwrite on Windows
        finally:
            Path(out.name).unlink(missing_ok=True)

    def prepare(self, assignments):
        if self.file.exists():
            raise RuntimeError("已有临时设置，请先恢复")
        policy = self.factory()
        entries = []
        seen = set()
        for pid, device in assignments:
            if device.flow != self.flow:
                raise RuntimeError("设备方向不匹配")
            path = w.process_path(pid)
            if path == "?" or path.casefold() in seen:
                raise RuntimeError("无法区分两个应用，请重新选择")
            seen.add(path.casefold())
            new = target(device)
            old = [policy.get(pid, role) for role in range(3)]
            if not all(same(value, new) for value in old):
                entries.append(dict(pid=pid, path=path, old=old, new=new))
        if not entries:
            return
        # Persist before the first write so a restart can retry restoration.
        self._save(entries)
        try:
            for e in entries:
                pid = e["pid"]
                if not same(w.process_path(pid), e["path"]):
                    raise RuntimeError("应用进程已变化")
                for role in range(3):
                    current = policy.get(pid, role)
                    if same(current, e["new"]):
                        continue
                    if not same(current, e["old"][role]):
                        raise RuntimeError("应用设置已变化")
                    if not same(w.process_path(pid), e["path"]):
                        raise RuntimeError("应用进程已变化")
                    policy.set(pid, role, e["new"])
                if not all(same(policy.get(pid, i), e["new"]) for i in range(3)):
                    raise RuntimeError("应用音频设置未生效")
        except Exception:
            self.restore()
            raise

    def restore(self):
        from bridge import processes
        entries = self.entries()
        if not entries:
            return
        policy = self.factory()
        failed = []
        for e in reversed(entries):
            name = os.path.basename(e["path"])
            try:
                pid = e["pid"]
                if not same(w.process_path(pid), e["path"]):
                    session = w.session_id(os.getpid())
                    pid = next(p for p,(n,_) in processes().items()
                               if same(n, name) and w.session_id(p) == session
                               and same(w.process_path(p), e["path"]))
                restored = {}
                for role, old in enumerate(e["old"]):
                    # Do not undo a separate change made by the user.
                    if same(policy.get(pid, role), e["new"]) and not same(old, e["new"]):
                        if not same(w.process_path(pid), e["path"]):
                            raise RuntimeError("应用进程已变化")
                        policy.set(pid, role, old)
                        restored[role] = old
                for role, old in restored.items():
                    if not same(policy.get(pid, role), old):
                        raise RuntimeError("未恢复")
            except Exception:
                failed.append(e)
        if failed:
            if len(failed) < len(entries):
                self._save(list(reversed(failed)), update=True)
            names = ", ".join(os.path.basename(e["path"]) for e in failed)
            raise RuntimeError(f"请重新打开 {names} 后再点恢复，尚未恢复的设置已保留")
        self.file.unlink()
