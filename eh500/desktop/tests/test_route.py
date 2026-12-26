"""专用输出和真实命令调度器的离线回归，不打开音频设备。"""
from dataclasses import replace
from pathlib import Path
import sys
import unittest
import time
from collections import deque
import numpy as np
from PySide6.QtCore import QCoreApplication

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from device import Headset,State
from profiles import FLAT, MUSIC_PRESETS
from music_tuning import design
from wasapi import Endpoint,AudioStream
from route import LiveEQ,BoundedQueue,select_route

CABLE=Endpoint("vb","CABLE Input","VB-Audio Virtual Cable",2,48000,0)
EXTRA=replace(CABLE,id="surround",label="CABLE In 16ch")
OUT=Endpoint("paired","耳机","SIMGOT EH500",2,48000,0)


class RouteTests(unittest.TestCase):
    def test_pin_two_explicit_stereo_endpoints(self):
        speaker=replace(OUT,id="s",interface="Senary Audio")
        profiles=[speaker,replace(OUT,label="Hands-Free AG Audio"),replace(OUT,channels=1),
                  replace(OUT,flow=1),replace(OUT,rate=16000)]
        self.assertEqual(select_route([*profiles,OUT,CABLE,EXTRA]),(CABLE,OUT))
        for bad in profiles:
            with self.assertRaises(LookupError):select_route([CABLE,bad])
            with self.assertRaises(ValueError):AudioStream(None,bad)
        for bad in (EXTRA,speaker,OUT,replace(CABLE,flow=1),replace(CABLE,channels=16)):
            with self.assertRaises(LookupError):select_route([bad,OUT])
            with self.assertRaises(ValueError):AudioStream(None,bad,source=True)
        for kwargs in (dict(target="old"),dict(cable_id="old"),{}):
            with self.assertRaises(LookupError):
                select_route([OUT,replace(OUT,id="second"),CABLE],**kwargs)

    def test_stereo_timing_and_equalizer_response(self):
        for rate in (44100,48000):
            n=rate//100
            a=.1*np.sin(2*np.pi*1000*np.arange(rate)/rate)
            data=np.column_stack((a,.25*a)).astype(np.float32)
            for target in (FLAT,*MUSIC_PRESETS.values()):
                p=LiveEQ(rate,target)
                frames=[p.process(data[i:i+n],target) for i in range(0,rate,n)]
                self.assertEqual(len(frames[0]),n-round(.004*rate))
                out=np.vstack([*frames,p.limiter.flush()])
                self.assertEqual(out.shape,data.shape)
                np.testing.assert_allclose(out[:,1],.25*out[:,0],atol=1e-7)
                if target==FLAT:np.testing.assert_array_equal(data,out)
                rms=lambda x:np.sqrt(np.mean(x[rate//2:,0]**2))
                db=20*np.log10(rms(out)/rms(data))
                self.assertAlmostEqual(db,design(target,rate)[1]+target[5],places=4)

    def test_peak_limit_on_live_switches_and_return_to_flat(self):
        p=LiveEQ(48000,FLAT)
        block=np.ones((480,2),np.float32)*[.99,-.99]
        block[:240]*=-1
        for target in list(MUSIC_PRESETS.values())*6:
            y=p.process(block,target)
            self.assertLessEqual(np.abs(y).max(),p.limiter.ceiling+1e-6)
        for _ in range(260):y=p.process(block*.1,FLAT)
        np.testing.assert_allclose(y,np.roll(block*.1,192,axis=0),atol=1e-6)

    def test_queue_overload_and_stable_clocks(self):
        q=BoundedQueue(48000)
        ref=np.full((480,2),[.2,-.2],np.float32)
        for _ in range(300):
            q.append(ref,960)
            np.testing.assert_array_equal(q.take(480),ref)
        self.assertEqual((q.corrections,q.drops),(0,0))
        q.append(ref,2208)
        np.testing.assert_array_equal(q.take(480),ref)
        self.assertEqual(q.drops,0)
        q.append(np.tile(ref,(10,1)),480)
        self.assertGreater(q.drops,0)
        self.assertLessEqual(480+len(q.data),q.limit)
        self.assertAlmostEqual(float(q.data[0,0]),0.)
        np.testing.assert_equal(q.data[:,0],-q.data[:,1])

    def test_delayed_activation_keeps_first_half_second(self):
        q=BoundedQueue(48000,.515)
        data=np.arange(480*2*52,dtype=np.float32).reshape((-1,2))
        for part in np.split(data,52):q.append(part,960)
        self.assertEqual(q.drops,0)
        np.testing.assert_array_equal(q.take(len(data)),data)

    def test_cold_stable_watermark_preserves_every_sample(self):
        q=BoundedQueue(48000)
        block=np.linspace(-.4,.4,480,dtype=np.float32)[:,None]*np.array([[1,-1]],dtype=np.float32)
        for i in range(650):
            q.append(block,(36 if i<440 else 26)*48)
            np.testing.assert_array_equal(q.take(480),block)
        self.assertEqual((q.corrections,q.drops),(0,0))


class FakePipe:
    def __init__(self):
        self.writes=[]
        self.lines=deque()
    def canReadLine(self):return bool(self.lines)
    def readLine(self):return self.lines.popleft()
    def write(self,msg):
        self.writes.append(msg)
        return len(msg)


class DesktopQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.h=h=Headset()
        h.poller.stop()
        h.proc=FakePipe()
        h.state=State.parse("@STATE 40 2 0 3 0 0 1")
        self.addCleanup(h.watch.stop)

    def test_confirm_before_next_and_ignore_old_sessions(self):
        h=self.h
        h.apply(eq=1)
        h.apply(eq=2)
        h.apply(eq=4)
        other=FakePipe()
        other.lines.append(b"@STATE 40 2 0 1 0 0 1\n")
        h.receive(other)
        h.proc.lines.extend([b"12:03:12.139 RX seq=08 FE ms=23\r\n",
                             b"12:03:12.593 RX seq=0A FE data=0C 28 00 00 battery-report=00 ms=41\r\n"])
        h.receive(h.proc)
        self.assertEqual(h.battery_reports,1)
        self.assertEqual(list(h.waits),[23,41])
        self.assertEqual(h.proc.writes,[b"eq 1\n"])
        self.assertEqual(h.state.eq,3)
        h.proc.lines.append(b"@STATE 40 2 0 1 0 0 1\n")
        h.receive(h.proc)
        self.assertEqual(h.proc.writes,[b"eq 1\n",b"eq 4\n"])
        self.assertEqual(h.state.eq,1)
        self.assertEqual(h.confirmed,1)

    def test_stale_pending_writes_never_replay(self):
        h=self.h
        h.schedule("poll")
        h.apply(eq=4)
        h.queue[0]=("eq 4",time.monotonic()-6)
        h.proc.lines.append(b"@STATE 40 2 0 3 0 0 1\n")
        h.receive(h.proc)
        self.assertFalse(h.queue)
        self.assertEqual(h.proc.writes,[b"poll\n"])
        self.assertEqual(h.failed,1)
