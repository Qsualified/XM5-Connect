"""Local ten-band EQ player for the SIMGOT EH500.

``Eq10`` is a pure NumPy/SciPy array processor for offline tests.  ``LocalEqPlayer``
keeps decoding/filtering on a background thread and writes PCM only to an output
whose description contains ``EH500``; the system default output is never a fallback.
"""

from __future__ import annotations

import math
import os
import queue
import threading
import time

import av
import numpy as np
from PySide6.QtCore import QElapsedTimer, QObject, QTimer, Signal
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices
from scipy.signal import sosfilt

from music_tuning import FREQUENCIES, EQ_Q, Parametric, design
from peak_guard import PeakGuard

_MAX_GAIN = 6.0
_GAIN_RAMP_SECONDS = 0.010
_CHUNK_FRAMES = 1024
_QUEUE_CHUNKS = 3
_PUMP_MS = 10
_POSITION_MS = 50
_SINK_BUFFER_SECONDS = 0.20
_BYTES_PER_FRAME = 4  # stereo, signed 16-bit little-endian
BASE_RATE = 48000


def playback_format(output, source_rate: int, auto_rate: bool) -> QAudioFormat:
    """只选择发给 EH500 的应用流格式，Windows 共享输出仍由系统混音。"""
    rates = [BASE_RATE, output.preferredFormat().sampleRate()]
    if auto_rate:
        rates.insert(0, source_rate)
    fmt = QAudioFormat()
    fmt.setChannelCount(2)
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    for rate in dict.fromkeys(rates):
        # 最高频段为 16 kHz，超高采样率文件限制解码和实时处理开销。
        if 2 * max(FREQUENCIES) < rate <= 192000:
            fmt.setSampleRate(rate)
            if output.isFormatSupported(fmt):
                return fmt
    raise ValueError("EH500 当前未提供可用的双声道格式")


def _checked_gains(gains) -> tuple[float, ...] | Parametric:
    if isinstance(gains,Parametric):
        return gains
    try:
        items = list(gains)
    except TypeError as exc:
        raise TypeError("gains 必须是包含 10 个数值的序列") from exc
    if len(items) != len(FREQUENCIES):
        raise ValueError(f"需要 {len(FREQUENCIES)} 段增益，收到 {len(items)} 段")
    values = []
    for index, gain in enumerate(items):
        if isinstance(gain, bool):
            raise TypeError(f"第 {index + 1} 段增益不是数值")
        try:
            value = float(gain)
        except (TypeError, ValueError) as exc:
            raise TypeError(f"第 {index + 1} 段增益不是数值") from exc
        if not math.isfinite(value) or not -_MAX_GAIN <= value <= _MAX_GAIN:
            raise ValueError(f"第 {index + 1} 段增益须在 -6 到 6 dB 之间")
        values.append(value)
    return tuple(values)


def _checked_finite(value, name: str) -> float:
    if isinstance(value, bool):
        raise TypeError(f"{name} 必须是数值")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{name} 必须是数值") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数值")
    return number


def _biquad(sample_rate: float, frequency: float, gain_db: float, q=EQ_Q) -> tuple[np.ndarray, np.ndarray]:
    """RBJ peaking biquad; at f0 its magnitude is exactly 10**(gain_db / 20)."""
    if gain_db == 0.0:
        return np.array([1.0, 0.0, 0.0]), np.array([1.0, 0.0, 0.0])
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * frequency / sample_rate
    alpha = math.sin(w0) / (2.0 * q)
    cosine = math.cos(w0)
    a0 = 1.0 + alpha / a
    return (
        np.array([(1.0 + alpha * a) / a0, -2.0 * cosine / a0, (1.0 - alpha * a) / a0]),
        np.array([1.0, -2.0 * cosine / a0, (1.0 - alpha / a) / a0]),
    )


