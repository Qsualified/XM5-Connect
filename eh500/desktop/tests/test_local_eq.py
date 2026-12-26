"""Offline, silent tests for the EH500 local EQ engine.

Run from the workspace root with ``python -B -m unittest desktop.tests.test_local_eq``.
No test opens an audio device; player tests replace Qt audio classes with in-memory fakes.
"""

from __future__ import annotations

import io
import math
import queue
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
from PySide6.QtCore import QCoreApplication, QEventLoop, QObject
from PySide6.QtMultimedia import QAudio, QAudioFormat
from scipy.signal import freqz

DESKTOP = Path(__file__).resolve().parents[1]
if str(DESKTOP) not in sys.path:
    sys.path.insert(0, str(DESKTOP))

import local_eq
from local_eq import FREQUENCIES, Eq10, LocalEqPlayer

_APP = None


def _application():
    global _APP
    _APP = QCoreApplication.instance() or QCoreApplication([])
    return _APP


def _reference_response(sample_rate, gains, frequencies):
    """Independent RBJ cookbook + scipy.signal.freqz reference."""
    angular = 2.0 * np.pi * np.asarray(frequencies, dtype=np.float64) / sample_rate
    response = np.ones(np.shape(angular), dtype=np.complex128)
    for frequency, gain in zip(FREQUENCIES, gains):
        if gain == 0.0:
            continue
        a = 10.0 ** (gain / 40.0)
        w0 = 2.0 * math.pi * frequency / sample_rate
        alpha = math.sin(w0) / (2.0 * math.sqrt(2.0))
        cosine = math.cos(w0)
        b = [1.0 + alpha * a, -2.0 * cosine, 1.0 - alpha * a]
        denominator = [1.0 + alpha / a, -2.0 * cosine, 1.0 - alpha / a]
        _, band = freqz(b, denominator, worN=angular)
        response *= band
    return response


class _FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def disconnect(self, slot):
        for index, existing in enumerate(self.slots):
            if existing == slot:
                del self.slots[index]
                return
        raise RuntimeError("slot is not connected")

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


class _FakeAudioDevice:
    def __init__(self, description, key, sample_rate=48000, is_null=False):
        self._description = description
        self.key = key
        self._sample_rate = sample_rate
        self.supported = {sample_rate}
        self.refuse_open = set()
        self._is_null = is_null

    def description(self):
        return self._description

    def id(self):
        return self.key

    def isNull(self):
        return self._is_null

    def preferredFormat(self):
        return SimpleNamespace(sampleRate=lambda: self._sample_rate)

    def isFormatSupported(self, fmt):
        return (fmt.channelCount() == 2 and fmt.sampleFormat() == QAudioFormat.SampleFormat.Int16
                and fmt.sampleRate() in self.supported)


class _FakeOutputIO:
    def __init__(self, sink):
        self._sink = sink

    def write(self, data):
        sink = self._sink
        if sink._state not in (QAudio.State.ActiveState, QAudio.State.IdleState):
            return 0
        free = sink.bytesFree()
        if free <= 0:
            return 0
        payload = bytes(data[:free])
        if not payload:
            return 0
        sink._buffer.extend(payload)
        sink.written.extend(payload)
        sink.write_calls += 1
        if sink._state == QAudio.State.IdleState:
            sink._state = QAudio.State.ActiveState
            sink.stateChanged.emit(QAudio.State.ActiveState)
        return len(payload)


