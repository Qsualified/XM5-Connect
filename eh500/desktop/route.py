"""已选择的虚拟输出到 EH500。音频线程不等待蓝牙控制。"""
from collections import deque
import ctypes as c
from dataclasses import dataclass
import threading
import time
import numpy as np
from local_eq import Eq10
from peak_guard import PeakGuard
from profiles import FLAT
from wasapi import AudioContext, AudioStream, endpoints, kernel, P, DISCONTINUITY
from default_output import borrow_outputs
try:
    from app_audio import ApplicationTap
except (ImportError,OSError,AttributeError):
    ApplicationTap=None


def select_route(outputs, target=None, cable_id=None):
    cables=[e for e in outputs if e.cable_input and (not cable_id or e.id==cable_id)]
    sinks=[e for e in outputs if e.eh500 and (not target or e.id==target)]
    if len(cables)!=1:raise LookupError("等待 VB-CABLE 专用输出")
    if len(sinks)!=1:raise LookupError("等待 EH500 立体声输出")
    return cables[0],sinks[0]


@dataclass(frozen=True)
class Status:
    label:str
    rate:int=0
    packets:int=0
    p95:float=0
    pending:float=0
    max_delay:float=0
    drops:int=0
    gaps:int=0
    corrections:int=0
    latency:float=0
    empty_output:int=0
    source_breaks:int=0


class LiveEQ:
    """按 WASAPI 包处理，避免本地播放器的解码队列和大块缓冲。"""
    def __init__(self,rate,gains):
        self.rate=rate
        self.eq=Eq10(rate,gains,compensate=True)
        self.limiter=PeakGuard(rate)
        self.times=deque(maxlen=512)
        self.packets=0

    def process(self,block,gains):
        t=time.perf_counter_ns()
        self.eq.set_gains(gains)
        dry=self.eq.is_passthrough
        filtered=self.eq.process(block)
        result=self.limiter.feed(filtered,active=not(dry and self.eq.is_passthrough))
        self.times.append((time.perf_counter_ns()-t)/1e6)
        self.packets+=1
        return result.astype(np.float32,copy=False)


class BoundedQueue:
    """保持短队列。两个设备时钟缓慢漂移时只在信号平缓处调整一帧。"""
    def __init__(self,rate,wake_seconds=0.):
        self.rate=rate
        self.data=np.empty((0,2),dtype=np.float32)
        # 冷唤醒期间已进来的首段按原速保留。输出已有 46 ms 时仍可能到达一个
        # 完整的 10 ms 包，保护阈值要留出这段波动，不额外预填音频。
        self.wake=round(min(1.,wake_seconds)*rate) if wake_seconds>.020 else 0
        self.limit=round(rate*.065)+self.wake
        self.center=round(rate*.025)+self.wake
        self.mean=self.center
        self.baseline=None
        self.frames=0
        self.last_adjustment=0
        self.drops=self.corrections=0

    def append(self,block,padding):
        if not len(block):return
        length=len(self.data)+padding+len(block)
        self.mean+=.025*(length-self.mean)
        self.frames+=len(block)
        # 设备周期的相位因连接而变，先测稳定水位，避免固定水位导致持续删样。
        if self.baseline is None and self.frames>=self.rate:
            # 冷恢复后稳定在 46 ms 的实测会话不属于时钟漂移。
            self.baseline=min(.048*self.rate+self.wake,max(.018*self.rate,self.mean))
        if length>self.limit:
            # 调度长时间停顿时丢弃积压，不让延迟持续增长。
            data=np.concatenate((self.data,block))
            keep=max(0,self.center-padding)
            self.drops+=max(0,len(data)-keep)
            self.data=data[-keep:].copy() if keep else data[:0]
            ramp=min(len(self.data),round(self.rate*.003))
            self.data[:ramp]*=np.linspace(0.,1.,ramp)[:,None]
            self.mean=self.center
            self.baseline=None
            self.frames=self.last_adjustment=0
            return
        if (self.baseline is not None and len(block)>=64 and abs(self.mean-self.baseline)>.007*self.rate
                and self.frames-self.last_adjustment>=self.rate*.2):
            # 仅在水位接近边界时校正，最多每 200 ms 一次，调度造成的整包相移不连续改样。
            if .017*self.rate<self.mean<.049*self.rate+self.wake:
                self.baseline=self.mean
                self.data=np.concatenate((self.data,block))
                return
            self.last_adjustment=self.frames
            # 左右选同一调整点，避免声像漂移。
            remove=self.mean>self.baseline
            step=2 if remove else 1
            edge=block[step:]-block[:-step]
            i=int(np.argmin(np.sum(edge*edge,axis=1)))+1
            if remove:block=np.concatenate((block[:i],block[i+1:]))
            else:block=np.concatenate((block[:i],(block[i-1:i]+block[i:i+1])*.5,block[i:]))
            self.corrections+=1
        self.data=np.concatenate((self.data,block))

    def take(self,n):
        out=self.data[:n]
        self.data=self.data[len(out):]
        return out


