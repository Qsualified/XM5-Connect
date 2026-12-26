"""EH500 的电脑播放均衡。只设计软件增益，不解释设备回读字节。"""

from dataclasses import dataclass
from functools import lru_cache
from math import isfinite, log10, sqrt

import numpy as np


# App 1.18 / 固件 1.0.9 的实际配置，见 research/recording-180410.json。
FREQUENCIES = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
MUSIC_PRESETS: dict[str, tuple[float, ...]] = {
    "自然人声": (-0.3, -0.4, -0.3, -0.2, 0.2, 0.7, 1.0, 0.5, -0.2, 0.0),
    "温暖低频": (1.5, 1.8, 1.3, 0.5, 0.0, 0.0, 0.2, 0.0, -0.3, -0.2),
    "清透器乐": (-0.5, -0.5, -0.3, -0.4, -0.1, 0.1, 0.3, 0.8, 1.1, 0.7),
    # 轻收低频碰麦和高频摩擦声，中段接近平直；留少量衰减使耦合补偿后也无需提升。
    "ASMR助眠": (-1.6, -0.9, -0.4, -0.2, -0.1, -0.1, -0.2, -0.6, -1.2, -0.7),
}
_LIMIT = 6.0
EQ_Q = sqrt(2.0)


@dataclass(frozen=True, slots=True)
class Parametric:
    """每段直接指定峰值滤波器。与十段滑杆的目标 dB 分开，避免再次补偿。"""
    hz: tuple[int, ...]
    q: tuple[float, ...]
    db: tuple[float, ...]

    def __post_init__(self):
        for name, lo, hi in (("hz",20,20000), ("q",.1,10.), ("db",-_LIMIT,_LIMIT)):
            values = getattr(self,name)
            allowed = (int,) if name == "hz" else (int,float)
            if not (isinstance(values,(list,tuple)) and len(values)==10 and
                    all(type(v) in allowed and lo<=v<=hi for v in values)):
                raise ValueError(f"参数均衡器需要十个 {lo} 至 {hi} 之间的 {name} 值")
            object.__setattr__(self,name,tuple(values))

    @classmethod
    def from_curve(cls, curve, rate):
        if isinstance(curve, cls):
            return curve
        stages, _ = design(curve, rate)
        return cls(FREQUENCIES, (EQ_Q,)*10, stages)

    def edit(self, index, **values):
        if not 0<=index<10 or values.keys()-{"hz","q","db"}:
            raise ValueError("频段或参数无效")
        def replace(name):
            old = getattr(self, name)
            return old[:index]+(values[name],)+old[index+1:] if name in values else old
        return Parametric(replace("hz"),replace("q"),replace("db"))


# 保留耳机的底层调音。电脑上的三组参数分别面向流行、原声和近耳录音。
PEQ_PRESETS = {
    # 按频率重排官方 EH500 编辑器的频点。前三段合成约 −1.2 dB 的低架。
    "流行耐听": Parametric(
        hz=(20, 66, 130, 250, 900, 1500, 2100, 2700, 3500, 7500),
        q=(.44, .75, .36, .80, 1., 1., 1.20, 1.50, 2., 1.),
        db=(-1.08, -.75, .10, 0., .60, 0., .30, 0., 0., 0.),
    ),
    # 让鼓点保留力度，轻收低中频，给密集编曲中的人声留出空间。
    "星轨原声": Parametric(
        hz=(31, 66, 130, 250, 900, 1850, 2700, 3500, 6800, 11000),
        q=(.85, .90, 1., .95, 1.05, 1., 1.30, 1.80, 1.65, 1.05),
        db=(-.40, .25, 0., -.50, .20, .85, 0., -.45, -.65, 0.),
    ),
    # 收窄高频衰减范围，避免整片削弱轻敲的细节。双耳共用这组参数。
    "ASMR轻语": Parametric(
        hz=(23, 48, 100, 250, 900, 2100, 3500, 5400, 7350, 11800),
        q=(.72, .96, 1.15, .80, 1., 1.20, 1.65, 1.75, 1.90, 1.20),
        db=(-2.05, -1.15, -.28, 0., 0., 0., -.18, -.80, -1.20, -.20),
    ),
}


