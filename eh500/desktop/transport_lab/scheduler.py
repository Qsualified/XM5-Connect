"""EH500 1.0.9 离散事件调度器。时间由调用方传入，所有请求仅为内存对象。"""
from collections import deque
from dataclasses import dataclass
from types import MappingProxyType


# 来源为 VerifyEh500.Query、Eh500Controls.EqSteps。两种 EQ 字节表必须分开。
MODE, EQ, BATTERY, FW, MODEL = 0x09, 0x02, 0x0C, 0x0D, 0x27
LENGTH = {MODE: 3, EQ: 12, BATTERY: 4, FW: 4, MODEL: 13, 0x0E: 2, 0x3E: 2, 0x4D: 2}
POLL = (MODE, EQ, BATTERY)
# 首个序号 00 留给模式查询，避免与已观察到的 00 / 0C 周期上报重合。
FULL = (*POLL, FW, MODEL, 0x0E, 0x3E, 0x4D)
IDENTITY = {FW: bytes.fromhex("0D 01 00 09"), MODEL: b"\x27SIMGOT EH500"}
EQ_TX = {
    1: bytes.fromhex("02 01 FF 02 FA FC FE FD 02 00 04 04"),
    2: bytes.fromhex("02 02 FE FA FA FE FF FF 00 00 FC FB"),
    3: bytes.fromhex("02 03 01 04 04 FD 02 01 04 00 FE 01"),
    4: bytes.fromhex("02 04 01 04 04 FD 02 01 04 00 FE 01"),
}
EQ_RX = {
    1: EQ_TX[1],
    2: bytes.fromhex("02 02 00 01 01 00 F2 F3 02 F5 F1 F4"),
    3: bytes.fromhex("02 03 F6 05 F3 F2 03 01 F5 F6 02 01"),
    4: bytes.fromhex("02 04 02 01 01 00 F7 F7 F7 F7 F7 F7"),
}
ACK = b"\xfe"
GAP_MS, SUBSCRIBE_MS = 100, 450
EXCHANGE_MS, OP_MS, START_MS = 2400, 18000, 36000


@dataclass(frozen=True)
class Intent:
    kind: str
    value: int | None = None
    level: int | None = None

    def __post_init__(self):
        if self.kind in ("read", "poll") and self.value is None and self.level is None:
            return
        if type(self.value) is int:
            if self.kind == "eq" and self.value in EQ_TX and self.level is None:
                return
            if self.kind == "mode":
                if self.value in (2, 3) and self.level is None:
                    return
                if self.value == 1 and type(self.level) is int and self.level in range(3):
                    return
        raise ValueError("不在允许的操作或参数范围内")

    @property
    def family(self):
        return "refresh" if self.kind in ("read", "poll") else self.kind


@dataclass(frozen=True)
class Request:
    session: int
    seq: int
    body: bytes
    deadline: int

    @property
    def query(self):
        return self.body[0] == 0xFA


def _valid(data):
    code, value = data[:2]
    if code in IDENTITY:
        return data == IDENTITY[code]
    if code == BATTERY:
        return value <= 100
    if code == MODE:
        return value in (1, 2, 3) and data[2] <= 2
    if code == EQ:
        return data == EQ_RX.get(value)
    return value in (0, 1)


