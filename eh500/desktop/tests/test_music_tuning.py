"""离线验证软件均衡器，无需音频设备。"""

from itertools import product
import math
import sys
import time
import unittest
from pathlib import Path

import numpy as np

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from desktop.music_tuning import FREQUENCIES, MUSIC_PRESETS, design


RATES = (44100, 48000, 96000)
FLAT = (0.0,) * 10
ASMR_BANDS = ((30, 65), (250, 2000), (6000, 10000))
STRESS = {
    "全提升": (6.0,) * 10,
    "全衰减": (-6.0,) * 10,
    "交替": (6.0, -6.0) * 5,
    "反向交替": (-6.0, 6.0) * 5,
    "单段反向": (6.0,) * 3 + (-6.0,) + (6.0,) * 6,
    "相邻高频": (0.0,) * 8 + (6.0, 6.0),
    "混合": (6.0, 6.0, -6.0, 0.0, 6.0, -6.0, -6.0, 0.0, 1.0, 2.0),
}


def rbj_db(stages, rate, frequencies):
    """按播放器的标准 RBJ 系数直接求复频响，独立于设计器的权重公式。"""
    z = np.exp(-2j * np.pi * np.asarray(frequencies) / rate)
    h = np.ones_like(z)
    for centre, gain in zip(FREQUENCIES, stages, strict=True):
        w = 2 * math.pi * centre / rate
        alpha = math.sin(w) / (2 * math.sqrt(2))
        a = 10 ** (gain / 40)
        linear = -2 * math.cos(w) * z
        numerator = (1 + alpha * a) + linear + (1 - alpha * a) * z**2
        denominator = (1 + alpha / a) + linear + (1 - alpha / a) * z**2
        h *= numerator / denominator
    return 20 * np.log10(np.abs(h))


def measured_peak(stages, rate):
    grid = np.r_[0.0, np.geomspace(0.1, rate / 2, 32769), FREQUENCIES]
    return float(rbj_db(stages, rate, grid).max())


def midpoint_error(target, stages, rate):
    f = np.asarray(FREQUENCIES)
    midpoints = np.sqrt(f[:-1] * f[1:])
    expected = (np.array(target[:-1]) + target[1:]) / 2
    return np.abs(rbj_db(stages, rate, midpoints) - expected).max()


def asmr_ranges(stages, rate):
    response = [rbj_db(stages, rate, np.geomspace(lo, hi, 1024)) for lo, hi in ASMR_BANDS]
    return [(float(db.min()), float(db.max())) for db in response]


