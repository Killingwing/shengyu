import unittest
from unittest.mock import patch,Mock
import room


class Device:
    def __init__(self,key,flow):
        self.id=self.name=key
        self.flow=flow


class RoomTests(unittest.TestCase):
    def setUp(self):
        self.ports=((Device("voice",0),Device("ear",1)),(Device("line",0),Device("remote",1)))
        self.sessions={d:set() for pair in self.ports for d in pair}
        self.state=(self.sessions,{5:("ai.exe",1),6:("phone.exe",1),7:("game.exe",1)})

    def test_defaults_allow_capture_without_a_physical_microphone(self):
        speaker = Device("speaker", 0)
        microphone = Device("microphone", 1)
        devices = [*self.sessions, speaker]
        defaults = [speaker, self.ports[0][1]]
        enum = Mock()
        enum.get.side_effect = lambda _, flow, role: defaults[flow]
        with patch.object(room.w, "Com", return_value=enum), patch.object(
            room.w.ole, "CoCreateInstance", return_value=0
        ), patch.object(room.w, "B"), patch.object(room.w, "Device", side_effect=lambda device, _: device):
            room.verify_defaults(self.ports, devices=devices)
            steam_microphone = Device("Microphone (Steam Streaming Microphone)", 1)
            room.verify_defaults(self.ports, devices=[*devices, steam_microphone])
            with self.assertRaisesRegex(room.RoomDefaultDeviceError, "默认麦克风"):
                room.verify_defaults(self.ports, devices=[*devices, steam_microphone, microphone])
            with self.assertRaisesRegex(room.RoomDefaultDeviceError, "默认麦克风"):
                room.verify_defaults(self.ports)
            defaults[0] = self.ports[0][0]
            with self.assertRaisesRegex(room.RoomDefaultDeviceError, "默认播放设备"):
                room.verify_defaults(self.ports, devices=devices)

    def test_only_selected_wechat_tree_can_use_small_account_lines(self):
        self.state[1].update({10:("weixin.exe",1),11:("weixin.exe",10),12:("wechatappex.exe",11),
                              20:("weixin.exe",1),21:("wechatappex.exe",20)})
        pair=self.ports[1]
        self.sessions[pair[0]].add(12)
        self.sessions[pair[1]].add(10)
        self.assertEqual(room.audit(self.state,self.ports,("ai.exe",),10,"weixin.exe")[1],(True,True))
        self.sessions[pair[1]].add(21)
        with self.assertRaisesRegex(RuntimeError,"非指定小号"):
            room.audit(self.state,self.ports,("ai.exe",),10,"weixin.exe")

    def test_only_small_qq_may_use_the_room(self):
        self.state[1].update({10:("qq.exe",1),11:("qq.exe",10),20:("qq.exe",1)})
        pair=self.ports[1]
        for d in pair:
            self.sessions[d]={11}
        self.sessions[Device("desktop",1)]={20}
        self.assertFalse(room.qq_warning(self.state,pair,10))
        self.assertEqual(room.audit(self.state,self.ports,("ai.exe",),10)[1],(True,True))
        self.sessions[pair[1]]={20}
        with self.assertRaises(RuntimeError):
            room.audit(self.state,self.ports,("ai.exe",),10)
        self.sessions[Device("physical",1)]={11}
        self.assertIn("physical",room.qq_warning(self.state,pair,10))

    def test_only_mute_small_qq_on_external_render(self):
        speaker=Device("speaker",0)
        small,large,shared=Mock(),Mock(),Mock()
        speaker.session_controls=lambda:[(11,small,True),(20,large,True),(11,shared,False)]
        guard=room.SpeakerGuard(10,"line")
        guard.scan([speaker,*self.ports[1]],{11:("qq.exe",10),10:("qq.exe",1),20:("qq.exe",1)})
        self.assertEqual(len(guard.muted),1)
        large.get.assert_not_called()
        shared.get.assert_not_called()

    def test_one_broken_device_does_not_skip_the_others(self):
        broken=Device("broken",0)
        broken.session_controls=Mock(side_effect=RuntimeError("boom"))
        speaker=Device("speaker",0)
        small=Mock()
        speaker.session_controls=lambda:[(11,small,True)]
        guard=room.SpeakerGuard(10,"line")
        failures=guard.scan([broken,speaker],{11:("qq.exe",10),10:("qq.exe",1)})
        self.assertEqual([name for name,_ in failures],["broken"])
        self.assertEqual(len(guard.muted),1)
        small.get.assert_called_once()

    def test_guard_thread_failure_is_reported(self):
        guard=room.SpeakerGuard(10,"line")
        with patch.object(room.w,"check",side_effect=RuntimeError("init failed")):
            guard.run()
        self.assertEqual(guard.error,"小号外放保护检查失败，请暂停通话")

    def test_guard_stops_with_error_when_process_disappears(self):
        guard=room.SpeakerGuard(10,"line")
        with patch.object(room.w,"check"), patch.object(room.w,"process_start",return_value=0):
            guard.run()
        self.assertIn("暂停通话",guard.error)

    def test_single_app_room_adopts_only_the_sandbox_qq(self):
        agent=room.Room()
        self.state[1].update({10:("qq.exe",1),20:("qq.exe",1)})
        with patch.object(room.b,"snapshot",return_value=self.state),patch.object(room,"endpoints",return_value=self.ports),patch.object(room,"SpeakerGuard") as guard_cls:
            guard=guard_cls.return_value
            self.assertFalse(agent.adopt_small(10))
            agent.names=("ai.exe",)
            self.assertTrue(agent.adopt_small(10))
            guard_cls.assert_called_once_with(10,"line")
            guard.worker.start.assert_called_once()
            self.assertEqual(agent.manual_root,10)
            self.assertTrue(agent.manual_auto)
            self.assertFalse(agent.adopt_small(20))
            other=room.Room()
            other.names=("ai.exe","phone.exe")
            self.assertFalse(other.adopt_small(10))
            other.names=("qq.exe",)
            self.assertFalse(other.adopt_small(10))
            other.names=("ai.exe",)
            with self.assertRaisesRegex(RuntimeError,"小号进程"):
                other.adopt_small(99)

    def test_leaving_clears_the_automatic_small_binding(self):
        agent=room.Room()
        agent.names=("ai.exe",)
        agent.manual_root=10
        agent.manual_auto=True
        guard=agent.guard=Mock()
        with patch.object(room.b,"snapshot",return_value=self.state),patch.object(room.r.Lease,"entries",return_value=[]),patch.object(room.r.Lease,"restore"):
            agent.leave()
        guard.close.assert_called_once()
        self.assertIsNone(agent.manual_root)
        self.assertFalse(agent.manual_auto)
        self.assertIsNone(agent.guard)

    def test_ringback_on_external_speaker_is_not_reported_as_wrong_device(self):
        speaker=Device("speaker",0)
        self.state[1].update({10:("qq.exe",1),11:("qq.exe",10)})
        self.sessions[speaker]={11}
        self.sessions[self.ports[1][0]]={11}
        self.assertFalse(room.qq_warning(self.state,self.ports[1],10))
        wrong=Device("wrong-mic",1)
        self.sessions[wrong]={11}
        self.assertIn("wrong-mic",room.qq_warning(self.state,self.ports[1],10))

    def test_idle_is_not_verified(self):
        self.assertEqual(room.audit(self.state,self.ports,("ai.exe",)),((False,False),(False,False)))

    @patch("room.os.getpid", return_value=11)
    def test_effect_reader_is_not_an_audio_source(self, _):
        out = self.ports[0][0]
        self.state[1].update({11:("pythonw.exe",1),12:("pythonw.exe",1)})
        for ids in ({5},{5,11},{5,11},{5},{5,11},{11}):
            self.sessions[out]=ids
            state=room.effect_state(self.state,self.ports)
            self.assertEqual(state[0][out], ids & {5})
            self.assertEqual(room.audit(state,self.ports,("ai.exe",))[0][0],5 in ids)
        self.sessions[out]={5,11,12}
        with self.assertRaises(RuntimeError):
            room.audit(room.effect_state(self.state,self.ports),self.ports,("ai.exe",))

    def test_independent(self):
        for d in self.ports[0]:
            self.sessions[d].add(5)
        self.sessions[Device("speaker",0)]={7}
        self.assertEqual(room.audit(self.state,self.ports,("ai.exe",)),((True,True),(False,False)))

    def test_external_mic_or_speaker(self):
        for flow in (0,1):
            d=Device("outside",flow)
            self.sessions[d]={5}
            with self.assertRaises(RuntimeError):
                room.audit(self.state,self.ports,("ai.exe",))
            del self.sessions[d]

    def test_unwanted_input(self):
        self.sessions[self.ports[1][0]]={7}
        with self.assertRaises(RuntimeError):
            room.audit(self.state,self.ports,("ai.exe",))

    def test_crossed(self):
        for i,pair in enumerate(self.ports):
            for d in pair:
                self.sessions[d]={5+i}
        self.assertEqual(room.audit(self.state,self.ports,("ai.exe","phone.exe")),((True,True),(True,True)))
        with self.assertRaises(RuntimeError):
            room.audit(self.state,self.ports,("phone.exe","ai.exe"))

    def test_restore_blocked_while_using_microphone(self):
        agent=room.Room()
        agent.names=("ai.exe",)
        self.sessions[self.ports[0][1]]={5}
        with patch.object(room.b,"snapshot",return_value=self.state),patch.object(room.r.Lease,"entries",return_value=[]):
            with self.assertRaises(RuntimeError):
                agent.leave()

    def test_monitor_plays_both_virtual_mics_only_to_selected_output(self):
        headphones = Device("headphones",0)
        speakers = Device("扬声器 (High Definition Audio Device)",0)
        devices = [*self.sessions,headphones,speakers,Device("Steam Streaming Speakers",0)]
        streams = [Mock() for _ in range(4)]
        for stream in streams:
            stream.__enter__ = Mock(return_value=stream)
            stream.__exit__ = Mock(return_value=False)
        streams[0].read.return_value = b"\x01\x00"
        streams[1].read.return_value = b"\x02\x00"
        monitor = room.Monitor(self.ports,speakers.id)
        monitor.stop.wait = Mock(side_effect=[False, True])
        with patch.object(room.w,"devices",return_value=devices), patch.object(room,"endpoints",return_value=self.ports), patch.object(room.w,"Stream",side_effect=streams) as stream:
            monitor.run()
        self.assertEqual(monitor.error, "")
        self.assertEqual([call.args[0] for call in stream.call_args_list],
                         [self.ports[0][1], self.ports[1][1], speakers, speakers])
        streams[2].write.assert_called_once_with(bytearray(b"\x01\x00"))
        streams[3].write.assert_called_once_with(bytearray(b"\x02\x00"))
        self.assertEqual(room.monitor_outputs(devices,self.ports),[headphones,speakers])