def _weights(centres, points, factor=8.0):
    # RBJ peakingEQ 在 u = ln(tan(πf/fs)) 上关于中心对称。默认 4Q² = 8。
    return 1.0 / (1.0 + factor * np.sinh(centres[:, None] - points) ** 2)


@lru_cache(maxsize=8)
def _response_tables(sample_rate, hz=FREQUENCIES, q=None):
    centres = np.log(np.tan(np.pi * np.asarray(hz) / sample_rate))
    factor = 8.0 if q is None else 4 * np.asarray(q)[:,None] ** 2
    # 把所有中心放进网格，保证每段滤波器在每个小区间内单调。
    # 两端延伸到直流和奈奎斯特频率，避免只在可听频带内估算峰值。
    grid = np.arange(centres.min() - 3.0, centres.max() + 3.0, 0.005)
    points = np.unique(np.r_[-np.inf, grid, centres, np.inf])
    weights = _weights(centres, points, factor)
    left, right = weights[:, :-1], weights[:, 1:]
    return _weights(centres, centres, factor), np.maximum(left, right), np.minimum(left, right)


def _power(weights, gains):
    """各行是一段 RBJ，按列求级联功率增益 |H|²。"""
    a2 = 10.0 ** (gains[:, None] / 20.0)
    numerator = 1.0 + weights * (a2 - 1.0)
    denominator = 1.0 + weights * (1.0 / a2 - 1.0)
    return np.prod(numerator / denominator, axis=0)


def _headroom(stages,high,low):
    # 提升段取区间内最大权重，衰减段反取最小权重。逐段上界的积
    # 覆盖落在两个采样点之间的峰值。额外 0.01 dB 留给数值舍入。
    bounds = np.where(stages[:, None] > 0, high, low)
    peak_db = 10.0 * log10(_power(bounds, stages).max())
    return -peak_db - 0.01 if peak_db > 0.0 else 0.0


@lru_cache(maxsize=32)
def _parametric_design(curve, sample_rate):
    # 非标准低采样率输出只旁路超出奈奎斯特频率的段。保留原参数供切回高采样率使用。
    valid = [i for i,f in enumerate(curve.hz) if f*2 < sample_rate]
    stages = tuple(v if i in valid else 0.0 for i,v in enumerate(curve.db))
    if max(stages) <= 0:
        return stages, 0.0
    hz = tuple(curve.hz[i] for i in valid)
    q = tuple(curve.q[i] for i in valid)
    _,high,low = _response_tables(sample_rate,hz,q)
    return stages,_headroom(np.asarray(stages)[valid],high,low)


def design(gains, sample_rate=48000) -> tuple[tuple[float, ...], float]:
    """为十段目标或可调频点、Q 的独立峰值段计算滤波增益和前级。

    输入与每段增益均限于 ±6 dB。前级按稳态频响留量，不能代替瞬态限幅。
    在滑杆或采样率改变时调用。全零时播放器可直接旁路。
    """
    sample_rate = float(sample_rate)
    if not isfinite(sample_rate) or sample_rate <= 2 * FREQUENCIES[-1]:
        raise ValueError("采样率必须大于 32000 Hz，才能使用 16000 Hz 峰值段")
    if isinstance(gains,Parametric):
        return _parametric_design(gains,sample_rate)
    target = np.asarray(tuple(gains), dtype=float)
    if target.shape != (len(FREQUENCIES),) or not np.isfinite(target).all():
        raise ValueError("均衡器需要十个有限的增益值")
    if not target.any():
        return (0.0,) * len(FREQUENCIES), 0.0

    target = np.clip(target, -_LIMIT, _LIMIT)
    centres, high, low = _response_tables(sample_rate)
    stages = target
    # 本段在自己中心的 dB 增益恰好等于设置值，逐轮扣除其他九段的影响。
    for _ in range(16):
        response = 10.0 * np.log10(_power(centres, stages))
        stages = np.clip(stages + (target - response), -_LIMIT, _LIMIT)

    return tuple(stages.tolist()), _headroom(stages,high,low)