class MusicTuningTests(unittest.TestCase):
    def test_configuration_and_bypass(self):
        self.assertEqual(FREQUENCIES, (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000))
        self.assertEqual(set(MUSIC_PRESETS), {"自然人声", "温暖低频", "清透器乐", "ASMR助眠"})
        for rate in RATES:
            self.assertEqual(design(FLAT, rate), (FLAT, 0.0))

    def test_presets_fit_centres_and_midpoints(self):
        for rate in RATES:
            for name, target in MUSIC_PRESETS.items():
                with self.subTest(rate=rate, preset=name):
                    self.assertIsInstance(target, tuple)
                    self.assertLessEqual(max(map(abs, target)), 2.0)
                    stages, _ = design(target, rate)
                    raw = rbj_db(target, rate, FREQUENCIES) - target
                    fitted = rbj_db(stages, rate, FREQUENCIES) - target
                    self.assertLess(np.abs(fitted).max(), 0.0001)
                    self.assertLess(np.linalg.norm(fitted), 0.01 * np.linalg.norm(raw))
                    self.assertLess(midpoint_error(target, stages, rate), 0.6)

    def test_asmr_keeps_midrange_and_only_attenuates(self):
        for rate in RATES:
            with self.subTest(rate=rate):
                stages, preamp = design(MUSIC_PRESETS["ASMR助眠"], rate)
                self.assertLessEqual(max(stages), 0.0)
                self.assertEqual(preamp, 0.0)
                low, mid, high = asmr_ranges(stages, rate)
                self.assertTrue(-1.7 <= low[0] <= low[1] <= -0.8, low)
                self.assertTrue(-0.25 <= mid[0] <= mid[1] <= 0.0, mid)
                self.assertTrue(-1.3 <= high[0] <= high[1] <= -0.7, high)

    def test_headroom_and_limits(self):
        for rate in RATES:
            for name, target in (MUSIC_PRESETS | STRESS).items():
                with self.subTest(rate=rate, curve=name):
                    stages, preamp = design(target, rate)
                    self.assertIsInstance(stages, tuple)
                    self.assertIsInstance(preamp, float)
                    self.assertLessEqual(max(map(abs, stages)), 6.0)
                    self.assertLessEqual(preamp, 0.0)
                    peak = measured_peak(stages, rate)
                    self.assertLessEqual(peak + preamp, 1e-8)
                    self.assertGreater(peak + preamp, -0.06)

    def test_peak_between_slider_frequencies(self):
        for rate in RATES:
            stages, preamp = design(STRESS["全提升"], rate)
            centres = rbj_db(stages, rate, FREQUENCIES)
            np.testing.assert_allclose(centres, 6, atol=0.0001)
            self.assertGreater(measured_peak(stages, rate), 6.02)
            self.assertLess(preamp, -6.02)

    def test_saturated_targets(self):
        for rate in RATES:
            for name, limit in (("交替", 2.1), ("单段反向", 2.63)):
                target = STRESS[name]
                stages, _ = design(target, rate)
                error = rbj_db(stages, rate, FREQUENCIES) - target
                self.assertLess(np.abs(error).max(), limit)
            self.assertEqual(design([20, -20] * 5, rate), design(STRESS["交替"], rate))

    def test_invalid_inputs(self):
        for gains in (FLAT[:-1], FLAT + (0,), [FLAT], [np.nan] * 10, [np.inf] * 10):
            with self.assertRaises(ValueError):
                design(gains)
        for rate in (0, 32000, np.nan, np.inf):
            with self.assertRaises(ValueError):
                design(FLAT, rate)


def report():
    """另行复算拟合误差、极值组合和滑杆调节耗时，避免计时影响单元测试。"""
    rng = np.random.default_rng(502)
    print("采样率 曲线 未补偿中心误差 补偿后中心误差 中点偏差 峰值 前级 前级后峰值 (dB)")
    for rate in RATES:
        for name, target in (MUSIC_PRESETS | STRESS).items():
            stages, pre = design(target, rate)
            raw = np.abs(rbj_db(target, rate, FREQUENCIES) - target).max()
            fit = np.abs(rbj_db(stages, rate, FREQUENCIES) - target).max()
            mid = midpoint_error(target, stages, rate)
            peak = measured_peak(stages, rate)
            print(rate, name, f"{raw:.5f} {fit:.9f} {mid:.5f} {peak:.5f} {pre:.5f} {peak+pre:.5f}")
            if name == "ASMR助眠":
                for (lo, hi), (min_db, max_db) in zip(ASMR_BANDS, asmr_ranges(stages, rate)):
                    print(rate, f"{lo}–{hi} Hz  {min_db:.5f} 至 {max_db:.5f} dB")

        worst = 0.0
        for target in product((-6.0, 6.0), repeat=len(FREQUENCIES)):
            stages, _ = design(target, rate)
            error = np.abs(rbj_db(stages, rate, FREQUENCIES) - target).max()
            worst = max(worst, error)
        print(rate, f"±6 dB 的 1024 种组合中最大中心误差 {worst:.6f} dB")
        durations = []
        for target in rng.uniform(-6, 6, (500, 10)):
            start = time.perf_counter_ns()
            design(target, rate)
            durations.append((time.perf_counter_ns() - start) / 1e6)
        print(rate, "500 次耗时 P50 / P95 / 最大值 (ms)", np.percentile(durations, [50, 95, 100]))


if __name__ == "__main__":
    if sys.argv[1:] == ["--report"]:
        report()
    else:
        unittest.main()