class Scheduler:
    """单线程事件循环。busy 和 fifo 只供同口径对照。"""

    def __init__(self, policy="latest"):
        if policy not in ("latest", "busy", "fifo"):
            raise ValueError(policy)
        self.policy = policy
        self.session = 0
        self.now = 0
        self.uncertain = None
        self._pending = []
        self._steps = deque()
        self._close("offline")

    def _close(self, reason):
        self.reason = reason
        self.online = False
        self.state = None
        self.active = None
        self.request = None
        self._pending.clear()
        self._steps.clear()
        self._working = {}

    @property
    def pending(self):
        return tuple(intent for intent, _ in self._pending)

    @property
    def wake_at(self):
        """下次需要 tick 的时间，空闲或离线时为 None。"""
        if self.request:
            return self.request.deadline
        if self.active:
            return min(self._due, self._limit)
        return self.now if self._pending else None

    def start(self, now):
        """显式建立新一代模拟会话。起点为模拟订阅成功的时刻。"""
        self._advance(now)
        if self.online:
            raise RuntimeError("已有活动会话")
        self.session += 1
        self._serial = 0
        self.online = True
        self.reason = ""
        self._begin(Intent("read"))
        self._due = now + SUBSCRIBE_MS
        self._limit = now + START_MS
        return self.session

    def disconnect(self, now, session):
        self._advance(now)
        if self.online and session == self.session:
            self._close("disconnected")

    def _advance(self, now):
        if type(now) is not int or now < self.now:
            raise ValueError("需要单调递增或相等的整数毫秒")
        self.now = now
        if not self.active:
            return
        if self.request and now >= self.request.deadline:
            self._close("exchange timeout")
        elif now >= self._limit:
            self._close("operation timeout")
        elif not self.request and not self._steps and now >= self._due:
            # 整批完成才发布。新会话只报告重新观察到的状态，不追认旧写入。
            self.state = MappingProxyType(self._working)
            self.uncertain = None
            self.active = None

    def submit(self, now, kind, value=None, level=None):
        target = Intent(kind, value, level)
        self._advance(now)
        if self.state is None:
            return "unavailable"
        if self.policy == "busy" and (self.active or self._pending):
            return "busy"
        if self.policy == "latest":
            family = target.family
            # A 已发，B 待发，又选 A。撤掉 B，仍等原 A 的独立回读。
            if family != "refresh" and self.active == target:
                self._pending = [p for p in self._pending if p[0].family != family]
                return "joined"
            if family == "refresh" and self.active and not self._pending:
                if self.active.kind == "read" or self.active == target:
                    return "joined"
            for i, (old, _) in enumerate(self._pending):
                if old.family == family:
                    if old == target or old.kind == "read":
                        return "joined"
                    # 保留队列位置，防止另一类操作一直被新点击推迟。
                    self._pending[i] = (target, now)
                    return "replaced"
        self._pending.append((target, now))
        return "queued"

    def _begin(self, target):
        self.active = target
        self._working = dict(self.state or {})
        self._due = self.now
        self._limit = self.now + OP_MS
        self._expected = None
        if target.family == "refresh":
            codes = FULL if target.kind == "read" else POLL
        else:
            if target.kind == "eq":
                body = EQ_TX[target.value]
                self._expected = EQ_RX[target.value]
            else:
                # 正常和通透只沿用最后一次确认的档位，不能取尚未执行的滑动值。
                level = target.level if target.value == 1 else self.state[MODE][2]
                body = self._expected = bytes((MODE, target.value, level))
            code = body[0]
            if self.state[code] != self._expected:
                self._steps.append(body)
            codes = (code,)
        self._steps.extend(bytes((0xFA, code)) for code in codes)
        # 不推测固件的回绕行为。连同独立回读一起预留序号。
        if self._serial + len(self._steps) > 256:
            self._close("sequence exhausted")

    def tick(self, now):
        """推进时间，最多交出一个新请求。未收到匹配结果时绝不重复交出。"""
        self._advance(now)
        if not self.active and self._pending:
            target, submitted = self._pending.pop(0)
            if now - submitted >= OP_MS:
                self._close("queue timeout")
                return None
            self._begin(target)
        if not self.active or self.request or now < self._due:
            return None
        body = self._steps.popleft()
        self.request = Request(self.session, self._serial, body, min(now + EXCHANGE_MS, self._limit))
        self._serial += 1
        self._att = self._ack = False
        self._data = None
        if not self.request.query:
            self.uncertain = self.active
        return self.request

    def _match(self, now, session, seq):
        self._advance(now)
        return self.request and self.session == session and self.request.seq == seq

    def att(self, now, session, seq, ok):
        """模拟带响应写入的完成回调。它与厂商 FE 是两件事。"""
        if self._match(now, session, seq):
            if ok is not True:
                self._close("ATT failure")
                return
            self._att = True
            self._finish_if_ready()

    def notify(self, now, session, seq, body):
        """只收已经按长度分帧的完整正文。无关通知不能推进或延长请求。"""
        matches = self._match(now, session, seq)
        if not isinstance(body, bytes):
            return
        # 1.0.9 上实测，查询电量的 FE 回显序号，数据另以 00 上报。
        telemetry = (self.request and self.session == session and seq == 0
                     and self.request.body == b"\xfa\x0c" and len(body) == LENGTH[BATTERY]
                     and body[0] == BATTERY and _valid(body))
        if not matches and not telemetry:
            return
        if body == ACK:
            self._ack = True
        elif self.request.query:
            code = self.request.body[1]
            if len(body) != LENGTH[code] or body[0] != code:
                return
            if not _valid(body) or (self._data is not None and self._data != body):
                self._close("invalid or conflicting response")
                return
            if self._expected is not None and body != self._expected:
                self._close("readback mismatch")
                return
            self._data = body
        self._finish_if_ready()

    def _finish_if_ready(self):
        if not self._att or not self._ack:
            return
        if self.request.query:
            if self._data is None:
                return
            self._working[self._data[0]] = self._data
        self.request = None
        self._due = self.now + GAP_MS
