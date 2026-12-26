"""本地播放器的双声道联动样本峰值保护。只处理 PCM，不接触设备。"""
import numpy as np
from scipy.ndimage import maximum_filter1d


class PeakGuard:
    ceiling = 10 ** (-1 / 20)

    def __init__(self, rate):
        self.lookahead = max(1, round(.004 * rate))
        self.release = .080 * rate
        self.memory = 0.0
        self.tail = np.empty((0, 2))
        self.pending = np.empty(0)
        self.history = np.zeros(self.lookahead)

    def feed(self, audio, active=True, *, final=False):
        """延迟 4 ms。旁路保持相同时间轴，文件结束时排空。"""
        n = self.lookahead
        stereo = np.concatenate((self.tail, audio))
        peaks = np.max(np.abs(audio), axis=1)
        needed = 1.0 - self.ceiling / np.maximum(self.ceiling, peaks) if active else np.zeros(len(peaks))
        ahead = np.concatenate((self.pending, needed))
        count = len(stereo) if final else max(0, len(stereo) - n)
        self.tail, self.pending = stereo[count:].copy(), ahead[count:].copy()
        if not count:
            return stereo[:0]
        # 对未来 n+1 个样本求最大衰减。过去 n+1 个窗口都覆盖当前样本，
        # 所以取平均能平滑进场，同时保持峰值上限。
        maxima = maximum_filter1d(ahead, n+1, origin=-((n+1)//2), mode="constant")[:count]
        extended = np.r_[self.history, maxima]
        self.history = extended[-n:].copy()
        sums = np.cumsum(np.r_[0., extended])
        attack = np.maximum((sums[n+1:] - sums[:-n-1]) / (n+1), ahead[:count])
        # d[i] = max(attack[i], d[i-1] * exp(-1/tau))，按音频块向量化。
        scale = np.exp(np.arange(1, count+1) / self.release)
        reduction = np.maximum(self.memory, np.maximum.accumulate(attack * scale)) / scale
        self.memory = reduction[-1] if reduction[-1] > 1e-12 else 0.
        return stereo[:count] * (1.0 - reduction[:, None])

    def flush(self):
        return self.feed(np.empty((0, 2)), final=True)
