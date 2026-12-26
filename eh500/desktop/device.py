"""Windows EH500 control session. Audio remains with Windows."""
import os
import re
import sys
import base64
import time
import subprocess
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from PySide6.QtCore import QObject, Signal, QTimer, Qt, Slot

ROOT = Path(__file__).resolve().parent
EQ = {3: "经典 Hi-Fi", 1: "均衡", 2: "流金岁月", 4: "FPS 游戏音效"}
MODES = {1: "降噪", 3: "通透", 2: "正常"}
LEVELS = ("轻度", "中度", "深度")


class NativePipe(QObject):
    """Windows 匿名管道。只在工作线程读行，状态变更均排回 Qt 主线程。"""
    arrived=Signal(bytes)
    ready=Signal()
    finished=Signal()

    def __init__(self,parent):
        super().__init__(parent)
        self.lines=deque()
        self.child=None
        self.arrived.connect(self._on_line,Qt.QueuedConnection)

    def start(self,exe):
        # 本机 QProcess 的 bytesWritten 已触发时，.NET 的 ReadLine 仍可能阻塞。
        try:
            self.child=subprocess.Popen([str(exe)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError:
            self.finished.emit()
            return
        threading.Thread(target=self._reader,daemon=True,name=exe.stem).start()

    def _reader(self):
        with self.child.stdout as stream:
            for line in stream:
                self.arrived.emit(line)
        self.child.wait()
        self.arrived.emit(b"")

    @Slot(bytes)
    def _on_line(self,line):
        if line:
            self.lines.append(line)
            self.ready.emit()
        else:
            self.close_input()
            self.finished.emit()

    def canReadLine(self):
        return bool(self.lines)

    def readLine(self):
        return self.lines.popleft()

    def write(self,data):
        if not self.child or self.child.stdin.closed:return -1
        try:
            n=self.child.stdin.write(data)
            self.child.stdin.flush()
            return n
        except OSError:return -1

    def close_input(self):
        if self.child:
            try:self.child.stdin.close()
            except OSError:pass

    def kill(self):
        if self.child and self.child.poll() is None:self.child.kill()

    def wait(self,seconds):
        if not self.child:return
        try:self.child.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            self.kill()
            self.child.wait(timeout=1.)


@dataclass(frozen=True)
class State:
    battery: int
    mode: int
    level: int
    eq: int
    game: int
    dual: int
    hd: int
    rcsp: str = ""

    @classmethod
    def parse(cls, line):
        kind, *data = line.split()
        if len(data)==9 and data[7]=="rcsp" and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){3}",data[8]):
            state = cls(*map(int, data[:7]), rcsp=data[8])
        elif len(data)==7:
            state = cls(*map(int, data))
        else:
            raise ValueError("Unexpected device protocol")
        if (kind != "@STATE" or state.mode not in MODES or state.eq not in (range(256) if state.rcsp else EQ) or
                state.level not in range(3) or state.battery not in range(101) or
                any(x not in (0, 1) for x in (state.game, state.dual, state.hd))):
            raise ValueError("Unexpected device status")
        return state

    @property
    def firmware(self):
        # SIMGOT Control 显示目标版本去掉第一个点之前的系列号。
        return self.rcsp.partition(".")[2] if self.rcsp else "1.0.9"

    @property
    def can_set_mode(self):
        return self.rcsp in ("", "0.0.0.2")

    @property
    def eq_label(self):
        return f"设备 EQ · {self.eq:02X}" if self.rcsp else EQ[self.eq]

    @property
    def sound(self):
        return LEVELS[self.level] + "降噪" if self.mode == 1 else MODES[self.mode]


def classic_ready():
    # 仅读取 Windows 已配对设备状态，不自动发起经典蓝牙配对。
    if sys.platform != 'win32':
        return False
    import winreg, ctypes
    base = r"SYSTEM\CurrentControlSet\Services\BTHPORT\Parameters\Devices"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as devices:
            for i in range(winreg.QueryInfoKey(devices)[0]):
                addr = winreg.EnumKey(devices, i)
                with winreg.OpenKey(devices, addr) as entry:
                    try:
                        name = winreg.QueryValueEx(entry, "Name")[0]
                    except FileNotFoundError:
                        continue
                if isinstance(name, bytes):
                    name = name.decode('utf8', 'replace').rstrip('\0')
                if name != "SIMGOT EH500":
                    continue
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Enum\BTHENUM\Dev_"+addr):
                        pass
                except FileNotFoundError:
                    continue
                class Device(ctypes.Structure):
                    _fields_ = [('size', ctypes.c_uint32), ('address', ctypes.c_uint64),
                        ('cod', ctypes.c_uint32), ('connected', ctypes.c_int), ('paired', ctypes.c_int),
                        ('authenticated',ctypes.c_int), ('time',ctypes.c_ushort*16),('name',ctypes.c_wchar*248)]
                # BluetoothGetDeviceInfo 需要本机无线电句柄，空句柄可能返回 ERROR_INVALID_HANDLE。
                bt = ctypes.WinDLL("bthprops.cpl")
                bt.BluetoothFindFirstRadio.restype = ctypes.c_void_p
                size = ctypes.c_uint32(4)
                radio = ctypes.c_void_p()
                find = ctypes.c_void_p(bt.BluetoothFindFirstRadio(ctypes.byref(size),ctypes.byref(radio)))
                if not find:
                    return False
                try:
                    while True:
                        d = Device(size=ctypes.sizeof(Device), address=int(addr,16))
                        try:
                            if not bt.BluetoothGetDeviceInfo(radio,ctypes.byref(d)) and d.connected:
                                return True
                        finally:
                            ctypes.windll.kernel32.CloseHandle(radio)
                        if not bt.BluetoothFindNextRadio(find,ctypes.byref(radio)):
                            break
                finally:
                    bt.BluetoothFindRadioClose(find)
    except (OSError, ValueError):
        pass
    return False


class Headset(QObject):
    updated = Signal(object)
    progress = Signal(str)
    def __init__(self, parent=None):
        super().__init__(parent)
        self.proc = None
        self.state = None
        self.busy = False
        self.enabled = False
        self.queue = []
        self.current = None
        self.last_sent = 0.
        self.waits = deque(maxlen=120)
        self.battery_reports=0
        self.reopens=0
        self.recovery=QTimer(self,singleShot=True)
        self.recovery.timeout.connect(self.poll)
        self.confirmed = self.merged = self.failed = 0
        self.elapsed_ms = 0.
        self.reason = ""
        self.watch = QTimer(self, singleShot=True)
        self.watch.timeout.connect(self.expired)
        self.poller = QTimer(self, interval=20000)
        self.poller.timeout.connect(self.poll)
        self.poller.start()
        self.ticks = 0

    def expired(self):
        self.failed+=1
        self.disconnect_device("响应超时，未重试写入")

    def poll(self):
        if self.busy:
            return
        if self.proc is None:
            if self.enabled and classic_ready():
                self.connect_device()
        elif self.state:
            self.ticks += 1
            self.send("read" if self.ticks % 3 == 0 else "poll")

    def connect_device(self):
        if self.proc:
            return
        self.recovery.stop()
        self.busy = True
        self.current = "initial"
        self.waits.clear()
        self.battery_reports=0
        self.reopens=0
        self.reason = ""
        proc = self.proc = NativePipe(self)
        self.progress.emit("正在读取 EH500…")
        self.watch.start(36000)
        proc.ready.connect(lambda: self.receive(proc))
        proc.finished.connect(lambda: self.finished(proc))
        proc.start(ROOT/'EH500.Bridge.exe')

    def finished(self, proc):
        if proc is self.proc and proc.canReadLine():self.receive(proc)
        proc.deleteLater()
        if proc is self.proc:
            self.proc = None
            if self.busy:self.failed+=1
            self.disconnect_device(self.reason or "连接中断，等待耳机")

    def receive(self, proc):
        if proc is not self.proc:
            return
        while proc.canReadLine():
            line = bytes(proc.readLine()).decode("ascii","ignore").strip()
            if " GATT reopen " in line or " 00FE reopen " in line:
                self.reopens+=1
                self.progress.emit("控制通道暂时不可达，重新连接…")
                continue
            if (line.startswith("RX seq=") or " RX seq=" in line) and " ms=" in line:
                if " battery-report=00 " in line:self.battery_reports+=1
                ms=line.rsplit(" ms=",1)[1]
                if ms.isdigit():self.waits.append(int(ms))
                continue
            if line.startswith("@ERROR "):
                self.reason = {"pair":"请在 Windows 中先配对 EH500", "reply":"回读不符，已停止操作",
                    "auth":"认证未完成，请关闭手机控制应用再连接", "init":"未能读取新版设备信息",
                    "sdk":"新版耳机组件启动失败，请检查 Node.js 和杰理 SDK",
                    "command":"当前固件不支持这项操作",
                    "timeout":"耳机响应超时", "firmware":"固件不匹配，已停止操作",
                    "offline":"未连接，请退出其他耳机控制应用后重试"}.get(line[7:],"连接失败")
                if line.endswith(("firmware","reply","auth","sdk","command")):self.enabled = False
            if not line.startswith("@STATE "):
                continue
            if not self.busy or self.reason:
                continue
            try:
                state = State.parse(line)
            except (ValueError,TypeError):
                self.disconnect_device("状态数据异常")
                return
            self.watch.stop()
            if self.current and self.current!="initial":
                self.elapsed_ms=(time.monotonic()-self.last_sent)*1000
                self.confirmed+=1
            self.current=None
            self.state = state
            self.busy = False
            self.updated.emit(state)
            if not self.busy:self.advance()

    def advance(self):
        while self.queue:
            command,received=self.queue.pop(0)
            if time.monotonic()-received>5:
                self.failed+=1
                self.queue.clear()
                self.progress.emit("等待过久，已取消未发送的设置")
                return
            self.send(command)
            return
        self.progress.emit("已连接")

    @staticmethod
    def family(cmd):
        return "refresh" if cmd in ("read","poll") else cmd.split()[0]

    def schedule(self,cmd):
        if not self.proc or self.state is None or self.reason:return False
        if not self.busy and not self.queue:return self.send(cmd)
        family=self.family(cmd)
        # 只替换尚未出队的同类目标。已发的写入继续在桥接层完成独立回读。
        if (family!="refresh" and cmd==self.current) or (
                family=="refresh" and not self.queue and self.current in ("read",cmd)):
            self.queue=[x for x in self.queue if self.family(x[0])!=family]
            self.merged+=1
            return True
        for i,(old,_) in enumerate(self.queue):
            if self.family(old)==family:
                if old!="read":self.queue[i]=(cmd,time.monotonic())
                self.merged+=1
                return True
        self.queue.append((cmd,time.monotonic()))
        return True

    def send(self, command):
        if self.busy or not self.proc or self.state is None:
            return False
        self.busy = True
        self.current=command
        self.last_sent=time.monotonic()
        self.watch.start(18000)
        if command not in ("read","poll"):
            self.progress.emit("等待耳机确认…")
        result=self.proc.write((command + "\n").encode("ascii"))
        if result is not None and result<0:
            self.failed+=1
            self.disconnect_device("控制管道不可用，未重发设置")
            return False
        return True

    def apply(self, *, mode=None, level=None, eq=None):
        if self.state is None:
            return False
        if (mode is not None and not self.state.can_set_mode) or (self.state.rcsp and eq is not None):
            return False
        commands = []
        if mode is not None:
            level = self.state.level if level is None else level
            if mode not in MODES or level not in range(3):
                raise ValueError("Invalid mode")
            commands.append(f"mode {mode} {level}")
        if eq is not None:
            if eq not in EQ:
                raise ValueError("Invalid EQ")
            commands.append(f"eq {eq}")
        return bool(commands) and all(self.schedule(c) for c in commands)

    def disconnect_device(self, reason="已断开"):
        recover=self.enabled and self.state is not None and not self.reason.startswith("回读不符")
        self.recovery.stop()
        self.watch.stop()
        self.busy = False
        self.current=None
        self.queue.clear()
        self.state = None
        proc,self.proc = self.proc,None
        if proc:
            proc.write(b"close\n")
            proc.close_input()
            QTimer.singleShot(3500, proc.kill)
        self.updated.emit(None)
        self.progress.emit(reason)
        # 连接曾建立时尽快重读。首次建连失败仍由 20 秒轮询处理，防止断开后密集重试。
        if recover:self.recovery.start(4000)

    def close(self):
        self.enabled = False
        self.poller.stop()
        self.disconnect_device()
        for p in self.findChildren(NativePipe):p.wait(1.8)


class Media(QObject):
    track = Signal(bool, str, str)
    cover = Signal(bytes)
    def __init__(self, parent):
        super().__init__(parent)
        self.proc = None
        self.timer = QTimer(self,interval=3500)
        self.timer.timeout.connect(self.request)

    def enable(self, value):
        if value:
            self.timer.start()
            self.request()
        else:
            self.close()

    def request(self, cmd="read"):
        if self.proc is None:
            proc=self.proc=NativePipe(self)
            proc.ready.connect(lambda:self.read(proc))
            proc.finished.connect(lambda:self.finished(proc))
            proc.start(ROOT/'EH500.Media.exe')
        if self.proc:self.proc.write((cmd+"\n").encode("ascii"))

    def finished(self,proc):
        if proc is self.proc:
            self.proc=None
            self.track.emit(False,"","")
        proc.deleteLater()

    def read(self,proc):
        while proc is self.proc and proc.canReadLine():
            fields=bytes(proc.readLine()).rstrip(b"\r\n").split(b" ")
            if fields[0]==b'TRACK' and len(fields)==4:
                self.track.emit(fields[1]==b'1',*(base64.b64decode(x).decode('utf-8','replace') for x in fields[2:]))
            elif fields[0]==b'COVER' and len(fields)==2:
                self.cover.emit(base64.b64decode(fields[1]))
            elif fields[0] in (b'NONE',b'UNAVAILABLE'):
                self.track.emit(False,"","")

    def close(self):
        self.timer.stop()
        proc,self.proc=self.proc,None
        if proc:
            proc.write(b"close\n")
            proc.close_input()
            proc.wait(.9)
