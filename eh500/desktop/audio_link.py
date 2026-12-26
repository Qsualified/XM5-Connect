"""只读 EH500 的 Windows 播放链路。区分已选编码、耳机能力、混音与驱动输入。"""
import ctypes as c
from dataclasses import asdict, dataclass
import struct
import uuid
import winreg

from wasapi import AUDIO_CLIENT, MMDEVICES, AudioContext, P, call, endpoints, raw_ole

# 这组设备接口属性在本机 BthA2dp 上实测。它不是稳定公开的 Windows API。
_CODEC_KEY = uuid.UUID("29ce83d4-7a82-4744-bd1d-abec85321dd6").bytes_le
_PIN = uuid.UUID("8c134960-51ad-11cf-878a-94f801c10000").bytes_le
_PCM = uuid.UUID("00000001-0000-0010-8000-00aa00389b71").bytes_le
_AUDIO = uuid.UUID("73647561-0000-0010-8000-00aa00389b71").bytes_le
_STANDARD = {0: "SBC", 1: "MPEG-1/2", 2: "AAC", 3: "MPEG-USAC", 4: "ATRAC"}
_LDAC = (bytes.fromhex("ff 00 00 01 2d 00 aa"), bytes.fromhex("ff 2d 01 00 00 aa 00"))
_cfg = c.WinDLL("cfgmgr32")
_kernel = c.WinDLL("kernel32", use_last_error=True)
_kernel.CreateFileW.restype = P


@dataclass(frozen=True)
class AudioLink:
    codec: str = ""
    capabilities: tuple[str, ...] = ()
    mix_rate: int = 0
    driver_rate: int = 0
    bits: int = 0
    note: str = ""


def _decode(data):
    """标准编码占一个字节。厂商扩展整体消耗七字节，不能将其中的 00 识别成 SBC。"""
    while data:
        width = 7 if data[0] == 0xff else 1
        item, data = data[:width], data[width:]
        yield "LDAC" if item in _LDAC else _STANDARD.get(item[0], "")


def selected_codec(data):
    names = tuple(_decode(data))
    return names[0] if len(names) == 1 else ""


def capabilities(data):
    return tuple(dict.fromkeys(filter(None, _decode(data))))


def _codec_property(path, pid):
    key = _CODEC_KEY + struct.pack("<I", pid)
    tag, size = c.c_uint32(), c.c_uint32(4096)
    buf = c.create_string_buffer(size.value)
    result = _cfg.CM_Get_Device_Interface_PropertyW(
        c.c_wchar_p(path), key, c.byref(tag), buf, c.byref(size), 0)
    if result or tag.value != 0x1003:  # DEVPROP_TYPE_BINARY
        return b""
    return buf.raw[:size.value]


def _interface(endpoint):
    key = MMDEVICES + "\\Render\\" + endpoint.id.rsplit(".", 1)[1] + "\\Properties"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as props:
        def resolve(name):
            value = winreg.QueryValueEx(props, name)[0]
            return value.partition("}.")[2] if isinstance(value, str) else ""
        path = resolve("{233164c8-1b2c-4c7d-bc68-b671687a2567},1")
        instance = resolve("{b3f8fa53-0004-438e-9003-51a46e139bfc},2")
    # 直接匹配这一条立体声端点对应的 A2DP 过滤器，避免取到另一副耳机的数据。
    if not (path.lower().startswith(r"\\?\bthenum#{0000110b-0000-1000-8000-00805f9b34fb}")
            and path.lower().endswith(r"#{6994ad04-93ef-11d0-a3cc-00a0c9223196}\src")
            and instance.lower().startswith("bthenum\\")):
        return ""
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, "SYSTEM\\CurrentControlSet\\Enum\\" + instance) as dev:
        if winreg.QueryValueEx(dev, "Service")[0].lower() != "btha2dp":
            return ""
    return path


