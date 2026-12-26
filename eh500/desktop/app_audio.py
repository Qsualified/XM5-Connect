"""Windows 进程回环。仅加速独占虚拟线路的单个播放进程，多应用回到设备混音。"""
import ctypes as c
import os
import time
import threading
import struct
import numpy as np
import psutil
from comtypes import IUnknown, GUID, COMMETHOD, HRESULT, COMObject
from wasapi import (P,U,I,L,BYREF,check,call,release,guid,AUDIO_CLIENT,AudioStream,AudioContext,
                    EVENT_CALLBACK,LOOPBACK,kernel,CAPTURE_CLIENT,SESSIONS,playback_pids,endpoints)


class IAgile(IUnknown):
    _iid_=GUID("{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")
    _methods_=[]


class IComplete(IUnknown):
    _iid_=GUID("{41D949AB-9862-444A-80F6-C261334DA5EB}")
    _methods_=[COMMETHOD([],HRESULT,"ActivateCompleted",(["in"],P,"operation"))]


class Completion(COMObject):
    _com_interfaces_=[IComplete,IAgile]
    def __init__(self):
        self.done=threading.Event()

    def ActivateCompleted(self,operation):
        self.done.set()
        return 0


class ISessionNotification(IUnknown):
    _iid_=GUID("{641DD20B-4D41-49CC-ABA3-174B9477BB08}")
    _methods_=[COMMETHOD([],HRESULT,"OnSessionCreated",(["in"],P,"session"))]


class WakeOnSession(COMObject):
    _com_interfaces_=[ISessionNotification,IAgile]
    def __init__(self,ctx,manager):
        self.event=P(kernel.CreateEventW(None,0,0,None))
        if not self.event:raise c.WinError(c.get_last_error())
        self.lock=threading.Lock()
        ctx.callback(self.close)
        iface=self.QueryInterface(ISessionNotification)
        call(manager,6,(P,),iface)
        ctx.callback(call,manager,7,(P,),iface)

    def OnSessionCreated(self,session):
        with self.lock:
            if self.event:kernel.SetEvent(self.event)
        return 0

    def close(self):
        with self.lock:
            kernel.CloseHandle(self.event)
            self.event=None


class Blob(c.Structure):
    _fields_=[("size",U),("data",P)]


class Variant(c.Structure):
    _fields_=[("type",c.c_uint16),("reserved",c.c_uint16*3),("blob",Blob)]


activate=c.WinDLL("Mmdevapi").ActivateAudioInterfaceAsync
activate.argtypes=[c.c_wchar_p,P,P,P,P]
activate.restype=I


def process_client(ctx,pid):
    if pid<=0:raise ValueError("播放进程已停止")
    # Windows SDK AudioClientActivationParams.h：仅包含目标进程和子进程。
    args=(U*3)(1,pid,0)
    variant=Variant()
    variant.type=65  # VT_BLOB
    variant.blob=Blob(c.sizeof(args),c.cast(args,P))
    cb=Completion()
    iface=cb.QueryInterface(IComplete)
    operation=P()
    check(activate(r"VAD\Process_Loopback",guid(AUDIO_CLIENT),BYREF(variant),iface,
                   BYREF(operation)),"ActivateAudioInterfaceAsync")
    try:
        if not cb.done.wait(3):raise OSError("进程回环初始化超时")
        result=I()
        unknown=P()
        call(operation,3,(P,P),BYREF(result),BYREF(unknown))
        check(result.value,"进程回环")
        try:
            client=P()
            call(unknown,0,(P,P),guid(AUDIO_CLIENT),BYREF(client))
            ctx.callback(release,client)
            return client
        finally:release(unknown)
    finally:release(operation)