class FakeQAudioSink:
    """In-memory FIFO that mimics the push-mode surface used by LocalEqPlayer."""

    instances = []
    fail_start = False

    def __init__(self, device, audio_format, parent=None):
        self.device = device
        self.format = audio_format
        self.parent = parent
        self.stateChanged = _FakeSignal()
        self._state = QAudio.State.StoppedState
        self._error = QAudio.Error.NoError
        self._capacity = 0
        self._buffer = bytearray()
        self.written = bytearray()
        self.write_calls = 0
        self._volume = 1.0
        self.volume_calls = []
        self.started = False
        self.stop_calls = 0
        self.resume_calls = 0
        self.deleted = False
        self._io = _FakeOutputIO(self)
        FakeQAudioSink.instances.append(self)

    @classmethod
    def reset(cls):
        cls.instances = []
        cls.fail_start = False

    @classmethod
    def drain_all(cls, max_bytes=16384):
        for sink in list(cls.instances):
            sink.drain(max_bytes)

    def setBufferSize(self, size):
        self._capacity = int(size)

    def bufferSize(self):
        return self._capacity

    def bytesFree(self):
        return max(0, self._capacity - len(self._buffer))

    def setVolume(self, volume):
        self._volume = float(volume)
        self.volume_calls.append(float(volume))

    def volume(self):
        return self._volume

    def error(self):
        return self._error

    def state(self):
        return self._state

    def start(self):
        if FakeQAudioSink.fail_start or self.format.sampleRate() in self.device.refuse_open:
            self._error = QAudio.Error.OpenError
            return None
        self.started = True
        self._state = QAudio.State.IdleState
        return self._io

    def stop(self):
        self.stop_calls += 1
        already = self._state == QAudio.State.StoppedState
        self._state = QAudio.State.StoppedState
        self._buffer.clear()
        if not already:
            self.stateChanged.emit(QAudio.State.StoppedState)

    def suspend(self):
        if self._state in (QAudio.State.ActiveState, QAudio.State.IdleState):
            self._state = QAudio.State.SuspendedState
            self.stateChanged.emit(QAudio.State.SuspendedState)

    def resume(self):
        if self._state == QAudio.State.SuspendedState:
            self.resume_calls += 1
            self._state = QAudio.State.ActiveState if self._buffer else QAudio.State.IdleState
            self.stateChanged.emit(self._state)

    def drain(self, max_bytes):
        if self._state != QAudio.State.ActiveState or not self._buffer:
            return 0
        taken = min(len(self._buffer), max_bytes)
        del self._buffer[:taken]
        if not self._buffer:
            self._state = QAudio.State.IdleState
            self.stateChanged.emit(QAudio.State.IdleState)
        return taken

    def setParent(self, parent):
        self.parent = parent

    def deleteLater(self):
        self.deleted = True


class FakeMediaDevices:
    outputs = []
    default = None
    instances = []

    def __init__(self, parent=None):
        self.parent = parent
        self.deleted = False
        self.audioOutputsChanged = _FakeSignal()
        FakeMediaDevices.instances.append(self)

    @classmethod
    def reset(cls):
        cls.outputs = []
        cls.default = None
        cls.instances = []

    @classmethod
    def set_outputs(cls, outputs, default=None):
        cls.outputs = list(outputs)
        cls.default = default

    @classmethod
    def audioOutputs(cls):
        return list(cls.outputs)

    @classmethod
    def defaultAudioOutput(cls):
        return cls.default

    @classmethod
    def unplug_eh500(cls):
        cls.outputs = [device for device in cls.outputs if "eh500" not in device.key.decode().casefold()]
        if cls.default is not None and "eh500" in cls.default.key.decode().casefold():
            cls.default = next(iter(cls.outputs), None)
        for instance in list(cls.instances):
            if not instance.deleted:
                instance.audioOutputsChanged.emit()

    def setParent(self, parent):
        self.parent = parent

    def deleteLater(self):
        self.deleted = True


def _synthetic_audio(suffix, seconds=0.25, sample_rate=48000, amplitude=0.08, channels=2):
    codecs = {
        "wav": ("wav", "pcm_s16le"),
        "flac": ("flac", "flac"),
        "mp3": ("mp3", "libmp3lame"),
        "m4a": ("ipod", "aac"),
    }
    container_format, codec = codecs[suffix]
    count = int(round(seconds * sample_rate))
    timeline = np.arange(count, dtype=np.float64) / sample_rate
    left = amplitude * np.sin(2.0 * np.pi * 440.0 * timeline)
    right = 0.75 * amplitude * np.sin(2.0 * np.pi * 660.0 * timeline)
    if channels == 1:
        planar = np.ascontiguousarray(left[None, :].astype(np.float32))
        layout = "mono"
    else:
        planar = np.ascontiguousarray(np.stack([left, right]).astype(np.float32))
        layout = "stereo"
    buffer = io.BytesIO()
    try:
        with av.open(buffer, "w", format=container_format) as output:
            stream = output.add_stream(codec, rate=sample_rate)
            stream.layout = layout
            frame = av.AudioFrame.from_ndarray(planar, format="fltp", layout=layout)
            frame.sample_rate = sample_rate
            frame.pts = None
            for packet in stream.encode(frame):
                output.mux(packet)
            for packet in stream.encode(None):
                output.mux(packet)
        return buffer.getvalue()
    finally:
        buffer.close()