def fixed_pcm(data):
    """KSMULTIPLE_ITEM 中所有 PCM 范围均一致且固定，才给出驱动输入值。"""
    if len(data) < 8:
        return 0, 0
    total, count = struct.unpack_from("<II", data)
    offset = 8
    formats = set()
    if total > len(data) or not count:
        return 0, 0
    for _ in range(count):
        if offset + 84 > total:
            return 0, 0
        size = struct.unpack_from("<I", data, offset)[0]
        if (size < 84 or offset + size > total
                or data[offset+16:offset+48] != _AUDIO + _PCM):
            return 0, 0
        channels, bmin, bmax, lo, hi = struct.unpack_from("<5I", data, offset+64)
        if channels != 2 or lo != hi or lo <= 32000 or bmin != bmax or bmin == 0:
            return 0, 0
        formats.add((lo, bmin))
        offset += (size + 7) & ~7
    return formats.pop() if len(formats) == 1 else (0, 0)


def _driver_pcm(path):
    # 访问掩码为 0。仅 KSPROPERTY_TYPE_GET，不创建音频 pin，不协商或写入格式。
    handle = P(_kernel.CreateFileW(c.c_wchar_p(path), 0, 3, None, 3, 0, None))
    if handle.value == P(-1).value:
        return 0, 0

    def read(prop, pin=None):
        request = _PIN + struct.pack("<II", prop, 1)
        if pin is not None:
            request += struct.pack("<II", pin, 0)
        buf, length = c.create_string_buffer(32768), c.c_uint32()
        if not _kernel.DeviceIoControl(handle, 0x002f0003, request, len(request),
                                       buf, len(buf), c.byref(length), None):
            return b""
        return buf.raw[:length.value]

    try:
        count = int.from_bytes(read(1), "little")
        inputs = set()
        if 0 < count <= 32:
            for pin in range(count):
                flow = int.from_bytes(read(2, pin), "little")
                if flow == 1:
                    inputs.add(fixed_pcm(read(3, pin)))
                elif flow != 2:
                    return 0, 0
        return inputs.pop() if len(inputs) == 1 else (0, 0)
    finally:
        _kernel.CloseHandle(handle)


def _mix_rate(endpoint):
    with AudioContext() as ctx:
        dev = ctx.device(endpoint.id)
        if not ctx.is_active(dev):
            raise OSError("inactive endpoint")
        client = ctx.activate(dev, AUDIO_CLIENT)
        ptr = P()
        call(client, 8, (P,), c.byref(ptr))  # IAudioClient::GetMixFormat
        try:
            channels, rate = struct.unpack_from("<HI", c.string_at(ptr, 8), 2)
            return rate if channels == 2 else 0
        finally:
            raw_ole.CoTaskMemFree(ptr)


def read_link():
    try:
        targets = [e for e in endpoints() if e.eh500]
        if not targets:
            return AudioLink(note="等待 EH500 立体声输出")
        if len(targets) != 1:
            return AudioLink(note="检测到多个 EH500 输出，无法确定当前设备")
        endpoint = targets[0]
        mix = _mix_rate(endpoint)
    except OSError:
        return AudioLink(note="Windows 播放端点暂不可用")
    try:
        path = _interface(endpoint)
    except OSError:
        path = ""
    if not path:
        return AudioLink(mix_rate=mix, note="当前驱动未提供可核对的 A2DP 接口")
    codec = selected_codec(_codec_property(path, 3))
    options = capabilities(_codec_property(path, 4))
    rate, bits = _driver_pcm(path)
    note = "显示已协商的立体声编码。通话时可能切到免提模式。"
    if not codec:
        note = "当前编码未知，耳机支持列表仅供参考。"
    elif "LDAC" in options and codec != "LDAC":
        note = "耳机支持 LDAC，当前微软驱动未选用。"
    return AudioLink(codec, options, mix, rate, bits, note)


if __name__ == "__main__":
    import json
    print(json.dumps(asdict(read_link()), ensure_ascii=False, indent=2))
