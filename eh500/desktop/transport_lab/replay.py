"""纯内存耳机与虚拟时钟。运行 python -B -m desktop.transport_lab.replay。"""
from collections import Counter, deque
from dataclasses import dataclass
from statistics import median

from .scheduler import (
    ACK, BATTERY, EQ, EQ_RX, EQ_TX, FW, IDENTITY, MODE, Request, Scheduler,
)


# 仅冻结研究记录的数值摘要，独立运行无需读取任何项目外文件。
# windows-checks-1827.txt、windows-checks-1835.txt、windows-checks-1835-recheck.txt
RTT = (
    26, 28, 23, 18, 29, 24, 19, 106, 36, 37, 18, 28, 27, 20, 32, 77, 144, 125, 71, 125, 80, 119,
    34, 33, 44, 23, 20, 30, 39, 91, 38, 56, 20, 46, 30, 21, 163, 138, 76, 68, 68, 78, 66, 76,
    68, 72, 67, 120, 187, 68, 77, 108, 131, 178, 197, 77, 130,
    34, 22, 48, 25, 39, 32, 189, 178,
)

# recording-180410.json 中十次设置的 App 发送时间减去第一次。省略 App 的自动查询。
SPACED = (
    (0, "mode", 1, 2), (2731, "mode", 1, 1), (6599, "mode", 1, 0),
    (10797, "mode", 3), (13841, "mode", 2), (18954, "eq", 1),
    (23015, "eq", 3), (26473, "eq", 2), (30043, "eq", 4), (33617, "eq", 3),
)
BURST = tuple((40 * i, "eq", preset) for i, preset in enumerate((1, 2, 3, 2, 4)))
MIXED = (
    (0, "mode", 1, 2), (20, "eq", 1), (40, "mode", 1, 1),
    (60, "eq", 2), (80, "mode", 1, 0), (100, "eq", 4),
)
REFRESH = ((0, "poll"), (20, "poll"), (40, "read"), (60, "poll"), (80, "read"))
POLICIES = ("busy", "fifo", "latest")


def baseline():
    """与复查记录相同的起始状态，返回一份可独立改变的副本。"""
    return {
        **IDENTITY, BATTERY: bytes.fromhex("0C 28 00 00"), MODE: bytes.fromhex("09 02 00"),
        EQ: EQ_RX[3], 0x0E: b"\x0e\x00", 0x3E: b"\x3e\x00", 0x4D: b"\x4d\x01",
    }


def answer(scheduler, device, request, when):
    """成功路径的假耳机。省略无线栈，把三种完成事件放在同一毫秒。"""
    body = request.body
    if request.query:
        data = device[body[1]]
    elif body[0] == MODE and len(body) == 3:
        device[MODE] = body
    elif body[0] == EQ and body == EQ_TX[body[1]]:
        device[EQ] = EQ_RX[body[1]]
    else:
        raise ValueError("模拟器拒绝未定义操作")
    tag = (when, request.session, request.seq)
    scheduler.att(*tag, True)
    scheduler.notify(*tag, ACK)
    if request.query:
        scheduler.notify(*tag, data)


def full_sync(scheduler, device):
    scheduler.start(scheduler.now)
    queries = 0
    while scheduler.online and scheduler.state is None:
        req = scheduler.tick(scheduler.wake_at)
        if req:
            if not req.query:
                raise RuntimeError("同步期间出现设置写入")
            answer(scheduler, device, req, scheduler.now + 56)
            queries += 1
    if not scheduler.online:
        raise RuntimeError(scheduler.reason)
    return queries


def ready(policy="latest"):
    scheduler = Scheduler(policy)
    device = baseline()
    full_sync(scheduler, device)
    return scheduler, device