class _Cascade:
    """Serial peaking cascade with float64 transposed-Direct-Form-II state."""

    def __init__(self, sample_rate: float, gains, compensate):
        self.sample_rate = sample_rate
        self.gains = gains
        if isinstance(gains, Parametric):
            hz, qs = gains.hz, gains.q
            self.stages, preamp = design(gains,sample_rate)
        else:
            hz, qs = FREQUENCIES, (EQ_Q,)*10
            self.stages, preamp = design(gains,sample_rate) if compensate else (gains,0.)
        self.preamp_db = preamp if compensate else 0.
        self.scale = 10. ** (self.preamp_db / 20.)
        self.coefficients = [_biquad(sample_rate,f,g,q) for f,g,q in zip(hz,self.stages,qs)]
        # 一次把所有有效二阶节交给 SciPy。零增益跳过，整条链只乘一次前级。
        self.sos = np.array([np.concatenate((b,a)) for (b,a),g in
                             zip(self.coefficients,self.stages) if g],dtype=np.float64)
        self.passthrough = len(self.sos)==0
        self.states: np.ndarray | None = None

    def reset(self) -> None:
        if self.states is not None:
            self.states.fill(0.0)

    def process(self, samples: np.ndarray) -> np.ndarray:
        if self.passthrough:
            return samples.copy()
        channels = samples.shape[1]
        if self.states is None or self.states.shape[2] != channels:
            self.states=np.zeros((len(self.sos),2,channels),dtype=np.float64)
        output,self.states=sosfilt(self.sos,samples*self.scale,axis=0,zi=self.states)
        return output


class Eq10:
    """Silent ten-band array filter for offline verification.

    Input is float samples shaped ``(frames,)`` or ``(frames, channels)``; output is
    a fresh float64 array of the same shape.  ``reset()`` clears memory without
    changing gains.  Changing gains after processing crossfades for 10 ms.
    """

    def __init__(self, sample_rate: float = 48000, gains=None, *, compensate=False):
        if isinstance(sample_rate, bool):
            raise TypeError("sample_rate 必须是数值")
        try:
            rate = float(sample_rate)
        except (TypeError, ValueError) as exc:
            raise TypeError("sample_rate 必须是数值") from exc
        if not math.isfinite(rate) or rate <= 2.0 * max(FREQUENCIES):
            raise ValueError("sample_rate 必须高于 32000 Hz，才能容纳 16 kHz 频段")
        self.sample_rate = rate
        self._gains = _checked_gains(gains) if gains is not None else (0.0,) * len(FREQUENCIES)
        self.compensate = compensate
        self._active = _Cascade(rate, self._gains, self.compensate)
        self._pending: tuple[_Cascade, int] | None = None
        self._ramp_samples = max(1, int(round(rate * _GAIN_RAMP_SECONDS)))
        self._started = False

    @property
    def gains(self) -> tuple[float, ...] | Parametric:
        return self._gains

    @property
    def is_passthrough(self) -> bool:
        return self._pending is None and self._active.passthrough

    def set_gains(self, gains) -> None:
        target = _checked_gains(gains)
        if target == self._gains:
            return
        self._gains = target
        if not self._started:
            self._active = _Cascade(self.sample_rate, target, self.compensate)
            self._pending = None
            return
        if self._pending is not None:
            # The newer bank already carries its own state; fade from it to the new target.
            self._active = self._pending[0]
            self._pending = None
        if target == self._active.gains:
            return
        self._pending = (_Cascade(self.sample_rate, target, self.compensate), self._ramp_samples)

    def reset(self) -> None:
        """Clear filter memory and discard any gain crossfade in progress."""
        self._active = _Cascade(self.sample_rate, self._gains, self.compensate)
        self._pending = None
        self._started = False

    def process(self, samples) -> np.ndarray:
        array = np.asarray(samples, dtype=np.float64)
        if array.ndim not in (1, 2) or (array.ndim == 2 and array.shape[1] < 1):
            raise ValueError("输入必须是 (frames,) 或 (frames, channels) 数组")
        one_dimensional = array.ndim == 1
        block = array[:, None] if one_dimensional else array
        if block.shape[0] == 0:
            return array.copy()
        self._started = True
        if self._pending is None:
            output = self._active.process(block)
        else:
            new_bank, remaining = self._pending
            old_output = self._active.process(block)
            new_output = new_bank.process(block)
            fading = min(block.shape[0], remaining)
            progress = (self._ramp_samples - remaining + np.arange(fading, dtype=np.float64) + 1.0) / self._ramp_samples
            weight = (0.5 - 0.5 * np.cos(np.pi * np.clip(progress, 0.0, 1.0)))[:, None]
            output = old_output
            output[:fading] = old_output[:fading] * (1.0 - weight) + new_output[:fading] * weight
            output[fading:] = new_output[fading:]
            remaining -= fading
            if remaining <= 0:
                self._active = new_bank
                self._pending = None
            else:
                self._pending = (new_bank, remaining)
        return output[:, 0] if one_dimensional else output

    @property
    def preamp_db(self):
        return (self._pending[0] if self._pending else self._active).preamp_db

    def frequency_response(self, frequencies, *, band=None, preamp=True) -> np.ndarray:
        """直接使用播放链系数。可查看一段或总响应，单段不计公共前级。"""
        freqs = np.asarray(frequencies, dtype=np.float64)
        scalar = freqs.ndim == 0
        freqs = np.atleast_1d(freqs)
        z = np.exp(-2j * np.pi * freqs / self.sample_rate)
        z2 = z * z
        bank = self._pending[0] if self._pending else self._active
        response = np.full(freqs.shape, bank.scale if preamp and band is None else 1., dtype=np.complex128)
        for i,(b,a) in enumerate(bank.coefficients):
            if not bank.stages[i] or (band is not None and i!=band):
                continue
            response *= (b[0] + b[1] * z + b[2] * z2) / (a[0] + a[1] * z + a[2] * z2)
        return response[0] if scalar else response


