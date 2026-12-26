"""用合成立体声比较同一 LiveEQ 和 PeakGuard 下分段调用与一次处理的代价。"""
from pathlib import Path
import json
import sys
from time import perf_counter_ns
from types import MethodType
import numpy as np
from scipy.signal import lfilter

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from music_tuning import Parametric,MUSIC_PRESETS
from route import LiveEQ


def sequential(bank,samples):
    if bank.states is None:
        bank.states=[np.zeros((2,samples.shape[1]),dtype=np.float64) for _ in bank.stages]
    y=samples*bank.scale
    for i,((b,a),g) in enumerate(zip(bank.coefficients,bank.stages)):
        if g:
            y,bank.states[i]=lfilter(b,a,y,axis=0,zi=bank.states[i])
    return y


def bench(n,iterations=1000):
    random=np.random.default_rng(500+n)
    rate=48000
    target=Parametric.from_curve(MUSIC_PRESETS["自然人声"],rate).edit(6,hz=1890,q=2.13,db=2.5)
    pipes=[LiveEQ(rate,target),LiveEQ(rate,target)]
    old=pipes[0].eq._active
    old.process=MethodType(sequential,old)
    times=np.empty((iterations,2))
    error=0.
    out=[None,None]
    for i in range(-60,iterations):
        data=random.normal(0.,.1,(n,2)).astype(np.float32)
        for j in (i%2,1-i%2):
            start=perf_counter_ns()
            out[j]=pipes[j].process(data,target)
            cost=perf_counter_ns()-start
            if i>=0:times[i,j]=cost/1e6
        error=max(error,float(np.max(abs(out[0]-out[1]),initial=0.)))
    assert error < 1e-6
    return dict(frames=n,rate=rate,blocks=iterations,max_abs=error,
                sequential_ms=np.percentile(times[:,0],[50,95,99]).round(5).tolist(),
                cascade_ms=np.percentile(times[:,1],[50,95,99]).round(5).tolist())


if __name__=="__main__":
    print(json.dumps([bench(n) for n in (144,480,960)],indent=2))