class MusicRoute:
    def __init__(self):
        self.gains=FLAT
        self.status=Status("未启用")
        self.thread=None
        self.stop=threading.Event()
        self.target=None
        self.cable=None
        self.global_output=False
        self.reconfigure=threading.Event()
        self.fast=True
        self.tap=None
        self.guard=None
        self.managed=False

    def enable(self,value):
        if self.thread and self.thread.is_alive():
            if value and not self.stop.is_set():return
            self.stop.set()
            self.thread.join(3)
            if self.thread.is_alive():
                self.status=Status("正在释放输出，请稍后再试")
                return
        if value:
            self.stop=threading.Event()
            self.status=Status("正在检查专用输出")
            self.thread=threading.Thread(target=self.run,name="EH500 Music",daemon=True)
            self.thread.start()
        else:
            self.status=Status("未启用")

    def run(self):
        while not self.stop.is_set():
            try:
                self.reconfigure.clear()
                self.tap=self.guard=None
                self.managed=False
                src,dest=select_route(endpoints(),self.target,self.cable)
                self.target,self.cable=dest.id,src.id
                self.stream(src,dest)
            except (LookupError,OSError,ValueError) as exc:
                self.status=Status(str(exc))
                self.stop.wait(3)
            except Exception as exc:
                self.status=Status("专用输出已停止  "+str(exc))
                return

    def stream(self,src,dest):
        with AudioContext() as ctx:
            if not self.global_output and src.id in ctx.defaults().values():
                raise OSError("CABLE 已是默认输出，请开启全局播放或恢复 EH500")
            capture=AudioStream(ctx,src,source=True)
            rate=capture.rate
            output=AudioStream(ctx,dest,input_rate=rate)
            # 冷启动曾阻塞 515 ms。用全零预热，短暂停保留输出，长时间闲置则释放。
            idle=np.zeros((min(output.capacity,round(rate*.014)),2),np.float32)
            output.write(idle)
            output.start()
            capture.start()
            if self.fast and ApplicationTap:
                try:self.tap=ApplicationTap(ctx,capture)
                except OSError:self.tap=None
            if self.global_output and not self.stop.is_set():
                self.guard=ctx.enter_context(borrow_outputs(dest.id,src.id))
            warm_until=time.monotonic()+15
            next_check=0.
            while not self.stop.is_set() and not self.reconfigure.is_set():
                if output.started and time.monotonic()>=warm_until:output.reset()
                if self.tap:self.tap.update(time.monotonic())
                events=[capture.event]
                if self.tap:events.append(self.tap.wake.event)
                if self.tap and self.tap.stream:events.append(self.tap.stream.event)
                if output.started:events.append(output.event)
                handles=(P*len(events))(*events)
                event=kernel.WaitForMultipleObjects(len(events),handles,0,12 if self.tap else 120)
                if event==0xffffffff:raise c.WinError(c.get_last_error())
                if self.tap and event==1:
                    self.tap.next_poll=0
                    self.tap.update(time.monotonic())
                    if not self.tap.stream:self.tap.next_poll=0
                if time.monotonic()>=next_check:
                    self.check_outputs(capture,output)
                    label="全局播放就绪  ·  EH500" if self.managed else (
                        "等待 EH500 成为默认播放设备" if self.global_output else "就绪，等待 CABLE Input 播放")
                    self.status=Status(label,rate)
                    next_check=time.monotonic()+.5
                source,packet=self.tap.first() if self.tap else (capture,capture.read())
                if not packet or not np.any(packet[0]):
                    if output.started:
                        need=len(idle)-output.padding()
                        if need>0:output.write(idle[:need])
                    continue
                self.forward(source,output,packet)
                if self.tap:self.tap.close()
                warm_until=time.monotonic()+15
                next_check=0.

    def check_outputs(self,source,sink):
        if not source.ctx.is_active(source.dev) or not sink.ctx.is_active(sink.dev):
            raise OSError("专用音频设备已断开")
        if self.guard and self.guard.poll() not in (None,0):
            raise OSError("自动切换默认输出失败")
        defaults=source.ctx.defaults()
        self.managed=all(defaults[k]==source.endpoint.id for k in ("0/0","0/1"))
        if not self.global_output and source.endpoint.id in defaults.values():
            raise OSError("CABLE 已是默认输出，请开启全局播放或恢复 EH500")

    def forward(self,source,sink,first):
        rate=source.rate
        processor=LiveEQ(rate,self.gains)
        handles=(P*2)(source.event,sink.event)
        # 进程回环与设备唤醒的相位不同，14 ms 在实测中有断续，保留两周期。
        fast=self.tap is not None and self.tap.stream is source
        prefill=min(sink.capacity,round(rate*(.020 if fast else .014)))
        period=round(rate*.010)
        need=prefill-sink.padding()
        if need>0:sink.write(np.zeros((need,2),np.float32))
        t=time.monotonic()
        if not sink.started:sink.start()
        wake=time.monotonic()-t
        fifo=BoundedQueue(rate,wake)
        warm_at=time.monotonic()
        gaps=empty_output=source_breaks=0
        last_audio=last_update=time.monotonic()
        pending=maximum=0.
        worst_age=0.
        packet=first
        while not self.stop.is_set() and not self.reconfigure.is_set():
            now=time.monotonic()
            if now-last_audio>1.5:return
            if fast:
                # 混音线路落后约四个包。持续排空，故障或多应用加入时只留一条通道。
                for _ in range(128):
                    if self.tap.mix.read() is None:break
                self.tap.update(now)
                if self.tap.stream is not source:
                    source=self.tap.mix
                    self.tap.close()
                    handles=(P*2)(source.event,sink.event)
                    fast=False
                    packet=None
            padding=sink.padding()
            starved=not padding and now-last_audio<.025
            for _ in range(12):
                if packet is None:packet=source.read()
                if packet is None:break
                data,flags,stamp=packet
                packet=None
                if stamp and not (flags&4):
                    age=(time.perf_counter_ns()/100-stamp)/10000
                    if 0<=age<10000:
                        worst_age=max(worst_age,age)
                        if age>80+(fifo.wake*1000/rate if now-warm_at<1 else 0):
                            fifo.drops+=len(data)
                            continue
                if np.any(data):
                    if processor.packets and (starved or flags&DISCONTINUITY):
                        gaps+=1
                        empty_output+=int(starved)
                        source_breaks+=int(bool(flags&DISCONTINUITY))
                    starved=False
                    last_audio=now
                block=processor.process(data,self.gains)
                if not np.isfinite(block).all():raise ValueError("检测到无效音频，转发已停止")
                fifo.append(block,padding)
            if now-last_audio>.025 and not len(fifo.data):
                # 应用暂停后回环可能不再送包，排空滤波尾部。
                if len(processor.limiter.tail):
                    fifo.append(processor.limiter.flush().astype(np.float32),padding)
            free=sink.capacity-padding
            if free and len(fifo.data):
                block=fifo.take(free)
                sink.write(block)
                padding+=len(block)
            if not padding and now-last_audio>.03:
                fill=min(period,sink.capacity)
                sink.write(np.zeros((fill,2),np.float32))
            pending=(padding+len(fifo.data))*1000/rate
            maximum=max(maximum,pending)
            if now-last_update>.5:
                self.check_outputs(source,sink)
                label=("全局播放" if self.managed else "应用输出")+("  ·  低延迟" if fast else "  ·  设备混音")
                self.status=Status(label+"  →  EH500",rate,processor.packets,
                           float(np.percentile(processor.times,95)) if processor.times else 0.,
                           pending,maximum,fifo.drops,gaps,fifo.corrections,worst_age,
                           empty_output,source_breaks)
                last_update=now
            event=kernel.WaitForMultipleObjects(2,handles,0,70)
            if event==0xffffffff:raise c.WinError(c.get_last_error())
