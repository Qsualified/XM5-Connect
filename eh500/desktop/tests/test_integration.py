"""静音回归，包含文件解码到最终 PCM，禁止访问声音输出。"""
from pathlib import Path
import queue
import sys
import tempfile
import threading
import unittest
import wave
from unittest.mock import patch
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from music_tuning import FREQUENCIES,MUSIC_PRESETS,design
from local_eq import Eq10,_decode_worker
from profiles import FLAT,Settings,Journal,save_json,load_export,apo_text
from peak_guard import PeakGuard
from device import State


class MusicChainTests(unittest.TestCase):
    def test_integrated_response(self):
        for rate in (44100,48000,96000):
            for name,target in MUSIC_PRESETS.items():
                eq=Eq10(rate,target,compensate=True)
                db=20*np.log10(np.abs(eq.frequency_response(FREQUENCIES)))
                _,preamp=design(target,rate)
                np.testing.assert_allclose(db-preamp,target,atol=1e-6,err_msg=name)

    def test_guard_across_chunk_edges(self):
        raw=np.full((3131,2),[.15,.12])
        raw[[0,1023,1024,3130],0]=[1.3,-1.8,1.2,-1.7]
        for rate in (44100,48000,96000):
            guard=PeakGuard(rate)
            frames=[guard.feed(raw[p:p+1024]) for p in range(0,len(raw),1024)]
            out=np.vstack([*frames,guard.flush()])
            self.assertEqual(out.shape,raw.shape)
            self.assertLessEqual(np.abs(out).max(),guard.ceiling+1e-12)
            np.testing.assert_allclose(out[:,0]/raw[:,0],out[:,1]/raw[:,1],atol=1e-12)
            whole=PeakGuard(rate).feed(raw,final=True)
            np.testing.assert_allclose(out,whole,atol=1e-12)
            self.assertLess(out[1015,1],out[850,1])

    def test_steady_bypass_quiet_and_short_file(self):
        signal=np.full((45,2),[.99,-.99])
        for active,samples in [(False,signal),(True,.1*signal)]:
            g=PeakGuard(48000)
            self.assertEqual(len(g.feed(samples,active)),0)
            np.testing.assert_array_equal(g.flush(),samples)

    def test_transient_and_live_updates(self):
        rate=48000
        wave_in=np.where((np.arange(rate)//240)%2,.99,-.99)
        stereo=np.stack([wave_in,wave_in*.5],axis=1)
        test=Eq10(rate,MUSIC_PRESETS["清透器乐"],compensate=True)
        peak=np.abs(test.process(stereo)).max()
        self.assertGreater(peak,1.06)
        eq=Eq10(rate,compensate=True)
        guard=PeakGuard(rate)
        out=[]
        for i,chunk in enumerate(np.array_split(stereo,40)):
            eq.set_gains(list(MUSIC_PRESETS.values())[i%4])
            out.append(guard.feed(eq.process(chunk)))
        result=np.vstack([*out,guard.flush()])
        np.testing.assert_allclose(result[:,1],result[:,0]/2,atol=1e-12)
        self.assertEqual(len(result),rate)
        self.assertLessEqual(np.abs(result).max(),guard.ceiling+1e-10)

    def test_decoder_to_pcm_at_control_frequencies(self):
        rate=48000
        t=np.arange(rate)/rate
        # 同一合成文件的两声道使用两个频点，检查前级、补偿、量化和通道隔离。
        source=np.sin(2*np.pi*t[:,None]*np.array([31,8000]))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"合成音乐.wav"
            with wave.open(str(path),"wb") as handle:
                handle.setnchannels(2)
                handle.setframerate(rate)
                handle.setsampwidth(2)
                handle.writeframes(np.rint(source*5200).astype("<i2").tobytes())
            for curve in [FLAT,*MUSIC_PRESETS.values()]:
                events=queue.Queue()
                _decode_worker(str(path),rate,0,lambda:curve,events,threading.Event())
                self.assertEqual(events.queue[-1],("eof",rate))
                raw=b"".join(v for k,v in events.queue if k=="pcm")
                pcm=np.frombuffer(raw,dtype="<i2").reshape(-1,2)
                self.assertEqual(pcm.shape,(rate,2))
                amp=np.linalg.norm(pcm[rate//2:].astype(float),axis=0)/(5200*np.sqrt(rate/4))
                wanted=np.array([curve[0],curve[8]])+design(curve,rate)[1]
                np.testing.assert_allclose(20*np.log10(amp),wanted,atol=.005)

    def test_apo_targets_use_eh500_frequencies(self):
        text=apo_text(MUSIC_PRESETS["自然人声"])
        rows=[s.split() for s in text.splitlines() if s.startswith("Filter")]
        self.assertEqual([int(c[5]) for c in rows],list(FREQUENCIES))
        self.assertIn("Preamp: -1.01",text)


class AppDataTests(unittest.TestCase):
    def test_previous_custom_name_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            cfg=Settings(folder)
            cfg["curves"]={"ASMR助眠":FLAT,"ASMR助眠 (个人)":MUSIC_PRESETS["温暖低频"]}
            cfg.save()
            loaded=Settings(folder)
            self.assertEqual(loaded["curves"]["ASMR助眠 (个人 2)"],FLAT)
            self.assertEqual(loaded["curves"]["ASMR助眠 (个人)"],MUSIC_PRESETS["温暖低频"])

    def test_offline_snapshot(self):
        sample=State.parse("@STATE 40 1 2 3 0 0 1")
        self.assertEqual(sample.sound,"深度降噪")
        for invalid in ("@STATE 40 0 0 3 0 0 1","@STATE 101 1 1 2 0 0 1","@STATE 40 3 1 0 0 0 1"):
            with self.assertRaises(ValueError):State.parse(invalid)

    def test_rcsp_snapshot(self):
        row="@STATE 40 1 2 254 0 0 1 rcsp 0.0.0.2"
        st=State.parse(row)
        self.assertEqual((st.sound,st.firmware,st.eq_label),("深度降噪","0.0.2","设备 EQ · FE"))
        self.assertTrue(st.can_set_mode)
        self.assertFalse(State.parse(row[:-1]+"3").can_set_mode)
        for bad in (row.replace("rcsp","other"),row.replace("254","256"),row[:-2],row+" 3",
                    row.split(" rcsp")[0],row.replace("1 2 254","1 3 254")):
            with self.assertRaises(ValueError):State.parse(bad)

    def test_presets_are_portable_and_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            cfg=Settings(folder)
            cfg["curves"]["歌单"]=FLAT
            cfg.save()
            self.assertEqual(Settings(folder)["curves"],cfg["curves"])
            path=folder/"export.json"
            doc=dict(format="eh500.eq.v1",hz=FREQUENCIES,curves={"歌单":MUSIC_PRESETS["自然人声"]})
            save_json(path,doc)
            merged=load_export(path,cfg["curves"])
            self.assertEqual(merged["歌单"],FLAT)
            self.assertEqual(merged["歌单 (2)"],MUSIC_PRESETS["自然人声"])
            save_json(path,{**doc,"curves":{"错误":[7.]*10}})
            with self.assertRaises(ValueError):load_export(path,merged)

    def test_history_does_not_count_pauses_or_sleep(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("profiles.time.time",return_value=1798282370) as clock:
                journal=Journal(Path(tmp))
                try:
                    track=("合成曲目","测试","本地播放")
                    for delta,song in [(0,track),(5,track),(10,None),(15,track),(900,track)]:
                        clock.return_value=1798282370+delta
                        journal.tick(37,song)
                    value=journal.db.execute("SELECT SUM(seconds) FROM play").fetchone()[0]
                    self.assertEqual(value,5)
                finally:
                    journal.db.close()


if __name__=="__main__":
    unittest.main()
