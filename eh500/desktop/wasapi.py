"""Windows shared-mode audio. Bind both streams to explicit render endpoint IDs."""
from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
from functools import lru_cache
import struct
import uuid
import winreg

P = c.c_void_p
U = c.c_uint32
I = c.c_int32
L = c.c_int64
BYREF = c.byref
ole = c.OleDLL("ole32")
raw_ole = c.WinDLL("ole32")
kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.CreateEventW.restype = P
kernel.CreateEventW.argtypes = [P, I, I, c.c_wchar_p]
kernel.WaitForMultipleObjects.argtypes = [U, c.POINTER(P), I, U]
kernel.WaitForMultipleObjects.restype = U
kernel.CloseHandle.argtypes = [P]
raw_ole.CoTaskMemFree.argtypes = [P]
MMDEVICES = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio"
ENUM_CLASS = "BCDE0395-E52F-467C-8E3D-C4579291692E"
ENUM_IFACE = "A95664D2-9614-4F35-A746-DE8DB63617E6"
AUDIO_CLIENT = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"
CAPTURE_CLIENT = "C8ADBD64-E71E-48A0-A4DE-185C395CD317"
RENDER_CLIENT = "F294ACFC-3146-4483-A7BF-ADDCA7C260E2"
METER = "C02216F6-8C67-4B5B-9D00-D008E73E0064"
SESSIONS = "77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"
EVENT_CALLBACK, LOOPBACK, NO_PERSIST = 0x40000, 0x20000, 0x80000
SILENT, DISCONTINUITY = 2, 1


def guid(text):
    return c.create_string_buffer(uuid.UUID(text).bytes_le, 16)


def check(hr, op):
    if hr < 0:
        raise OSError(f"{op} (0x{hr & 0xffffffff:08X})")
    return hr


@lru_cache(maxsize=96)
def _method(address, types):
    return c.WINFUNCTYPE(I, P, *types)(address)


def call(ptr, index, types, *args):
    vtable=c.cast(ptr, c.POINTER(c.POINTER(P)))[0]
    return check(_method(vtable[index],types)(ptr,*args),f"WASAPI/{index}")


def release(ptr):
    if ptr:call(ptr,2,())


class AudioContext(ExitStack):
    def __enter__(self):
        super().__enter__()
        hr=raw_ole.CoInitializeEx(None,0)
        if hr>=0:self.callback(raw_ole.CoUninitialize)
        elif hr & 0xffffffff != 0x80010106:check(hr,"CoInitialize")
        try:
            self.enum=self.create(ENUM_CLASS,ENUM_IFACE)
            return self
        except BaseException:
            self.close()
            raise

    def create(self,cls,iid):
        ptr=P()
        check(raw_ole.CoCreateInstance(guid(cls),None,23,guid(iid),BYREF(ptr)),"CoCreateInstance")
        self.callback(release,ptr)
        return ptr

    def device(self,endpoint):
        ptr=P()
        call(self.enum,5,(c.c_wchar_p,P),endpoint,BYREF(ptr))
        self.callback(release,ptr)
        return ptr

    def activate(self,dev,iid):
        ptr=P()
        call(dev,3,(P,U,P,P),guid(iid),23,None,BYREF(ptr))
        self.callback(release,ptr)
        return ptr

    def defaults(self):
        result={}
        for flow in (0,1):
            for role in range(3):
                dev=P()
                code=f"{flow}/{role}"
                try:
                    call(self.enum,4,(I,I,P),flow,role,BYREF(dev))
                except OSError as exc:
                    if "80070490" not in str(exc):raise
                    result[code]=None
                    continue
                raw=P()
                try:
                    call(dev,5,(P,),BYREF(raw))
                    result[code]=c.wstring_at(raw).lower()
                finally:
                    raw_ole.CoTaskMemFree(raw)
                    release(dev)
        return result

    def is_active(self,dev):
        state=U()
        call(dev,6,(P,),BYREF(state))
        return state.value==1


@dataclass(frozen=True)
class Endpoint:
    id:str
    label:str
    interface:str
    channels:int
    rate:int
    flow:int

    @property
    def cable(self):
        return self.interface.casefold()=="vb-audio virtual cable"

    @property
    def cable_input(self):
        # 3.5.2 同时提供 CABLE In 16ch，系统默认也可能将它显示成双声道。
        return (self.cable and self.flow==0 and self.label.casefold()=="cable input"
                and self.channels==2 and self.rate>32000)

    @property
    def eh500(self):
        return (self.flow==0 and self.interface.casefold()=="simgot eh500"
                and self.channels==2 and self.rate>32000
                and not any(x in self.label.casefold() for x in ("hands-free","ag audio","免提")))


def endpoints(flow=0):
    key=MMDEVICES+("\\"+"Capture" if flow else "\\"+"Render")
    prefix="{0.0.1.00000000}." if flow else "{0.0.0.00000000}."
    result=[]
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,key) as base:
        for i in range(winreg.QueryInfoKey(base)[0]):
            ident=winreg.EnumKey(base,i)
            try:
                with winreg.OpenKey(base,ident) as dev:
                    if winreg.QueryValueEx(dev,"DeviceState")[0]!=1:continue
                    with winreg.OpenKey(dev,"Properties") as props:
                        def read(name,default=""):
                            try:return winreg.QueryValueEx(props,name)[0]
                            except FileNotFoundError:return default
                        name=read("{a45c254e-df1c-4efd-8020-67d146a850e0},2")
                        interface=read("{b3f8fa53-0004-438e-9003-51a46e139bfc},6")
                        data=read("{f19f064d-082c-4e27-bc73-6882a1bb8e4c},0",b"")
                        ch,rate=struct.unpack_from("<HI",data,10) if len(data)>=16 else (0,0)
                        result.append(Endpoint(prefix+ident.lower(),name,interface,ch,rate,flow))
            except FileNotFoundError:
                continue
    return result


