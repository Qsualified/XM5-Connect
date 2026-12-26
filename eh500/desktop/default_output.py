"""仅借用原本发往 EH500 的普通和多媒体播放角色。父进程退出后独立恢复。"""
import ctypes as c
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import time

from wasapi import AudioContext,I,call,endpoints

ROLES=("0/0","0/1")


class PlaybackLease:
    def __init__(self,headphones,cable):
        self.headphones=headphones
        self.cable=cable
        self.owned=set()
        self.manual=False

    def update(self,read,change):
        now=read()
        if self.owned:
            if any(now[k]!=self.cable for k in self.owned):
                # Windows 可能只改了一个角色。保留手动选择并退还另一角色。
                self.manual=True
                self.restore(read,change)
            return
        if self.manual or any(now[k]!=self.headphones for k in ROLES):return
        self.owned=set(ROLES)
        try:
            for key in ROLES:
                current=read()[key]
                if current==self.cable:continue
                if current!=self.headphones:raise RuntimeError("默认输出已被手动切换")
                change(key,self.cable)
            after=read()
            if any(after[k]!=self.cable for k in ROLES):
                raise RuntimeError("Windows 未接受播放设备切换")
        except Exception:
            self.restore(read,change)
            raise

    def restore(self,read,change):
        # 只写回仍指向本次 CABLE 的角色。永远不主动选择扬声器或麦克风。
        failures=[]
        for key in sorted(self.owned):
            try:
                if read()[key]==self.cable:
                    change(key,self.headphones)
                if read()[key]==self.cable:raise OSError("播放设备尚未恢复")
                self.owned.remove(key)
            except OSError as exc:failures.append(exc)
        if failures:raise failures[0]


def serve(headphones,cable):
    from threading import Event,Thread
    valid=endpoints()
    if not any(e.id==headphones and e.eh500 for e in valid) or not any(
            e.id==cable and e.cable_input for e in valid):
        raise RuntimeError("指定的立体声输出已断开")
    stop=Event()
    def wait_for_parent():
        try:
            os.read(sys.stdin.fileno(),1)
        finally:stop.set()
    Thread(target=wait_for_parent,daemon=True).start()
    lease=PlaybackLease(headphones,cable)
    with AudioContext() as ctx:
        dest,src=ctx.device(headphones),ctx.device(cable)
        policy=ctx.create("870af99c-171d-4f9e-af0d-e63df40c2bc9","f8679f50-850a-41cf-9c72-430f290290c8")
        def change(key,target):
            call(policy,13,(c.c_wchar_p,I),target,int(key[-1]))
        try:
            while not stop.is_set() and ctx.is_active(dest) and ctx.is_active(src):
                lease.update(ctx.defaults,change)
                if lease.manual:break
                stop.wait(.45)
        finally:
            for i in range(4):
                try:
                    lease.restore(ctx.defaults,change)
                    break
                except OSError:
                    if i==3:raise
                    time.sleep(.25)
    return 0


@contextmanager
def borrow_outputs(headphones,cable):
    # 标准输入由父进程独占。即使主窗口异常结束，管道关闭也会通知恢复。
    helper=subprocess.Popen([sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),
                             "--watch",headphones,cable],stdin=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        yield helper
    finally:
        helper.stdin.close()
        try:code=helper.wait(timeout=2.5)
        except subprocess.TimeoutExpired as exc:
            raise OSError("Windows 仍在恢复默认播放设备") from exc
        if code:raise OSError("自动切换未完成，请在 Windows 核对默认播放设备")


if __name__=="__main__":
    if len(sys.argv)!=4 or sys.argv[1]!="--watch":raise SystemExit(2)
    try:
        raise SystemExit(serve(*sys.argv[2:]))
    except Exception:
        import traceback
        with (Path(os.environ["LOCALAPPDATA"])/"EH500 Connect"/"error.log").open("a",encoding="utf8") as f:
            traceback.print_exc(file=f)
        raise SystemExit(1)
