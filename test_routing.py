from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import routing as r


class Fake:
    def __init__(self):
        self.data={(pid,role): ("original" if role else "") for pid in (1,2) for role in range(3)}
        self.block=None

    def get(self,pid,role):
        return self.data[pid,role]

    def set(self,pid,role,value):
        if self.block==(pid,role):
            raise RuntimeError("busy")
        self.data[pid,role]=value


class Recovery(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.policy=Fake()
        self.original=dict(self.policy.data)
        self.path=Path(self.tmp.name)/"prefs.json"
        self.lease=r.Lease(self.path,lambda:self.policy)
        self.targets=[(pid,SimpleNamespace(id="{0.0.1.00000000}."+str(pid),flow=1)) for pid in (1,2)]
        mock=patch.object(r.w,"process_path",side_effect=lambda pid:f"app{pid}.exe")
        mock.start()
        self.addCleanup(mock.stop)

    def test_reopen_and_restore(self):
        self.lease.prepare(self.targets)
        self.assertTrue(self.path.exists())
        self.assertNotEqual(self.policy.data,self.original)
        r.Lease(self.path,lambda:self.policy).restore()
        self.assertEqual(self.policy.data,self.original)
        self.assertFalse(self.path.exists())

    def test_partial_failure(self):
        self.policy.block=(2,1)
        with self.assertRaises(RuntimeError):
            self.lease.prepare(self.targets)
        self.assertEqual(self.policy.data,self.original)
        self.assertFalse(self.path.exists())

    def test_preserve_external_change(self):
        self.lease.prepare(self.targets)
        self.policy.data[1,1]="other"
        self.lease.restore()
        self.assertEqual(self.policy.data[1,1],"other")
        self.assertEqual(self.policy.data[2,1],"original")

    def test_retry(self):
        self.lease.prepare(self.targets)
        self.policy.block=(1,1)
        with self.assertRaises(RuntimeError):
            self.lease.restore()
        self.assertTrue(self.path.exists())
        self.policy.block=None
        self.lease.restore()
        self.assertEqual(self.policy.data,self.original)
        self.assertFalse(self.path.exists())


class AudioProcess(TestCase):
    def test_policy_uses_restarted_audio_process_from_same_executable_and_session(self):
        policy=r.Policy.__new__(r.Policy)
        policy.audio_pid={}
        policy.flow=0
        path=r"C:\Apps\DeepSeek Harness.exe"
        paths={1:path,2:r"D:\Apps\DeepSeek Harness.exe",3:path,4:path,5:path}
        processes={pid:("deepseek harness.exe",0) for pid in paths}
        def get(pid,role):
            if pid==5:
                return "audio-device"
            raise RuntimeError("WASAPI HRESULT 0x80070057")
        with (patch("bridge.processes",return_value=processes),
              patch.object(r.w,"process_path",side_effect=paths.__getitem__),
              patch.object(r.w,"session_id",side_effect=lambda pid: 2 if pid==3 else 1),
              patch.object(policy,"_get",side_effect=get) as query):
            self.assertEqual(policy.get(1,0),"audio-device")
            self.assertEqual(policy.get(1,1),"audio-device")
            self.assertEqual([call.args[0] for call in query.call_args_list],[1,4,5,5])
            paths[5]=paths[2]
            with self.assertRaisesRegex(RuntimeError,"音频进程已变化"):
                policy.set(1,1,"")