def playback_pids(mgr):
    """查询播放会话归属。未知或多进程会话保留 0，不能作为单一音源。"""
    with ExitStack() as refs:
        enum=P()
        call(mgr,5,(P,),BYREF(enum))
        refs.callback(release,enum)
        count=I()
        call(enum,3,(P,),BYREF(count))
        active=set()
        for i in range(count.value):
            sess=P()
            call(enum,4,(I,P),i,BYREF(sess))
            refs.callback(release,sess)
            state=I()
            call(sess,3,(P,),BYREF(state))
            if state.value!=1:continue
            obj=P()
            call(sess,0,(P,P),guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d"),BYREF(obj))
            refs.callback(release,obj)
            pid=U()
            status=call(obj,14,(P,),BYREF(pid))
            active.add(pid.value if status==0 else 0)
        return active


def active_sessions(ctx,dev):
    mgr=ctx.activate(dev,SESSIONS)
    enum=P()
    call(mgr,5,(P,),BYREF(enum))
    ctx.callback(release,enum)
    count=I()
    call(enum,3,(P,),BYREF(count))
    active=0
    for i in range(count.value):
        sess=P()
        call(enum,4,(I,P),i,BYREF(sess))
        try:
            state=I()
            call(sess,3,(P,),BYREF(state))
            active+=state.value==1
        finally:release(sess)
    return active


def peak(meter):
    value=c.c_float()
    call(meter,3,(P,),BYREF(value))
    return value.value


class AudioStream:
    """Only a named virtual playback mix may be opened as the loopback source."""
    def __init__(self,ctx,endpoint,*,source=False,test_sink=False,input_rate=None):
        if source or test_sink:
            if not endpoint.cable_input:raise ValueError("仅支持 CABLE Input 立体声端点")
        elif not endpoint.eh500:
            raise ValueError("输出端点不是 EH500 立体声")
        self.endpoint=endpoint
        self.dev=ctx.device(endpoint.id)
        if not ctx.is_active(self.dev):raise OSError("音频端点未启用")
        client=self.client=ctx.activate(self.dev,AUDIO_CLIENT)
        self.event=P(kernel.CreateEventW(None,0,0,None))
        if not self.event:raise c.WinError(c.get_last_error())
        ctx.callback(kernel.CloseHandle,self.event)
        ptr=P()
        call(client,8,(P,),BYREF(ptr))
        try:
            fmt=c.string_at(ptr,18)
            tag,channels,rate,_,stride,bits,extra=struct.unpack("<HHIIHHH",fmt)
            if tag==65534 and extra>=22:
                tag=struct.unpack_from("<I",c.string_at(ptr,40),24)[0]
            if tag!=3 or bits!=32 or stride!=channels*4 or channels!=2 or rate<=32000:
                raise OSError(f"请将 {endpoint.label} 设成立体声 48 kHz，当前 {channels} 声道 {rate} Hz")
            flags=EVENT_CALLBACK|NO_PERSIST|(LOOPBACK if source else 0)
            if not source and input_rate and input_rate!=rate:
                # 让共享模式引擎按输出设备格式重采样，不在 Python 中插值整个音轨。
                rate=int(input_rate)
                U.from_address(ptr.value+4).value=rate
                U.from_address(ptr.value+8).value=rate*stride
                flags |= 0x80000000 | 0x08000000  # AUTOCONVERTPCM | SRC_DEFAULT_QUALITY
            self.rate=rate
            # 只扩大回环的可用容量以跨过蓝牙唤醒，持续按事件取包，不等待填满。
            call(client,3,(I,U,L,L,P,P),0,flags,12000000 if source else 600000,0,ptr,None)
        finally:raw_ole.CoTaskMemFree(ptr)
        call(client,13,(P,),self.event)
        n=U()
        call(client,4,(P,),BYREF(n))
        self.capacity=n.value
        self.service=P()
        call(client,14,(P,P),guid(CAPTURE_CLIENT if source else RENDER_CLIENT),BYREF(self.service))
        ctx.callback(release,self.service)
        self.ctx=ctx
        self.started=False
        self.ctx.callback(self.stop)

    def start(self):
        call(self.client,10,())
        self.started=True

    def reset(self):
        self.stop()
        call(self.client,12,())

    def stop(self):
        if self.started:
            self.started=False
            try:call(self.client,11,())
            except OSError:pass

    def padding(self):
        size=U()
        call(self.client,6,(P,),BYREF(size))
        return size.value

    def read(self):
        import numpy as np
        count=U()
        call(self.service,5,(P,),BYREF(count))
        if not count.value:return None
        buf=P()
        flags=U()
        clock=c.c_ulonglong()
        hr=call(self.service,3,(P,P,P,P,P),BYREF(buf),BYREF(count),BYREF(flags),None,BYREF(clock))
        if hr==0x08890001:return None
        n=count.value
        try:
            if flags.value & SILENT:
                samples=np.zeros((n,2),dtype=np.float32)
            else:
                samples=np.frombuffer(c.string_at(buf,n*8),dtype="<f4").reshape(-1,2)
            return samples,flags.value,clock.value
        finally:
            call(self.service,4,(U,),n)

    def write(self,samples):
        import numpy as np
        data=np.ascontiguousarray(samples,dtype="<f4")
        if data.ndim!=2 or data.shape[1]!=2 or len(data)>self.capacity:
            raise ValueError("立体声缓冲区大小不匹配")
        n=len(data)
        if not n:return
        buffer=P()
        call(self.service,3,(U,P),n,BYREF(buffer))
        c.memmove(buffer,data.ctypes.data,n*8)
        call(self.service,4,(U,U),n,0)