def _pcm16(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    return np.ascontiguousarray(np.rint(clipped * 32767.0).astype("<i2")).tobytes()


def _frame_to_stereo(frame: av.AudioFrame) -> np.ndarray:
    planar = np.asarray(frame.to_ndarray())
    if planar.ndim != 2 or planar.shape[0] != 2:
        raise ValueError("重采样器未返回双声道浮点音频")
    return np.ascontiguousarray(planar.T, dtype=np.float64)


def _decode_worker(path: str, sample_rate: int, start_seconds: float, gain_getter, out: queue.Queue, cancel: threading.Event) -> None:
    """Decode/resample/equalize in fixed 1024-frame chunks, away from the GUI thread."""
    equalizer = Eq10(sample_rate, compensate=True)
    limiter = PeakGuard(sample_rate)
    start_frame = max(0, int(round(start_seconds * sample_rate)))
    skip = start_frame
    buffered = np.empty((0, 2), dtype=np.float64)
    total_frames = 0

    def send(message) -> bool:
        while not cancel.is_set():
            try:
                out.put(message, timeout=0.05)
                return True
            except queue.Full:
                continue
        return False

    def emit_chunk(block: np.ndarray) -> bool:
        nonlocal buffered
        gains = gain_getter()
        equalizer.set_gains(gains)
        was_flat = equalizer.is_passthrough
        processed = equalizer.process(block)
        processed = limiter.feed(processed, active=not (was_flat and equalizer.is_passthrough))
        if len(processed) and not send(("pcm", _pcm16(processed))):
            return False
        return True

    def accept(block: np.ndarray) -> bool:
        nonlocal skip, buffered, total_frames
        total_frames += block.shape[0]
        if skip:
            if skip >= block.shape[0]:
                skip -= block.shape[0]
                return True
            block = block[skip:]
            skip = 0
        if block.shape[0] == 0:
            return True
        buffered = block if buffered.shape[0] == 0 else np.concatenate((buffered, block), axis=0)
        while buffered.shape[0] >= _CHUNK_FRAMES:
            chunk, buffered = buffered[:_CHUNK_FRAMES], buffered[_CHUNK_FRAMES:]
            if not emit_chunk(chunk):
                return False
        return True

    try:
        with av.open(path, mode="r",options={"protocol_whitelist":"file"}) as container:
            stream = next((item for item in container.streams if item.type == "audio"), None)
            if stream is None:
                raise ValueError("文件中没有音频流")
            resampler = av.AudioResampler(format="fltp", layout="stereo", rate=sample_rate)
            for frame in container.decode(stream):
                if cancel.is_set():
                    return
                for converted in resampler.resample(frame) or ():
                    if cancel.is_set():
                        return
                    if not accept(_frame_to_stereo(converted)):
                        return
            for converted in resampler.resample(None) or ():
                if cancel.is_set():
                    return
                if not accept(_frame_to_stereo(converted)):
                    return
        if cancel.is_set():
            return
        if buffered.shape[0] and not emit_chunk(buffered):
            return
        tail = limiter.flush()
        if len(tail) and not send(("pcm", _pcm16(tail))):
            return
        if not cancel.is_set():
            send(("eof", total_frames))
    except Exception as exc:
        if not cancel.is_set():
            send(("error", f"无法解码音频：{exc}"))


class LocalEqPlayer(QObject):
    """Qt player with explicit EH500-only output and non-blocking streaming decode."""

    stateChanged = Signal(str)
    rateChanged = Signal()
    positionChanged = Signal(float, float)
    error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._state = "empty"
        self._path: str | None = None
        self._duration = 0.0
        self._position = 0.0
        self._position_base = 0.0
        self._decoded_duration = 0.0
        self._gains = (0.0,) * len(FREQUENCIES)
        self._volume = 0.25
        self._sample_rate = BASE_RATE
        self._source_rate = 0
        self.auto_rate = True
        self._timer = QTimer(self)
        self._timer.setInterval(_PUMP_MS)
        self._timer.timeout.connect(self._pump)
        self._clock = QElapsedTimer()
        self._last_position_emit = QElapsedTimer()
        self._media_devices = None
        self._output = None
        self._output_key = None
        self._sink = None
        self._sink_device = None
        self._sink_slot = None
        self._queue: queue.Queue | None = None
        self._cancel: threading.Event | None = None
        self._worker: threading.Thread | None = None
        self._retired_workers: list[threading.Thread] = []
        self._decoder_done = False
        self._pending_pcm = b""
        self.destroyed.connect(self._on_destroyed)

    @property
    def state(self) -> str:
        return self._state

    @property
    def duration(self) -> float:
        return self._duration

    @property
    def position(self) -> float:
        return self._current_position()

    @property
    def volume(self) -> float:
        return self._volume

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def source_rate(self) -> int:
        return self._source_rate

    @property
    def gains(self) -> tuple[float, ...] | Parametric:
        return self._gains

    @property
    def path(self) -> str | None:
        return self._path

    def load(self, path: str):
        """Open a local audio file and enter ready without starting audio output."""
        try:
            local_path = os.fspath(path)
        except TypeError as exc:
            raise TypeError("path 必须是本地文件路径") from exc
        if not isinstance(local_path, str):
            raise TypeError("path 必须是字符串路径")
        self._stop_pipeline()
        self._path = None
        self._source_rate = 0
        self._sample_rate = BASE_RATE
        self._duration = 0.0
        self._position = 0.0
        self._position_base = 0.0
        self._decoded_duration = 0.0
        try:
            if not local_path or not os.path.isfile(local_path):
                raise FileNotFoundError("文件不存在或不是本地文件")
            with av.open(local_path, mode="r",options={"protocol_whitelist":"file"}) as container:
                stream = next((item for item in container.streams if item.type == "audio"), None)
                if stream is None:
                    raise ValueError("文件中没有音频流")
                source_rate = int(stream.codec_context.sample_rate or 0)
                duration = 0.0
                if stream.duration is not None and stream.time_base is not None:
                    duration = float(stream.duration * stream.time_base)
                if duration <= 0.0 and container.duration is not None:
                    duration = float(container.duration / av.time_base)
                if not math.isfinite(duration) or duration < 0.0:
                    duration = 0.0
        except Exception as exc:
            self._position = 0.0
            self._position_base = 0.0
            self._set_state("empty")
            self.positionChanged.emit(0.0, 0.0)
            self.error.emit(f"无法加载音频：{exc}")
            return False
        self._path = os.path.abspath(local_path)
        self._source_rate = source_rate
        self._duration = duration
        self._position = 0.0
        self._position_base = 0.0
        self._set_state("ready")
        self.positionChanged.emit(0.0, float(duration))
        return True

    def play(self) -> None:
        if self._state == "playing":
            return
        if self._state == "empty":
            self.error.emit("没有可播放的音频")
            return
        if self._state == "paused":
            sink = self._sink
            if sink is None or self._sink_device is None:
                self._start_playback(self._position)
                return
            try:
                available = any(
                    not device.isNull() and self._device_key(device) == self._output_key
                    for device in QMediaDevices.audioOutputs()
                )
            except Exception as exc:
                self._fail(f"无法检查 EH500 输出：{exc}")
                return
            if not available:
                self._fail("EH500 音频输出不可用，播放已停止")
                return
            try:
                sink.resume()
            except Exception as exc:
                self._fail(f"无法继续播放：{exc}")
                return
            if self._sink is not sink:
                return
            problem = self._audio_error(sink)
            if problem:
                self._fail(problem)
                return
            self._position_base = self._position
            self._clock.restart()
            self._last_position_emit.restart()
            self._set_state("playing")
            self._timer.start()
            self.positionChanged.emit(float(self._position), float(self._duration))
            return
        start = self._position
        if self._state == "ended" and (self._duration <= 0.0 or start >= self._duration - 1e-9):
            start = 0.0
        self._start_playback(max(0.0, min(start, self._duration) if self._duration > 0.0 else start))

    def pause(self) -> None:
        if self._state != "playing":
            return
        sink = self._sink
        if sink is None or self._sink_device is None:
            self._fail("音频输出不可用，无法暂停")
            return
        position = self._current_position()
        self._position = position
        self._position_base = position
        self._clock.invalidate()
        self._timer.stop()
        try:
            sink.suspend()
        except Exception as exc:
            self._fail(f"无法暂停：{exc}")
            return
        if self._sink is not sink:
            return
        problem = self._audio_error(sink)
        if problem:
            self._fail(problem)
            return
        self._set_state("paused")
        self.positionChanged.emit(float(position), float(self._duration))

    def stop(self) -> None:
        if self._state == "empty":
            return
        self._stop_pipeline()
        self._position = 0.0
        self._position_base = 0.0
        self._decoded_duration = 0.0
        self.positionChanged.emit(0.0, float(self._duration))
        self._set_state("stopped")

    def close(self) -> None:
        was_loaded = self._state != "empty" or self._path is not None
        self._stop_pipeline(join=True)
        devices = self._media_devices
        self._media_devices = None
        self._output = None
        self._output_key = None
        if devices is not None:
            try:
                devices.audioOutputsChanged.disconnect(self._on_outputs_changed)
            except (AttributeError, RuntimeError, TypeError):
                pass
            try:
                devices.setParent(None)
                devices.deleteLater()
            except (AttributeError, RuntimeError):
                pass
        self._path = None
        self._source_rate = 0
        self._sample_rate = BASE_RATE
        self._duration = 0.0
        self._position = 0.0
        self._position_base = 0.0
        self._decoded_duration = 0.0
        if was_loaded:
            self.positionChanged.emit(0.0, 0.0)
        self._set_state("empty")

    def set_gains(self, gains) -> None:
        """Validate atomically; the decode thread picks up the snapshot at its next chunk."""
        self._gains = _checked_gains(gains)

    def set_volume(self, volume: float) -> None:
        value = _checked_finite(volume, "音量")
        if not 0.0 <= value <= 1.0:
            raise ValueError("音量须在 0 到 1 之间")
        self._volume = value
        if self._sink is not None:
            try:
                self._sink.setVolume(value)
            except Exception as exc:
                self._fail(f"无法设置音量：{exc}")

    def seek(self, seconds: float) -> None:
        value = _checked_finite(seconds, "seek 位置")
        if self._state == "empty":
            return
        target = max(0.0, value)
        if self._duration > 0.0:
            target = min(target, self._duration)
        else:
            target = 0.0
        if self._state == "playing":
            if target >= self._duration and self._duration > 0.0:
                self._stop_pipeline()
                self._position = target
                self._position_base = target
                self.positionChanged.emit(float(target), float(self._duration))
                self._set_state("ended")
            else:
                self._start_playback(target)
            return
        self._stop_pipeline()
        self._position = target
        self._position_base = target
        self._decoded_duration = 0.0
        self.positionChanged.emit(float(target), float(self._duration))

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.stateChanged.emit(state)

    def _current_position(self) -> float:
        if self._state == "playing" and self._clock.isValid():
            position = self._position_base + self._clock.nsecsElapsed() / 1e9
            if self._duration > 0.0:
                position = min(position, self._duration)
            return max(0.0, position)
        return self._position

    @staticmethod
    def _device_key(device):
        identifier = device.id()
        try:
            return bytes(identifier)
        except TypeError:
            return identifier

    @staticmethod
    def _find_eh500():
        candidates = []
        for device in QMediaDevices.audioOutputs():
            if device.isNull():
                continue
            description = (device.description() or "").casefold()
            if "eh500" in description and not any(
                hint in description for hint in ("hands-free", "hands free", "ag audio", "免提")
            ):
                candidates.append(device)
        if not candidates:
            return None
        try:
            default = QMediaDevices.defaultAudioOutput()
            if default is not None and not default.isNull():
                default_key = LocalEqPlayer._device_key(default)
                for device in candidates:
                    if LocalEqPlayer._device_key(device) == default_key:
                        return device
        except Exception:
            pass
        return candidates[0]

    def _ensure_media_devices(self):
        if self._media_devices is None:
            devices = QMediaDevices(self)
            self._media_devices = devices
            signal = getattr(devices, "audioOutputsChanged", None)
            if signal is not None:
                signal.connect(self._on_outputs_changed)
        return self._media_devices

    def _on_outputs_changed(self) -> None:
        if self._state not in ("playing", "paused") or self._output_key is None:
            return
        try:
            present = any(
                not device.isNull() and self._device_key(device) == self._output_key
                for device in QMediaDevices.audioOutputs()
            )
        except Exception as exc:
            self._fail(f"无法检查 EH500 输出：{exc}")
            return
        if not present:
            self._fail("EH500 音频输出已断开，播放已停止")

    @staticmethod
    def _audio_error(sink) -> str | None:
        error = sink.error()
        if error in (QAudio.Error.OpenError, QAudio.Error.IOError, QAudio.Error.FatalError):
            return {
                QAudio.Error.OpenError: "无法打开 EH500 音频输出",
                QAudio.Error.IOError: "EH500 音频输出发生 I/O 错误",
                QAudio.Error.FatalError: "EH500 音频输出发生致命错误",
            }[error]
        return None

    def _open_output(self, output, fmt):
        candidates = [fmt]
        if fmt.sampleRate() != BASE_RATE:
            fallback = QAudioFormat(fmt)
            fallback.setSampleRate(BASE_RATE)
            if output.isFormatSupported(fallback):
                candidates.append(fallback)
        for fmt in candidates:
            sink = QAudioSink(output, fmt, self)
            ready = False
            try:
                frames = max(_CHUNK_FRAMES, int(fmt.sampleRate() * _SINK_BUFFER_SECONDS))
                sink.setBufferSize(frames * _BYTES_PER_FRAME)
                sink.setVolume(self._volume)
                device = sink.start()
                ready = device is not None and sink.error() == QAudio.Error.NoError
                if ready:
                    return sink, device, fmt.sampleRate()
                # 共享端点可能在打开时才拒绝原速。只在同一端点尝试一次 48 kHz。
                if sink.error() != QAudio.Error.OpenError or fmt is candidates[-1]:
                    raise RuntimeError(self._audio_error(sink) or "设备未就绪")
            finally:
                if not ready:
                    sink.stop()
                    sink.deleteLater()

    def _start_playback(self, start: float) -> None:
        self._stop_pipeline()
        if self._path is None or self._state == "empty":
            return
        try:
            self._ensure_media_devices()
            output = self._find_eh500()
        except Exception as exc:
            self._fail(f"无法查询音频输出：{exc}")
            return
        if output is None:
            self._fail("未找到可用的 EH500 音频输出")
            return
        try:
            # 跳转时沿用这次播放的格式，开关变化从下一首或停止重播起生效。
            continuing = self.state in ("playing", "paused")
            requested = self.sample_rate if continuing else self.source_rate
            audio_format = playback_format(output, requested, continuing or self.auto_rate)
            sink, device, rate = self._open_output(output, audio_format)
        except Exception as exc:
            self._fail(f"无法启动 EH500 音频输出：{exc}")
            return
        self._output = output
        self._output_key = self._device_key(output)
        self._sink = sink
        self._sink_device = device
        changed = self.state == "playing" and self.sample_rate != rate
        self._sample_rate = rate
        if changed:
            self.rateChanged.emit()
        self._queue = queue.Queue(maxsize=_QUEUE_CHUNKS)
        self._cancel = threading.Event()
        self._decoder_done = False
        self._pending_pcm = b""
        self._decoded_duration = 0.0
        self._worker = threading.Thread(
            target=_decode_worker,
            args=(self._path, rate, start, lambda: self._gains, self._queue, self._cancel),
            daemon=True,
            name="LocalEqDecode",
        )
        self._position = start
        self._position_base = start
        self._clock.restart()
        self._last_position_emit.restart()
        self._set_state("playing")
        try:
            self._worker.start()
        except Exception as exc:
            self._fail(f"无法开始解码：{exc}")
            return
        slot = lambda state, source=sink: self._on_sink_state(source, state)
        self._sink_slot = slot
        sink.stateChanged.connect(slot)
        self._timer.start()
        self.positionChanged.emit(float(start), float(self._duration))

    def _on_sink_state(self, sink, state) -> None:
        if sink is not self._sink or self._state not in ("playing", "paused"):
            return
        problem = self._audio_error(sink)
        if problem:
            self._fail(problem)
        elif state == QAudio.State.StoppedState:
            self._fail("音频输出意外停止")

    def _pump(self) -> None:
        sink = self._sink
        if self._state != "playing" or sink is None or self._sink_device is None:
            return
        problem = self._audio_error(sink)
        if problem:
            self._fail(problem)
            return
        if sink.state() == QAudio.State.StoppedState:
            self._fail("音频输出意外停止")
            return
        now = self._current_position()
        self._position = now
        if not self._last_position_emit.isValid() or self._last_position_emit.elapsed() >= _POSITION_MS:
            self.positionChanged.emit(float(now), float(self._duration))
            self._last_position_emit.restart()
        try:
            self._drain_audio(sink)
        except Exception as exc:
            self._fail(f"播放失败：{exc}")
            return
        if self._sink is not sink or self._state != "playing":
            return
        worker = self._worker
        if (
            worker is not None
            and not self._decoder_done
            and not worker.is_alive()
            and not self._pending_pcm
            and self._queue is not None
            and self._queue.empty()
        ):
            self._fail("音频解码线程意外终止")
            return
        if (
            self._decoder_done
            and not self._pending_pcm
            and self._queue is not None
            and self._queue.empty()
            and sink.state() == QAudio.State.IdleState
            and sink.bytesFree() >= sink.bufferSize() - _BYTES_PER_FRAME
        ):
            self._finish_natural()

    def _drain_audio(self, sink) -> None:
        while self._sink is sink and self._sink_device is not None:
            if self._pending_pcm:
                free = int(sink.bytesFree())
                if free < _BYTES_PER_FRAME:
                    break
                count = min(len(self._pending_pcm), free)
                count -= count % _BYTES_PER_FRAME
                if count <= 0:
                    break
                written = self._sink_device.write(self._pending_pcm[:count])
                if written is None or written <= 0:
                    raise RuntimeError(self._audio_error(sink) or "音频输出写入失败")
                self._pending_pcm = self._pending_pcm[written:]
                continue
            if self._queue is None:
                break
            try:
                kind, payload = self._queue.get_nowait()
            except queue.Empty:
                break
            if kind == "pcm":
                self._pending_pcm = bytes(payload)
            elif kind == "eof":
                self._decoder_done = True
                self._decoded_duration = float(payload) / float(self._sample_rate)
                if self._duration <= 0.0 and self._decoded_duration > 0.0:
                    self._duration = self._decoded_duration
                break
            elif kind == "error":
                raise RuntimeError(str(payload))
            else:
                raise RuntimeError("解码线程返回了未知消息")

    def _finish_natural(self) -> None:
        duration = self._duration if self._duration > 0.0 else self._decoded_duration
        self._stop_pipeline(join=True)
        self._duration = duration
        self._position = duration
        self._position_base = duration
        self.positionChanged.emit(float(duration), float(duration))
        self._set_state("ended")

    def _fail(self, message: str) -> None:
        self._stop_pipeline()
        self._position = 0.0
        self._position_base = 0.0
        self._decoded_duration = 0.0
        if self._state != "empty":
            self.positionChanged.emit(0.0, float(self._duration))
            self._set_state("stopped")
        self.error.emit(str(message))

    def _stop_pipeline(self, join: bool = False) -> None:
        self._timer.stop()
        self._position_base = self._position
        self._clock.invalidate()
        worker = self._worker
        cancel = self._cancel
        self._worker = None
        self._cancel = None
        self._queue = None
        self._decoder_done = False
        self._pending_pcm = b""
        if cancel is not None:
            cancel.set()
        if worker is not None and worker is not threading.current_thread():
            self._retired_workers = [thread for thread in self._retired_workers if thread.is_alive()]
            self._retired_workers.append(worker)
        sink = self._sink
        slot = self._sink_slot
        self._sink = None
        self._sink_device = None
        self._sink_slot = None
        if sink is not None:
            if slot is not None:
                try:
                    sink.stateChanged.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            try:
                sink.stop()
            except Exception:
                pass
            try:
                sink.setParent(None)
                sink.deleteLater()
            except Exception:
                pass
        if join:
            deadline = time.monotonic() + 0.75
            for thread in self._retired_workers:
                remaining = deadline - time.monotonic()
                if remaining > 0.0:
                    thread.join(remaining)
            self._retired_workers = [thread for thread in self._retired_workers if thread.is_alive()]

    def _on_destroyed(self, *_args) -> None:
        cancel = getattr(self, "_cancel", None)
        if cancel is not None:
            cancel.set()


__all__ = ["FREQUENCIES", "EQ_Q", "Eq10", "LocalEqPlayer"]