def lost_ack(applied):
    """同一个 FE 丢失现象可能对应两种结果，让下一次全读消除不确定性。"""
    s, device = ready()
    s.submit(s.now, "eq", 4)
    write = s.tick(s.now)
    s.submit(s.now + 20, "mode", 1, 2)
    s.att(s.now + 10, write.session, write.seq, True)
    if applied:
        device[EQ] = EQ_RX[4]
    s.tick(write.deadline)
    reason, uncertain = s.reason, s.uncertain
    queries = full_sync(s, device)
    return reason, uncertain, queries, s.state[EQ][1]


@dataclass
class Run:
    trace: list[tuple[int, Request]]
    admissions: Counter
    final: tuple[int, int, int]
    tail_ms: int

    @property
    def writes(self):
        return sum(not req.query for _, req in self.trace)


def simulate(events, policy="latest", delays=None):
    """以首次全读完成为 0 ms。相同时刻先收回复，再按输入顺序提交，最后调度。"""
    scheduler, device = ready(policy)
    start = scheduler.now
    inputs = deque(events)
    trace = []
    admissions = Counter()
    response_at = None
    while inputs or scheduler.wake_at is not None:
        arrival = start + inputs[0][0] if inputs else None
        now = min(t for t in (arrival, response_at, scheduler.wake_at) if t is not None)
        if response_at == now:
            answer(scheduler, device, scheduler.request, now)
            response_at = None
        while inputs and start + inputs[0][0] == now:
            _, *args = inputs.popleft()
            admissions[scheduler.submit(now, *args)] += 1
        req = scheduler.tick(now)
        if not scheduler.online:
            raise RuntimeError(scheduler.reason)
        if req:
            delay = 56 if delays is None else delays[len(trace)]
            response_at = now + delay
            trace.append((now - start, req))
    state = scheduler.state
    return Run(trace, admissions, (*state[MODE][1:], state[EQ][1]), scheduler.now - start - events[-1][0])


def main():
    print("离线模型，固定每次回复等待 56 ms，另保留 100 ms 间隔。")
    print("场景       策略     拒绝  设置写  总交换  末次输入至空闲(ms)  最终(模式,档位,EQ)  达标")
    for name, events, goal in (
        ("间隔操作", SPACED, (2, 0, 3)), ("连点预设", BURST, (2, 0, 4)),
        ("交错操作", MIXED, (1, 0, 4)), ("重复刷新", REFRESH, (2, 0, 3)),
    ):
        for policy in POLICIES:
            run = simulate(events, policy)
            full = any(req.body == bytes((0xFA, FW)) for _, req in run.trace)
            passed = run.final == goal and (events != REFRESH or full)
            print(f"{name}   {policy:6} {run.admissions['busy']:5} {run.writes:6} "
                  f"{len(run.trace):7} {run.tail_ms:14}         {run.final}         {'是' if passed else '否'}")

    print("\n连点预设，latest 的实际模拟请求。时间以首次设置为零点")
    for t, req in simulate(BURST).trace:
        print(f"  {t:4} ms  seq={req.seq:02X}  {req.body.hex(' ').upper()}")

    # 对相同起点使用同一串延迟。最长的 FIFO 路径需要 10 个数，窗口相互重叠。
    print(f"\n历史回复耗时共 {len(RTT)} 个，中位数 {median(RTT)} ms。连点预设的连续十值窗口")
    for policy in POLICIES:
        runs = [simulate(BURST, policy, RTT[i:i+10]) for i in range(len(RTT) - 9)]
        tails = [r.tail_ms for r in runs]
        hits = sum(r.final == (2, 0, 4) for r in runs)
        print(f"  {policy:6}  末目标符合 {hits}/{len(runs)}  "
              f"末次输入至空闲 min/median/max = {min(tails)}/{median(tails)}/{max(tails)} ms")

    print("\n模拟 EQ 4 写入后丢失 FE，超时停会话，再显式开启新会话")
    for applied in (False, True):
        reason, uncertain, queries, eq = lost_ack(applied)
        print(f"  {reason}，原 EQ {uncertain.value} 请求结果未知。新会话仅查询 {queries} 次，读到 EQ {eq}")


if __name__ == "__main__":
    main()