class TestEq10(unittest.TestCase):
    def test_frequency_constants_and_flat_is_bit_exact(self):
        self.assertEqual(FREQUENCIES, (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000))
        rng = np.random.default_rng(7)
        samples = rng.uniform(-0.6, 0.6, (2048, 2))
        original = samples.copy()
        equalizer = Eq10(48000)
        filtered = equalizer.process(samples)
        self.assertEqual(filtered.dtype, np.float64)
        np.testing.assert_array_equal(filtered, samples)
        np.testing.assert_array_equal(samples, original)
        self.assertFalse(np.shares_memory(filtered, samples))
        self.assertTrue(equalizer.is_passthrough)
        np.testing.assert_array_equal(equalizer.frequency_response([62, 1000, 16000]), np.ones(3, dtype=np.complex128))
        np.testing.assert_array_equal(equalizer.process(samples[:, 0]), samples[:, 0])

    def test_every_band_has_decimal_gain_at_its_center_frequency(self):
        for index, frequency in enumerate(FREQUENCIES):
            for gain in (5.75, -3.25):
                gains = [0.0] * 10
                gains[index] = gain
                equalizer = Eq10(48000, gains)
                measured = abs(equalizer.frequency_response(frequency))
                expected = 10.0 ** (gain / 20.0)
                self.assertAlmostEqual(measured, expected, delta=expected * 1e-11)
                self.assertAlmostEqual(20.0 * math.log10(measured), gain, places=9)

    def test_response_curve_matches_independent_freqz_reference(self):
        gains = [5.5, -6.0, 3.125, -2.5, 6.0, -4.75, 1.5, -0.25, 4.0, -5.25]
        for rate in (44100, 48000):
            equalizer = Eq10(rate, gains)
            frequencies = np.linspace(20.0, 18000.0, 180)
            actual = equalizer.frequency_response(frequencies)
            expected = _reference_response(rate, gains, frequencies)
            np.testing.assert_allclose(actual, expected, rtol=1e-10, atol=1e-11)

    def test_sine_rms_gain_in_time_domain_for_all_bands(self):
        rate = 48000
        for index, frequency in enumerate(FREQUENCIES):
            gain = 4.5 if index % 2 == 0 else -4.5
            gains = [0.0] * 10
            gains[index] = gain
            measure_seconds = max(0.20, 16.0 / frequency)
            settle_seconds = 0.35
            count = int(round((settle_seconds + measure_seconds) * rate))
            start = int(round(settle_seconds * rate))
            timeline = np.arange(count, dtype=np.float64) / rate
            mono = 0.1 * np.sin(2.0 * np.pi * frequency * timeline + 0.2)
            stereo = np.stack([mono, -0.5 * mono], axis=1)
            filtered = Eq10(rate, gains).process(stereo)
            for channel in range(2):
                rms_in = math.sqrt(float(np.mean(stereo[start:, channel] ** 2)))
                rms_out = math.sqrt(float(np.mean(filtered[start:, channel] ** 2)))
                measured_db = 20.0 * math.log10(rms_out / rms_in)
                self.assertAlmostEqual(measured_db, gain, delta=0.02, msg=f"{frequency} Hz channel {channel}")

    def test_reset_clears_history_but_preserves_gains(self):
        rate = 48000
        gains = [5.0, -5.0, 4.0, -4.0, 3.0, -3.0, 2.0, -2.0, 1.0, -1.0]
        rng = np.random.default_rng(42)
        warmup = rng.normal(0.0, 0.25, (rate // 2, 2))
        probe = rng.normal(0.0, 0.05, (5000, 2))
        equalizer = Eq10(rate, gains)
        first = equalizer.process(warmup)
        self.assertGreater(float(np.max(np.abs(first[-256:]))), 0.05)
        equalizer.reset()
        self.assertEqual(equalizer.gains, tuple(gains))
        after_reset = equalizer.process(probe)
        fresh = Eq10(rate, gains).process(probe)
        np.testing.assert_allclose(after_reset, fresh, rtol=1e-12, atol=1e-13)

    def test_streaming_chunks_match_whole_signal(self):
        rate = 48000
        gains = [3.25, -2.5, 0.0, 1.75, -4.0, 2.0, 0.5, -1.25, 6.0, -6.0]
        rng = np.random.default_rng(9)
        samples = rng.uniform(-0.3, 0.3, (6000, 2))
        whole = Eq10(rate, gains).process(samples)
        chunks = [0, 1, 2, 7, 64, 513, 1024, 3, 2048, 11]
        for signal, expected in ((samples, whole), (samples[:, 1], whole[:, 1])):
            streamed = Eq10(rate, gains)
            pieces = []
            cursor = 0
            serial = 0
            while cursor < signal.shape[0]:
                size = chunks[serial % len(chunks)]
                serial += 1
                pieces.append(streamed.process(signal[cursor:cursor + size]))
                cursor += size
            actual = np.concatenate(pieces, axis=0)
            np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)
            self.assertEqual(actual.shape, expected.shape)

    def test_live_gain_update_crossfades_and_reaches_target(self):
        rate = 48000
        count = rate // 5
        timeline = np.arange(count, dtype=np.float64) / rate
        tone = 0.05 * np.sin(2.0 * np.pi * 1000.0 * timeline)
        samples = np.stack([tone, tone], axis=1)
        gains = [0.0] * 10
        gains[FREQUENCIES.index(1000)] = 6.0
        equalizer = Eq10(rate, gains)
        boosted = equalizer.process(samples[:rate // 20])
        self.assertGreater(float(np.max(np.abs(boosted))), 0.08)
        equalizer.set_gains([0.0] * 10)
        blended = equalizer.process(samples[rate // 20:rate // 20 + 1024])
        jump = float(np.max(np.abs(blended[0] - boosted[-1])))
        self.assertLess(jump, 0.02)
        tail = equalizer.process(samples[rate // 20 + 1024:rate // 10])
        np.testing.assert_array_equal(tail, samples[rate // 20 + 1024:rate // 10])
        self.assertTrue(equalizer.is_passthrough)
        self.assertEqual(equalizer.gains, (0.0,) * 10)
        equalizer.reset()
        equalizer.set_gains(gains)
        steady = equalizer.process(samples)[-rate // 20:]
        measured_db = 20.0 * math.log10(float(np.std(steady[:, 1])) / float(np.std(samples[-rate // 20:, 1])))
        self.assertAlmostEqual(measured_db, 6.0, delta=0.03)

    def test_invalid_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            Eq10(32000)
        equalizer = Eq10(48000, [0.0] * 10)
        for bad in ([0.0] * 9, [0.0] * 11, [6.01] + [0.0] * 9, [-6.01] + [0.0] * 9, [math.nan] + [0.0] * 9):
            with self.assertRaises(ValueError):
                equalizer.set_gains(bad)
        with self.assertRaises(TypeError):
            equalizer.set_gains(["loud"] + [0.0] * 9)
        self.assertEqual(equalizer.gains, (0.0,) * 10)
        with self.assertRaises(ValueError):
            equalizer.process(np.zeros((8, 2, 1)))


class _AudioFakeFixture(unittest.TestCase):
    def setUp(self):
        _application()
        self._real_sink = local_eq.QAudioSink
        self._real_devices = local_eq.QMediaDevices
        FakeQAudioSink.reset()
        FakeMediaDevices.reset()
        local_eq.QAudioSink = FakeQAudioSink
        local_eq.QMediaDevices = FakeMediaDevices

    def tearDown(self):
        local_eq.QAudioSink = self._real_sink
        local_eq.QMediaDevices = self._real_devices
        FakeQAudioSink.reset()
        FakeMediaDevices.reset()

    def _player(self):
        player = LocalEqPlayer()
        self.addCleanup(player.close)
        return player

    def _signals(self, player):
        log = SimpleNamespace(states=[], positions=[], errors=[])
        player.stateChanged.connect(log.states.append)
        player.positionChanged.connect(lambda position, duration: log.positions.append((position, duration)))
        player.error.connect(log.errors.append)
        return log

    def _fixture(self, suffix="wav", seconds=0.25, sample_rate=48000, amplitude=0.08, channels=2):
        folder = Path(__file__).resolve().parent
        path = folder / f"_local_eq_tmp_{uuid.uuid4().hex}.{suffix}"
        path.write_bytes(_synthetic_audio(suffix, seconds, sample_rate, amplitude, channels))
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return path

    def _wait(self, predicate, timeout=4.0, drain=False):
        app = _application()
        deadline = time.monotonic() + timeout
        while True:
            if drain:
                FakeQAudioSink.drain_all()
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
            if predicate():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.003)

    def _spin(self, seconds):
        app = _application()
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
            time.sleep(0.002)


class TestPlayerApi(_AudioFakeFixture):
    def test_constructor_defaults_and_atomic_validation(self):
        player = self._player()
        self.assertIsInstance(player, QObject)
        self.assertEqual(player.state, "empty")
        self.assertEqual(player.volume, 0.25)
        self.assertEqual(player.gains, (0.0,) * 10)
        self.assertEqual(player.duration, 0.0)
        self.assertEqual(player.position, 0.0)
        self.assertIsNone(player.path)
        wanted = [6, -6, 2.25, -2.25, 0.0, 0.125, -0.125, 4.75, -4.75, 1.5]
        player.set_gains(wanted)
        self.assertEqual(player.gains, tuple(float(value) for value in wanted))
        for bad in ([0.0] * 9, [0.0] * 11, [6.001] + [0.0] * 9, [-6.001] + [0.0] * 9, [math.inf] + [0.0] * 9, [math.nan] + [0.0] * 9):
            with self.assertRaises(ValueError):
                player.set_gains(bad)
            self.assertEqual(player.gains, tuple(float(value) for value in wanted))
        for bad in (None, 1.0, True, ["x"] + [0.0] * 9):
            with self.assertRaises(TypeError):
                player.set_gains(bad)
            self.assertEqual(player.gains, tuple(float(value) for value in wanted))
        player.set_volume(0.0)
        player.set_volume(1.0)
        player.set_volume(0.625)
        self.assertEqual(player.volume, 0.625)
        for bad in (-0.01, 1.01, math.nan, math.inf):
            with self.assertRaises(ValueError):
                player.set_volume(bad)
        with self.assertRaises(TypeError):
            player.set_volume(True)
        self.assertEqual(player.volume, 0.625)
        with self.assertRaises(ValueError):
            player.seek(math.nan)
        self.assertEqual(FakeQAudioSink.instances, [])
        self.assertEqual(FakeMediaDevices.instances, [])

    def test_load_is_lazy_and_bad_file_reports_error(self):
        path = self._fixture("wav", seconds=0.25)
        player = self._player()
        log = self._signals(player)
        self.assertTrue(player.load(str(path)))
        self.assertEqual(player.state, "ready")
        self.assertEqual(player.position, 0.0)
        self.assertAlmostEqual(player.duration, 0.25, delta=0.01)
        self.assertEqual(log.states, ["ready"])
        self.assertEqual(len(log.positions), 1)
        self.assertEqual(log.positions[0][0], 0.0)
        self.assertEqual(FakeQAudioSink.instances, [])
        self.assertEqual(FakeMediaDevices.instances, [])
        missing = path.with_name(f"_missing_{uuid.uuid4().hex}.wav")
        self.assertFalse(player.load(str(missing)))
        self.assertEqual(player.state, "empty")
        self.assertEqual(len(log.errors), 1)
        self.assertIn("无法加载", log.errors[0])
        self.assertEqual(FakeQAudioSink.instances, [])
        broken = path.with_name(f"_broken_{uuid.uuid4().hex}.mp3")
        broken.write_bytes(b"not a real audio stream")
        self.addCleanup(lambda: broken.unlink(missing_ok=True))
        self.assertFalse(player.load(str(broken)))
        self.assertEqual(player.state, "empty")
        self.assertEqual(len(log.errors), 2)
        self.assertEqual(FakeQAudioSink.instances, [])

    def test_missing_eh500_never_falls_back_to_default_speakers(self):
        path = self._fixture("wav", seconds=0.25)
        speakers = _FakeAudioDevice("扬声器 (Realtek(R) Audio)", b"speakers")
        FakeMediaDevices.set_outputs([speakers], default=speakers)
        player = self._player()
        log = self._signals(player)
        self.assertTrue(player.load(str(path)))
        player.play()
        self.assertEqual(player.state, "stopped")
        self.assertEqual(player.position, 0.0)
        self.assertEqual(len(log.errors), 1)
        self.assertIn("EH500", log.errors[0])
        self.assertEqual(FakeQAudioSink.instances, [])
        self.assertEqual(log.states, ["ready", "stopped"])
        self.assertEqual(player._worker, None)

    def test_sink_open_failure_stops_without_retrying_another_device(self):
        path = self._fixture("wav", seconds=0.25)
        eh500 = _FakeAudioDevice("耳机 (SIMGOT EH500)", b"eh500-stereo")
        speakers = _FakeAudioDevice("扬声器 (Realtek(R) Audio)", b"speakers")
        FakeMediaDevices.set_outputs([speakers, eh500], default=speakers)
        FakeQAudioSink.fail_start = True
        player = self._player()
        log = self._signals(player)
        self.assertTrue(player.load(str(path)))
        player.play()
        self.assertEqual(player.state, "stopped")
        self.assertEqual(len(log.errors), 1)
        self.assertIn("无法启动 EH500", log.errors[0])
        self.assertEqual(len(FakeQAudioSink.instances), 1)
        self.assertTrue(FakeQAudioSink.instances[0].deleted)
        self.assertGreaterEqual(FakeQAudioSink.instances[0].stop_calls, 1)
        self.assertIsNone(player._worker)

    def test_play_pause_resume_seek_stop_with_mocked_eh500(self):
        path = self._fixture("wav", seconds=1.0)
        eh500 = _FakeAudioDevice("耳机 (SIMGOT EH500)", b"eh500-stereo")
        speakers = _FakeAudioDevice("扬声器 (Realtek(R) Audio)", b"speakers")
        FakeMediaDevices.set_outputs([speakers, eh500], default=speakers)
        player = self._player()
        log = self._signals(player)
        self.assertTrue(player.load(str(path)))
        player.play()
        self.assertTrue(self._wait(lambda: len(FakeQAudioSink.instances) == 1 and len(FakeQAudioSink.instances[0]._buffer) > 0))
        first = FakeQAudioSink.instances[0]
        self.assertEqual(player.state, "playing")
        self.assertEqual(first.device.key, b"eh500-stereo")
        self.assertEqual(first.format.sampleRate(), 48000)
        self.assertEqual(first.format.channelCount(), 2)
        self.assertEqual(first.format.sampleFormat(), QAudioFormat.SampleFormat.Int16)
        self.assertEqual(first.volume(), 0.25)
        self.assertEqual(first.volume_calls[0], 0.25)
        self.assertEqual(log.errors, [])
        player.pause()
        self.assertEqual(player.state, "paused")
        self.assertEqual(first.state(), QAudio.State.SuspendedState)
        paused_at = player.position
        self.assertGreater(paused_at, 0.0)
        buffered = len(first.written)
        self._spin(0.07)
        self.assertEqual(player.position, paused_at)
        self.assertEqual(len(first.written), buffered)
        player.set_volume(0.6)
        self.assertEqual(player.volume, 0.6)
        self.assertEqual(first.volume(), 0.6)
        player.play()
        self.assertEqual(player.state, "playing")
        self.assertEqual(first.resume_calls, 1)
        self._spin(0.06)
        self.assertGreater(player.position, paused_at)
        player.pause()
        self.assertEqual(player.state, "paused")
        player.seek(0.25)
        self.assertEqual(player.state, "paused")
        self.assertAlmostEqual(player.position, 0.25, places=3)
        self.assertTrue(first.deleted)
        self.assertGreaterEqual(first.stop_calls, 1)
        player.play()
        self.assertTrue(self._wait(lambda: len(FakeQAudioSink.instances) == 2 and len(FakeQAudioSink.instances[1]._buffer) > 0))
        second = FakeQAudioSink.instances[1]
        self.assertEqual(player.state, "playing")
        self.assertEqual(second.device.key, b"eh500-stereo")
        self.assertEqual(second.volume(), 0.6)
        self.assertGreaterEqual(player.position, 0.25)
        player.stop()
        self.assertEqual(player.state, "stopped")
        self.assertEqual(player.position, 0.0)
        self.assertEqual(player.duration, 1.0)
        self.assertTrue(second.deleted)
        self.assertEqual(second.state(), QAudio.State.StoppedState)
        self.assertEqual(log.errors, [])
        self.assertEqual(log.states, ["ready", "playing", "paused", "playing", "paused", "playing", "stopped"])
        for sink in (first, second):
            self.assertEqual(len(sink.written) % 4, 0)
            self.assertTrue(any(sink.written))

    def test_natural_end_then_replay_starts_from_beginning(self):
        path = self._fixture("wav", seconds=0.25)
        eh500 = _FakeAudioDevice("耳机 (SIMGOT EH500)", b"eh500-stereo")
        FakeMediaDevices.set_outputs([eh500], default=eh500)
        player = self._player()
        log = self._signals(player)
        self.assertTrue(player.load(str(path)))
        duration = player.duration
        player.play()
        self.assertTrue(self._wait(lambda: player.state == "ended", timeout=5.0, drain=True))
        self.assertEqual(len(FakeQAudioSink.instances), 1)
        first = FakeQAudioSink.instances[0]
        self.assertEqual(player.position, duration)
        self.assertEqual(log.states, ["ready", "playing", "ended"])
        self.assertAlmostEqual(log.positions[-1][0], duration, places=6)
        self.assertEqual(log.positions[-1][1], duration)
        self.assertEqual(len(first.written) % 4, 0)
        self.assertGreater(len(first.written), 0)
        self.assertTrue(first.deleted)
        self.assertEqual(first.state(), QAudio.State.StoppedState)
        self.assertEqual(log.errors, [])
        player.play()
        self.assertEqual(player.state, "playing")
        self.assertEqual(len(FakeQAudioSink.instances), 2)
        self.assertLess(player.position, 0.1)
        player.stop()
        self.assertEqual(player.state, "stopped")
        self.assertEqual(log.errors, [])

    def test_unplugging_eh500_during_playback_stops_with_error(self):
        path = self._fixture("wav", seconds=1.0)
        eh500 = _FakeAudioDevice("耳机 (SIMGOT EH500)", b"eh500-stereo")
        speakers = _FakeAudioDevice("扬声器 (Realtek(R) Audio)", b"speakers")
        FakeMediaDevices.set_outputs([eh500, speakers], default=eh500)
        player = self._player()
        log = self._signals(player)
        self.assertTrue(player.load(str(path)))
        player.play()
        self.assertTrue(self._wait(lambda: len(FakeQAudioSink.instances) == 1 and len(FakeQAudioSink.instances[0]._buffer) > 0))
        first = FakeQAudioSink.instances[0]
        FakeMediaDevices.unplug_eh500()
        self.assertEqual(player.state, "stopped")
        self.assertEqual(player.position, 0.0)
        self.assertEqual(len(log.errors), 1)
        self.assertIn("EH500", log.errors[0])
        self.assertTrue(first.deleted)
        self.assertEqual(len(FakeQAudioSink.instances), 1)
        self.assertEqual(FakeQAudioSink.instances[0].device.key, b"eh500-stereo")

    def test_positive_gain_guard_prevents_pcm_wrap(self):
        path = self._fixture("wav", seconds=0.20, amplitude=0.98)
        eh500 = _FakeAudioDevice("耳机 (SIMGOT EH500)", b"eh500-stereo")
        FakeMediaDevices.set_outputs([eh500], default=eh500)
        player = self._player()
        log = self._signals(player)
        self.assertTrue(player.load(str(path)))
        player.set_gains([6.0] * 10)
        player.play()
        self.assertTrue(self._wait(lambda: player.state == "ended", timeout=5.0, drain=True))
        self.assertEqual(log.errors, [])
        sink = FakeQAudioSink.instances[0]
        samples = np.frombuffer(bytes(sink.written), dtype="<i2").astype(np.int32)
        self.assertGreater(samples.size, 1000)
        self.assertEqual(samples.size % 2, 0)
        self.assertLessEqual(int(samples.max()), 32767)
        self.assertGreaterEqual(int(samples.min()), -32767)
        self.assertLessEqual(int(np.max(np.abs(samples))), round(32767*10**(-1/20)))
        self.assertGreater(int(np.max(np.abs(samples))), 22000)

    def test_automatic_source_rate_and_48k_baseline_across_tracks(self):
        output = _FakeAudioDevice("耳机 (SIMGOT EH500)", b"stereo")
        output.supported.update((32000, 44100, 96000, 192000))
        FakeMediaDevices.set_outputs([output], default=output)
        player = self._player()
        log = self._signals(player)
        for source, auto, expected in ((44100, True, 44100), (48000, True, 48000),
                (96000, True, 96000), (192000, True, 192000), (32000, True, 48000),
                (88200, True, 48000), (44100, False, 48000)):
            with self.subTest(source=source, auto=auto):
                player.auto_rate = auto
                path = self._fixture(seconds=.12, sample_rate=source)
                self.assertTrue(player.load(str(path)))
                self.assertEqual(player.source_rate, source)
                player.play()
                self.assertEqual(player.sample_rate, expected)
                self.assertTrue(self._wait(lambda: player.state == "ended", drain=True))
                sink = FakeQAudioSink.instances[-1]
                self.assertEqual(sink.format.sampleRate(), expected)
                self.assertAlmostEqual(len(sink.written) // 4, .12 * expected, delta=4)
                self.assertEqual(log.errors, [])
        self.assertFalse(player.load(""))
        self.assertEqual(player.source_rate, 0)

    def test_auto_rate_never_falls_back_to_headset_microphone_or_speakers(self):
        handsfree = _FakeAudioDevice("SIMGOT EH500 Hands-Free", b"handsfree")
        other = _FakeAudioDevice("Speakers", b"speakers")
        FakeMediaDevices.set_outputs([handsfree, other], default=handsfree)
        player = self._player()
        self.assertTrue(player.load(str(self._fixture())))
        player.play()
        self.assertEqual(FakeQAudioSink.instances, [])
        stereo = _FakeAudioDevice("SIMGOT EH500", b"stereo", 44100)
        FakeMediaDevices.set_outputs([handsfree, stereo, other], default=handsfree)
        player.play()
        self.assertEqual(player.sample_rate, 44100)
        self.assertIs(FakeQAudioSink.instances[0].device, stereo)
        player.close()

    def test_retry_only_rejected_source_rate_on_same_endpoint(self):
        path = self._fixture("wav", sample_rate=96000)
        stereo = _FakeAudioDevice("SIMGOT EH500", b"stereo")
        stereo.supported.add(96000)
        stereo.refuse_open.add(96000)
        FakeMediaDevices.set_outputs([stereo], default=stereo)
        player = self._player()
        self.assertTrue(player.load(str(path)))
        player.play()
        self.assertEqual(player.sample_rate, 48000)
        self.assertTrue(self._wait(lambda: player.state == "ended", drain=True))
        first, second = FakeQAudioSink.instances
        self.assertTrue(first.deleted)
        self.assertIs(first.device, second.device)
        self.assertEqual(len(second.written) // 4, 12000)

    def test_rate_toggle_keeps_current_track_through_seek(self):
        path = self._fixture("wav", seconds=1., sample_rate=44100)
        output = _FakeAudioDevice("SIMGOT EH500", b"stereo")
        output.supported.add(44100)
        FakeMediaDevices.set_outputs([output], default=output)
        player = self._player()
        self.assertTrue(player.load(str(path)))
        player.play()
        player.auto_rate = False
        player.seek(.25)
        self.assertEqual(player.sample_rate, 44100)
        player.stop()
        player.play()
        self.assertEqual(player.sample_rate, 48000)

    def test_44100_mono_flac_resamples_to_stereo_device_rate(self):
        path = self._fixture("flac", seconds=0.25, sample_rate=44100, channels=1)
        eh500 = _FakeAudioDevice("耳机 (SIMGOT EH500)", b"eh500-stereo", sample_rate=48000)
        FakeMediaDevices.set_outputs([eh500], default=eh500)
        player = self._player()
        log = self._signals(player)
        self.assertTrue(player.load(str(path)))
        self.assertAlmostEqual(player.duration, 0.25, delta=0.02)
        player.play()
        self.assertTrue(self._wait(lambda: player.state == "ended", timeout=5.0, drain=True))
        self.assertEqual(log.errors, [])
        sink = FakeQAudioSink.instances[0]
        self.assertEqual(sink.format.sampleRate(), 48000)
        self.assertEqual(sink.format.channelCount(), 2)
        stereo_frames = len(sink.written) // 4
        self.assertAlmostEqual(stereo_frames, 0.25 * 48000, delta=64)
        samples = np.frombuffer(bytes(sink.written), dtype="<i2")
        self.assertGreater(int(np.max(np.abs(samples.astype(np.int32)))), 100)

    def test_worker_observes_gain_changes_between_chunks(self):
        folder = Path(__file__).resolve().parent
        path = folder / f"_local_eq_tmp_{uuid.uuid4().hex}.wav"
        path.write_bytes(_synthetic_audio("wav", seconds=0.32, amplitude=0.08))
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        calls = []

        def gains_for_next_chunk():
            calls.append(1)
            return [-6.0] * 10 if len(calls) <= 2 else [0.0] * 10

        messages = queue.Queue()
        local_eq._decode_worker(str(path), 48000, 0.0, gains_for_next_chunk, messages, threading.Event())
        kinds = []
        pcm = bytearray()
        while True:
            try:
                kind, payload = messages.get_nowait()
            except queue.Empty:
                break
            kinds.append(kind)
            if kind == "pcm":
                pcm.extend(payload)
        self.assertEqual(kinds[-1], "eof")
        self.assertEqual(kinds.count("error"), 0)
        samples = np.frombuffer(bytes(pcm), dtype="<i2").astype(np.float64).reshape(-1, 2) / 32767.0
        chunks = [samples[offset:offset + 1024] for offset in range(0, len(samples), 1024)]
        self.assertGreaterEqual(len(chunks), 5)
        self.assertEqual(len(calls), len(chunks))
        reduced_rms = float(np.sqrt(np.mean(chunks[1] ** 2)))
        flat_rms = float(np.sqrt(np.mean(chunks[-1] ** 2)))
        self.assertLess(reduced_rms, flat_rms * .72)

    def test_all_supported_formats_stream_to_mocked_output_and_close(self):
        eh500 = _FakeAudioDevice("耳机 (SIMGOT EH500)", b"eh500-stereo")
        FakeMediaDevices.set_outputs([eh500], default=eh500)
        for suffix in ("wav", "flac", "mp3", "m4a"):
            with self.subTest(suffix=suffix):
                FakeQAudioSink.reset()
                path = self._fixture(suffix, seconds=0.25)
                player = self._player()
                log = self._signals(player)
                self.assertTrue(player.load(str(path)))
                self.assertEqual(player.state, "ready")
                self.assertGreater(player.duration, 0.1)
                player.play()
                self.assertTrue(self._wait(lambda: player.state == "ended", timeout=5.0, drain=True))
                self.assertEqual(log.errors, [])
                self.assertEqual(len(FakeQAudioSink.instances), 1)
                sink = FakeQAudioSink.instances[0]
                self.assertGreater(len(sink.written), 1000)
                self.assertEqual(len(sink.written) % 4, 0)
                samples = np.frombuffer(bytes(sink.written), dtype="<i2")
                self.assertGreater(int(np.max(np.abs(samples.astype(np.int32)))), 100)
                self.assertLessEqual(int(np.max(np.abs(samples.astype(np.int32)))), 32767)
                player.close()
                self.assertEqual(player.state, "empty")
                self.assertEqual(player.duration, 0.0)
                self.assertEqual(player.path, None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
