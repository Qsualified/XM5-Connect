"""参数均衡回归。只使用合成信号和临时偏好文件。"""
import json
import tempfile
import unittest
import sys
import queue
import threading
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from music_tuning import Parametric, design, FREQUENCIES, MUSIC_PRESETS, PEQ_PRESETS
from profiles import DEFAULT_CURVES, FLAT, Settings, load_export, export_curves, save_json, apo_text
from local_eq import Eq10, _decode_worker
from route import LiveEQ


class PeqTests(unittest.TestCase):
    def test_ost_and_whisper_voicing(self):
        f=np.geomspace(20,20000,24001)
        for rate in (44100,48000,96000):
            music=Eq10(rate,PEQ_PRESETS["星轨原声"],compensate=True)
            raw=20*np.log10(abs(music.frequency_response(f,preamp=False)))
            self.assertLess(abs(raw[(f>=60)&(f<=85)]).max(),.15)
            self.assertLess(raw[(f>=200)&(f<=300)].max(),-.30)
            self.assertGreater(raw[(f>=1600)&(f<=2100)].min(),.65)
            self.assertLess(raw[(f>=5400)&(f<=7500)].max(),-.3)
            self.assertLess(raw.max()+music.preamp_db,0.)
            whisper=Eq10(rate,PEQ_PRESETS["ASMR轻语"],compensate=True)
            original=Eq10(rate,MUSIC_PRESETS["ASMR助眠"],compensate=True)
            db=20*np.log10(abs(whisper.frequency_response(f)))
            delta=db-20*np.log10(abs(original.frequency_response(f)))
            self.assertEqual(whisper.preamp_db,0.)
            self.assertLessEqual(db.max(),0.)
            self.assertGreater(db[(f>=250)&(f<=2000)].min(),-.15)
            self.assertLess(delta[(f>=25)&(f<=50)].max(),-.6)
            self.assertLess(delta[(f>=5400)&(f<=7400)].max(),-.3)
            self.assertGreater(delta[(f>=14000)&(f<=16000)].min(),.2)

    def test_whisper_preserves_stereo_cues_across_packets(self):
        # 左右相差约 0.5 ms、幅度 2:1，交换领先侧重复。音量低于限幅阈值。
        curve=PEQ_PRESETS["ASMR轻语"]
        rng=np.random.default_rng(1562)
        for rate in (44100,48000,96000):
            delay=round(rate*.0005)
            sig=rng.uniform(-.05,.05,rate//4)
            x=np.column_stack((sig,np.pad(sig[:-delay]*.5,(delay,0))))
            for stereo in (x,x[:,::-1]):
                chain=LiveEQ(rate,curve)
                chunks=[chain.process(z,curve) for z in np.array_split(stereo,117)]
                y=np.vstack(chunks+[chain.limiter.flush()])
                self.assertEqual(y.shape,stereo.shape)
                leading,late=y.T if stereo is x else y.T[::-1]
                self.assertGreater(abs(leading).max(),.01)
                np.testing.assert_allclose(late[:delay],0.,atol=1e-12)
                np.testing.assert_allclose(late[delay:],.5*leading[:-delay],rtol=0,atol=1e-8)
                self.assertEqual(chain.limiter.memory,0.)

    def test_pop_matches_low_shelf_and_leaves_treble_alone(self):
        curve=DEFAULT_CURVES["流行耐听"]
        low=Parametric(curve.hz,curve.q,tuple(db if hz<=130 else 0. for hz,db in zip(curve.hz,curve.db)))
        f=np.geomspace(20,20000,24001)
        for rate in (44100,48000,96000):
            # 单独检验前三个峰值段能否逼近 105 Hz、Q 0.71 的 −1.2 dB 低架。
            r=1j*np.tan(np.pi*f/rate)/np.tan(np.pi*105/rate)
            a=10**(-1.2/40)
            reference=a*(r*r+np.sqrt(a)*r/.71+a)/(a*r*r+np.sqrt(a)*r/.71+1.)
            diff=20*np.log10(abs(Eq10(rate,low).frequency_response(f)/reference))
            self.assertLess(abs(diff).max(),.035)
            eq=Eq10(rate,curve,compensate=True)
            total=20*np.log10(abs(eq.frequency_response(f,preamp=False)))
            self.assertTrue(-1.25<total.min()<-1.15 and .6<total.max()<.7)
            self.assertTrue(850<f[total.argmax()]<1000)
            self.assertLess(abs(total[f>=4000]).max(),.12)
            self.assertLessEqual(total.max()+eq.preamp_db,0.)

    def test_pop_file_and_existing_user_data(self):
        curve=DEFAULT_CURVES["流行耐听"]
        data=Path(__file__).resolve().parents[1]/"presets"/"EH500-Pop.json"
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            path=folder/"pop.json"
            save_json(path,export_curves({"流行耐听":curve}))
            self.assertEqual(json.loads(data.read_text(encoding="utf8")),json.loads(path.read_text(encoding="utf8")))
            self.assertEqual(load_export(data,{"夜间":FLAT}),{"夜间":FLAT})
            pack=data.with_name("EH500-Music-ASMR.json")
            save_json(path,export_curves(PEQ_PRESETS))
            self.assertEqual(json.loads(pack.read_text(encoding="utf8")),json.loads(path.read_text(encoding="utf8")))
            self.assertEqual(load_export(pack,{}),{})
            scene=dict(name="流行耐听",mode=1,level=2,eq=1,exe="",when="")
            old=Settings(folder)
            old.update(curves={"流行耐听":FLAT},scenes=[scene],curve=curve)
            old.save()
            saved=Settings(folder)
            self.assertEqual(saved["curve"],curve)
            self.assertEqual(saved["scenes"],[scene])
            self.assertEqual(saved["curves"],{"流行耐听 (个人)":FLAT})
            save_json(path,export_curves({"流行耐听":FLAT}))
            self.assertEqual(load_export(path,{}),saved["curves"])

    def test_seed_preserves_each_preset_without_second_compensation(self):
        for rate in (44100,48000,96000):
            hz=np.geomspace(20,20000,2000)
            for target in DEFAULT_CURVES.values():
                before=Eq10(rate,target,compensate=True)
                after=Eq10(rate,Parametric.from_curve(target,rate),compensate=True)
                np.testing.assert_allclose(before.frequency_response(hz),after.frequency_response(hz),
                                           atol=1e-12,rtol=0)
                self.assertEqual(before.is_passthrough,after.is_passthrough)

    def test_q_changes_width_and_preserves_peak_and_phase_response(self):
        # 一个中心处的增益等于设定值。Q 变大后，偏离中心的频点受影响更少。
        p=Parametric.from_curve(FLAT,48000).edit(4,hz=925,db=4.5,q=.5)
        wide=Eq10(48000,p)
        narrow=Eq10(48000,p.edit(4,q=5.))
        self.assertAlmostEqual(20*np.log10(abs(narrow.frequency_response(925))),4.5,places=9)
        self.assertGreater(abs(wide.frequency_response(650)),abs(narrow.frequency_response(650)))
        self.assertEqual(narrow.frequency_response(925,band=0),1.)
        stereo=np.zeros((48000,2))
        stereo[0,:]=[.1,-.025]
        y=narrow.process(stereo)
        np.testing.assert_allclose(y[:,0],-4*y[:,1],atol=1e-12)
        np.testing.assert_allclose(np.fft.rfft(y[:,0])/.1,narrow.frequency_response(np.arange(24001)),
                                   atol=2e-11,rtol=0)

    def test_coincident_and_unsorted_peaks_preamp_and_limits(self):
        same=Parametric((1050,)*10,(10.,)*10,(6.,)*10)
        self.assertAlmostEqual(design(same,48000)[1],-60.01,places=6)
        rng=np.random.default_rng(331)
        for rate in (44100,48000,96000):
            hz=np.linspace(0,rate/2,30001)
            for _ in range(6):
                f=[20000,20,19999,20]+rng.integers(20,20001,6).tolist()
                p=Parametric(f,rng.choice([.1,.8,1.25,10.],10).tolist(),
                             rng.choice([-6.,6.],10).tolist())
                eq=Eq10(rate,p,compensate=True)
                combined=eq.frequency_response(hz)
                self.assertTrue(np.isfinite(combined).all())
                self.assertLessEqual(abs(combined).max(),1+1e-9)
                at=np.asarray(f)
                sections=np.prod([eq.frequency_response(at,band=i) for i in range(10)],axis=0)
                np.testing.assert_allclose(sections,eq.frequency_response(at,preamp=False),atol=1e-10)
        corner=Parametric.from_curve(FLAT,48000).edit(4,hz=20000,db=6.)
        self.assertTrue(Eq10(38400,corner,compensate=True).is_passthrough)
        with self.assertRaises(ValueError):apo_text(corner,38400)

    def test_live_and_file_paths_have_matching_output(self):
        rate=48000
        t=np.arange(rate)/rate
        s=np.sin(2*np.pi*t[:,None]*np.array([1640,5000]))
        source=np.rint(s*5200).astype("<i2")
        p=Parametric.from_curve(MUSIC_PRESETS["自然人声"],rate).edit(6,hz=1640,q=3.,db=4.)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"test.wav"
            with wave.open(str(path),"wb") as f:
                f.setparams((2,2,rate,0,"NONE",""))
                f.writeframes(source.tobytes())
            events=queue.Queue()
            _decode_worker(str(path),rate,0,lambda:p,events,threading.Event())
            self.assertEqual(events.queue[-1],("eof",rate))
            raw=b"".join(data for kind,data in events.queue if kind=="pcm")
            file_out=np.frombuffer(raw,dtype="<i2").reshape(-1,2)
        live=LiveEQ(rate,p)
        chunks=[live.process(x,p) for x in np.array_split(source.astype(np.float32)/32768,139)]
        routed=np.vstack(chunks+[live.limiter.flush()])
        self.assertEqual(routed.shape,source.shape)
        np.testing.assert_allclose(file_out,routed*32767,atol=.51,rtol=0)
        expected=abs(live.eq.frequency_response([1640,5000]))
        measured=np.linalg.norm(file_out[24000:],axis=0)/(5200*np.sqrt(12000))
        np.testing.assert_allclose(measured,expected,rtol=.0004)

    def test_switches_limit_peaks_and_return_to_flat(self):
        rng=np.random.default_rng(803)
        p=Parametric.from_curve(FLAT,48000).edit(5,hz=1550,q=.45,db=6.)
        live=LiveEQ(48000,FLAT)
        x=rng.uniform(-1,1,(240,2))
        for v in [p,p.edit(5,q=9.91),MUSIC_PRESETS["清透器乐"],*PEQ_PRESETS.values(),FLAT]*6:
            y=live.process(x,v)
            self.assertLessEqual(abs(y).max(),live.limiter.ceiling+1e-6)
        for _ in range(512):y=live.process(x*.1,FLAT)
        np.testing.assert_allclose(y,np.roll(x*.1,192,axis=0),atol=1e-7)

    def test_storage_export_and_reject_invalid_values(self):
        p=Parametric.from_curve(MUSIC_PRESETS["ASMR助眠"],48000).edit(4,hz=458,q=1.36,db=-2.2)
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            cfg=Settings(folder)
            cfg.update(curve=p,curves={"夜间":p,"普通":FLAT})
            cfg.save()
            cfg2=Settings(folder)
            self.assertEqual(cfg2,cfg)
            doc=export_curves(cfg2["curves"])
            self.assertEqual(doc["format"],"eh500.eq.v2")
            path=folder/"分享.json"
            save_json(path,doc)
            self.assertEqual(load_export(path,{"夜间":FLAT}),{"夜间":FLAT,"夜间 (2)":p,"普通":FLAT})
            self.assertIn("Fc 458 Hz Gain -2.20000 dB Q 1.36000000",apo_text(p))
            self.assertEqual(export_curves({"普通":FLAT})["format"],"eh500.eq.v1")
            for invalid in (dict(hz=True),dict(hz=0),dict(hz=20001),dict(db=6.1),
                            dict(q=0.),dict(q=np.nan),dict(q=10.01),dict(db=True)):
                with self.assertRaises(ValueError):p.edit(3,**invalid)
            save_json(path,dict(format="eh500.eq.v2",hz=FREQUENCIES,curves={"错误":dict(hz=[440],q=[1],db=[3])}))
            with self.assertRaises(ValueError):load_export(path,{})


if __name__=="__main__":
    unittest.main()
