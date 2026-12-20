import threading
import unittest
from unittest.mock import patch

import bridge as b
from probe import levels, tone


class Device:
    def __init__(self, name, flow):
        self.name, self.flow = name, flow


def pair(letter):
    return [Device(f"CABLE-{letter} {label} (VB-Audio Cable {letter})", flow)
            for flow,label in enumerate(["Input", "Output"])]


class Test(unittest.TestCase):
    def setUp(self):
        self.q, self.a = pair("A"), pair("B")
        self.head = Device("headphones", 0)
        self.mic = Device("physical", 1)
        self.sessions = {self.q[0]: set(), self.q[1]: {12}, self.a[0]: set(),
                         self.a[1]: {22}, self.head: {11,21}, self.mic: set()}
        self.procs = {11: ("qq.exe",1), 12: ("qq.exe",1),
                      21: ("agent.exe",2), 22: ("agent.exe",2)}
        self.state = self.sessions, self.procs

    def link(self):
        return b.inspect(self.state, 11, 21)

    def test_two_cables_required(self):
        with self.assertRaises(RuntimeError):
            b.ports(self.q)
        std = [Device("CABLE "+s+" (VB-Audio Virtual Cable)", i)
               for i,s in enumerate(("Input","Output"))]
        self.assertEqual(b.ports(self.a+std)[0], tuple(std))

    def test_free_pair_rates(self):
        std = [Device("CABLE "+s+" (VB-Audio Virtual Cable)", i)
               for i,s in enumerate(("Input","Output"))]
        hi = [Device("Hi-Fi Cable "+s+" (VB-Audio Hi-Fi Cable)", i)
              for i,s in enumerate(("Input","Output"))]
        pairs = b.ports(hi+std)
        self.assertEqual(pairs, [tuple(std), tuple(hi)])
        hi[0].mix_rate = hi[1].mix_rate = lambda:48000
        b.check_rates(pairs)
        hi[1].mix_rate = lambda:44100
        with self.assertRaises(RuntimeError):
            b.check_rates(pairs)

    def test_real_mic_on_redial(self):
        self.link()
        self.sessions[self.q[1]].clear()
        self.sessions[self.mic].add(12)
        with self.assertRaises(RuntimeError):
            self.link()
        self.sessions[self.q[1]].add(12)
        with self.assertRaises(RuntimeError):
            self.link()
        self.sessions[self.mic].clear()
        self.link()

    def test_other_audio(self):
        self.sessions[self.a[0]].add(99)
        with self.assertRaises(RuntimeError):
            self.link()
        self.sessions[self.a[0]].clear()
        self.procs[21] = ("agent.exe", 11)
        with self.assertRaises(RuntimeError):
            self.link()

    def test_swapped_mics(self):
        self.sessions[self.q[1]], self.sessions[self.a[1]] = {22}, {12}
        with self.assertRaises(RuntimeError):
            self.link()

    def test_synthetic_relay_and_close(self):
        received, closed = {}, []
        stop = threading.Event()
        tones = {11:tone(730), 21:tone(1570)}
        class Audio:
            def __init__(self, device=None, pid=None):
                self.key = pid or device
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                closed.append(self.key)
            def read(self):
                block = tones[self.key][:960]
                del tones[self.key][:960]
                return block
            def write(self, data):
                received.setdefault(self.key, bytearray()).extend(data)
                data.clear()
                if all(not v for v in tones.values()):
                    stop.set()
        with patch.object(b, "snapshot", return_value=self.state), patch.object(b.w, "Stream", Audio):
            b.relay(self.link(), stop, lambda _: None)
        self.assertCountEqual(closed, [11,21,self.q[0],self.a[0]])
        self.assertEqual(received[self.q[0]], tone(1570))
        self.assertEqual(received[self.a[0]], tone(730))
        self.assertLess(levels(received[self.q[0]])[0], 1)

    def test_hangup(self):
        self.link()
        self.sessions[self.head].remove(11)
        with self.assertRaises(RuntimeError):
            self.link()

    def test_backlog(self):
        class Blocked:
            def write(self, data):
                pass
        pipe = b.Pipe(Blocked())
        pipe.pump(tone(730))
        self.assertLessEqual(len(pipe.pending), 5760)