class ProcessStream(AudioStream):
    def __init__(self,ctx,endpoint,pid):
        if not endpoint.cable_input:raise ValueError("请选择 CABLE Input 立体声")
        self.ctx=ctx
        self.dev=ctx.device(endpoint.id)
        self.endpoint=endpoint
        self.rate=endpoint.rate
        self.client=process_client(ctx,pid)
        # 进程回环不提供 GetMixFormat。和专用输出采用相同的浮点立体声格式。
        fmt=c.create_string_buffer(struct.pack("<HHIIHHH",3,2,self.rate,self.rate*8,8,32,0))
        call(self.client,3,(I,U,L,L,P,P),0,EVENT_CALLBACK|LOOPBACK,12000000,0,fmt,None)
        self.event=P(kernel.CreateEventW(None,0,0,None))
        if not self.event:raise c.WinError(c.get_last_error())
        ctx.callback(kernel.CloseHandle,self.event)
        call(self.client,13,(P,),self.event)
        self.service=P()
        call(self.client,14,(P,P),guid(CAPTURE_CLIENT),BYREF(self.service))
        ctx.callback(release,self.service)
        self.started=False
        ctx.callback(self.stop)


def sole_player(active,own):
    others=active-{own}
    if len(others)==1:
        pid=next(iter(others))
        if pid>4:return pid
    return None


class ApplicationTap:
    """单进程优化只持续到路由改变，不保存音频，不能抓取整台计算机。"""
    def __init__(self,ctx,mix):
        self.mix=mix
        self.manager=ctx.activate(mix.dev,SESSIONS)
        self.volume=ctx.activate(mix.dev,"5cdf2c82-841e-4546-9722-0cf74078229a")
        self.other=[ctx.activate(ctx.device(e.id),SESSIONS) for e in endpoints() if e.id!=mix.endpoint.id]
        self.ctx=self.stream=self.pid=None
        self.next_poll=self.next_check=0.
        self.ready_at=0.
        self.wake=WakeOnSession(ctx,self.manager)
        self.checked=set()
        ctx.callback(self.close)

    def close(self):
        if self.ctx:self.ctx.close()
        self.ctx=self.stream=self.pid=None
        self.checked.clear()

    def eligible(self,pid):
        # 跨设备输出、音量或静音语义不能确认时采用 Windows 端点混音。
        mute=I()
        gain=c.c_float()
        call(self.volume,15,(P,),BYREF(mute))
        call(self.volume,9,(P,),BYREF(gain))
        if mute.value or gain.value<.99999:return False
        others=set().union(*(playback_pids(m) for m in self.other))-{os.getpid(),0}
        if pid in others:return False
        # 新进程出现在另一输出时才需枚举子进程，避免播放期间周期性停顿。
        if others-self.checked:
            if others.intersection(x.pid for x in psutil.Process(pid).children(recursive=True)):
                return False
        self.checked=others
        return True

    def update(self,now):
        if now<self.next_poll:return
        self.next_poll=now+(.025 if self.stream else .009)
        try:
            pid=sole_player(playback_pids(self.manager),os.getpid())
            if pid!=self.pid:
                self.close()
                self.next_check=0
            if not pid or now<self.next_check:return
            self.next_check=now+.025
            if not self.stream:
                # 尽早订阅。耗时的跨端点进程树核实在取首包之前完成。
                self.ctx=AudioContext().__enter__()
                self.stream=ProcessStream(self.ctx,self.mix.endpoint,pid)
                self.stream.start()
                self.pid=pid
                # Windows 刚通知新会话时，头一个 10 ms 包可能已经混出。
                # 留给设备混音覆盖首音。播放程序有静音预卷时才允许进程流抢先发送。
                self.ready_at=time.monotonic()+.100
            if not self.eligible(pid):
                self.close()
                self.next_poll=now+.3
                return
        except (OSError,ValueError,psutil.Error):
            self.close()
            self.next_poll=now+2

    def first(self):
        if self.stream:
            for _ in range(12):
                packet=self.stream.read()
                if packet is None:break
                if np.any(packet[0]):
                    if time.monotonic()>=self.ready_at:return self.stream,packet
                    self.close()
                    self.next_poll=time.monotonic()+.25
                    break
        packet=self.mix.read()
        if packet is not None and np.any(packet[0]):
            # 不在歌曲中间抢到快路径，确保开头已经从普通混音送出后不会重复。
            self.close()
            return self.mix,packet
        return self.mix,None
