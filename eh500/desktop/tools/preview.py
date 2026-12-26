"""在屏幕外运行用户入口。无托盘、蓝牙、音频、网络或系统快捷键。"""
import sys
import tempfile
import time
import wave
from collections import deque
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import Qt,QPoint
from PySide6.QtGui import QPainter
from PySide6.QtTest import QTest
from device import State
from music_tuning import PEQ_PRESETS
from profiles import Settings,DEFAULT_CURVES,FLAT
from window import Window
from audio_link import AudioLink


def check_editor(win,output):
    m=win.music
    # 已经在运行的早期 0.3.0 只有普通预设。模拟这一目录，验证从同步页导入。
    pack=Path(__file__).resolve().parents[1]/"presets"/"EH500-Music-ASMR.json"
    ordinary={k:v for k,v in DEFAULT_CURVES.items() if k not in PEQ_PRESETS}
    before=m.current_curve()
    with patch.dict(DEFAULT_CURVES,ordinary,clear=True),patch("music.QFileDialog.getOpenFileName",return_value=(str(pack),"")):
        m.restore()
        assert m.cfg["curves"]==PEQ_PRESETS and m.current_curve()==before
        for name,curve in PEQ_PRESETS.items():
            m.options.group.button(m.options.values.index(name)).click()
            assert m.player.gains==m.route.gains==curve
        win.save()
    upgraded=Settings(win.folder)
    assert not upgraded["curves"] and upgraded["curve"]==m.current_curve()
    m.cfg["curves"]=upgraded["curves"]
    m.refresh()
    for name,focus,hint,slug in (("流行耐听",900,"深度降噪","pop"),
                                 ("星轨原声",1850,"日系流行","ost"),
                                 ("ASMR轻语",7350,"双耳低语","whisper")):
        m.options.group.button(m.options.values.index(name)).click()
        assert m.bands.isHidden() and not m.summary.isHidden() and hint in m.peq_hint.text()
        m.advanced.click()
        QTest.qWait(70)
        dlg=m.editor
        assert dlg.curve==DEFAULT_CURVES[name] and dlg.curve.hz[dlg.index]==focus
        assert dlg.grab().save(str(output/f"win11-{slug}.png"))
        dlg.cancel.click()
        assert m.current_curve()==m.player.gains==m.route.gains==DEFAULT_CURVES[name]
    original=DEFAULT_CURVES["自然人声"]
    m.choose("自然人声")
    m.advanced.click()
    QTest.qWait(70)
    dlg=m.editor
    assert not dlg.commit.isEnabled() and dlg.graph.engine.preamp_db<0
    dlg.tabs[6].click()
    assert dlg.index==6 and "1.00 dB" in dlg.total.text()
    dlg.gain_box.click()
    assert "-0.01 dB" in dlg.total.text()
    dlg.gain_box.click()
    start=dlg.graph.handle(6).toPoint()
    end=start+QPoint(14,-35)
    QTest.mousePress(dlg.graph,Qt.LeftButton,Qt.NoModifier,start)
    QTest.mouseMove(dlg.graph,end,12)
    QTest.mouseRelease(dlg.graph,Qt.LeftButton,Qt.NoModifier,end)
    assert dlg.curve.hz[6]>2000 and dlg.curve.db[6]>1
    dlg.reset_band.click()
    assert dlg.curve==dlg.start
    dlg.numbers["hz"].setValue(1890)
    dlg.sliders["q"].setValue(213)
    dlg.numbers["db"].setValue(2.50)
    assert m.route.gains==m.player.gains==win.cfg["curve"]==original
    assert dlg.curve.q[6]==2.13 and dlg.curve.db[6]==2.5
    QTest.qWait(40)
    assert dlg.grab().save(str(output/"win11-parametric.png"))
    dlg.live.click()
    assert m.route.gains==m.player.gains==dlg.curve and win.cfg["curve"]==original
    dlg.zero.click()
    QTest.qWait(50)
    assert m.route.gains.db==FLAT and win.cfg["curve"]==original
    dlg.revert.click()
    dlg.sliders["db"].setValue(180)
    QTest.keyClick(dlg,Qt.Key_Escape)
    QTest.qWait(40)
    assert m.editor is None and m.route.gains==m.player.gains==win.cfg["curve"]==original
    m.active.click()
    m.advanced.click()
    dlg=m.editor
    dlg.live.click()
    dlg.wheel_q(1)
    dlg.cancel.click()
    assert m.route.gains==m.player.gains==FLAT and not win.cfg["enabled"]
    m.advanced.click()
    dlg=m.editor
    dlg.numbers["hz"].setValue(1290)
    dlg.numbers["db"].setValue(1.68)
    dlg.numbers["q"].setValue(2.32)
    saved=dlg.curve
    dlg.commit.click()
    assert m.route.gains==m.player.gains==win.cfg["curve"]==saved and win.cfg["enabled"]
    assert m.bands.isHidden() and not m.summary.isHidden()
    with patch("music.QInputDialog.getText",return_value=("对照曲线",True)):
        m.save_button.click()
    win.save()
    saved_cfg=Settings(win.folder)
    assert saved_cfg["curves"]["对照曲线"]==saved_cfg["curve"]==saved
    m.choose("平直")
    assert m.route.gains==FLAT and not m.bands.isHidden()
    m.choose("对照曲线")
    assert m.route.gains==saved
    m.choose("自然人声")


def check_pipe(win):
    """内存管道代替系统蓝牙进程，检验命令队列和实际界面的回读时机。"""
    class Pipe:
        def __init__(self):
            self.writes=[]
            self.inbound=deque()
        def write(self,data):self.writes.append(data)
        def canReadLine(self):return bool(self.inbound)
        def readLine(self):return self.inbound.popleft()
    ctl=win.headset
    pipe=ctl.proc=Pipe()
    try:
        assert ctl.apply(mode=1,level=2,eq=1)
        assert pipe.writes==[b"mode 1 2\n"] and ctl.busy
        assert ctl.apply(eq=3)
        assert ctl.apply(eq=1) and ctl.merged==2
        pipe.inbound.append(b"12:00:00.123 RX seq=08 FE ms=20\n")
        ctl.receive(pipe)
        assert ctl.busy and win.current_mode.text()=="正常" and list(ctl.waits)==[20]
        pipe.inbound.append(b"@STATE 40 1 2 3 0 0 1\n")
        ctl.receive(pipe)
        assert win.current_mode.text()=="深度降噪" and win.music.hardware.currentText()=="经典 Hi-Fi"
        assert ctl.busy and pipe.writes[-1]==b"eq 1\n"
        pipe.inbound.append(b"@STATE 40 1 2 1 0 0 1\n")
        ctl.receive(pipe)
        assert not ctl.busy and win.music.hardware.currentText()=="均衡"
        assert win.actions[("eq",1)].isChecked()
        ctl.receive(Pipe())
        assert win.music.hardware.currentText()=="均衡"
        assert ctl.schedule("read")
        pipe.inbound.append(b"@STATE 40 1 2 254 0 0 1 rcsp 0.0.0.2\n")
        ctl.receive(pipe)
        assert win.current_mode.text()=="深度降噪" and win.modes.isEnabled()
        assert win.music.hardware.isHidden() and not win.music.hardware.isEnabled()
        assert win.music.readback.text()=="设备 EQ · FE" and "固件 0.0.2" in win.version.text()
        assert not win.actions[("eq",1)].isEnabled() and not ctl.apply(eq=1)
        assert ctl.apply(mode=3) and pipe.writes[-1]==b"mode 3 2\n"
        pipe.inbound.append(b"@STATE 40 3 2 254 0 0 1 rcsp 0.0.0.2\n")
        ctl.receive(pipe)
        assert win.current_mode.text()=="通透" and not ctl.busy
    finally:
        ctl.proc=None


def check(app,output):
    errors=[]
    def hook(kind,e,tb):
        sys.__excepthook__(kind,e,tb)
        errors.append(str(e))
    sys.excepthook=hook
    with tempfile.TemporaryDirectory(dir=output) as directory:
        temp=Path(directory)
        win=Window(temp,preview=True)
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.make_tray()
        win.resize(1320,836)
        win.show()
        QTest.qWait(1000)
        try:
            assert win.stage.viewer and win.stage.viewer.rootObject().property("loaded") and not win.stage.failed, "3D 模型未加载"
            win.zoom_in.click()
            QTest.qWait(200)
            assert abs(win.stage.viewer.rootObject().property("zoom")-1.1)<1e-6
            win.zoom_out.click()
            win.zoom_out.click()
            assert win.stage.zoom==90
            win.zoom_fit.click()
            assert win.stage.zoom==100
            assert not win.music.hardware.isEnabled() and win.headset.state is None
            win.headset.state=State.parse("@STATE 40 2 0 3 0 0 1")
            win.headset.updated.emit(win.headset.state)
            win.headset.progress.emit("已连接")
            assert win.music.hardware.currentText()=="经典 Hi-Fi"
            snapshot=AudioLink("AAC",("SBC","AAC","LDAC"),48000,48000,16,"耳机支持 LDAC，当前微软驱动未选用。")
            win.show_link(snapshot)
            assert win.link_fields["A2DP 已选编码"].text()=="AAC" and "AAC" in win.music.link_label.text()
            win.show_link(AudioLink(note="等待 EH500 立体声输出"))
            assert "AAC" not in win.music.link_label.text() and win.link_fields["驱动输入"].text()=="—"
            win.show_link(snapshot)
            assert win.music.player.auto_rate
            win.data_buttons["match_rate"].click()
            assert not win.music.player.auto_rate and "48 kHz" in win.music.file_format.text()
            win.music.global_toggle.click()
            assert win.cfg["global_output"] and win.music.route.global_output
            assert win.music.route.thread is None
            win.music.route_toggle.click()
            assert not win.music.global_toggle.isEnabled()
            win.music.route_toggle.click()
            assert win.music.global_toggle.isEnabled()
            assert not win.music.player.path and win.music.player.gains==FLAT
            for name,curve in DEFAULT_CURVES.items():
                group=win.music.options
                group.group.button(group.values.index(name)).click()
                assert win.music.current_curve()==curve==win.music.player.gains==win.music.route.gains
            win.music.active.click()
            assert win.music.player.gains==win.music.route.gains==FLAT
            win.music.active.click()
            assert win.music.player.gains==win.music.route.gains==win.music.current_curve()!=FLAT
            win.music.choose("ASMR助眠")
            bands=win.music.bands
            QTest.mouseClick(bands,Qt.LeftButton,Qt.NoModifier,QPoint(20,81))
            assert win.music.player.gains[0]==6
            QTest.keyClick(bands,Qt.Key_Down)
            assert win.music.player.gains[0]==5.9
            win.music.choose("自然人声")
            win.music.sleep.setCurrentIndex(1)
            win.music.deadline=time.monotonic()+10
            win.music.sleep_tick()
            assert .05<win.music.player.volume<.075
            win.music.deadline=time.monotonic()-1
            win.music.sleep_tick()
            assert win.music.player.volume==.25 and not win.music.sleep_timer.isActive()
            win.music.message.setText("输出仅限 EH500，打开文件后按播放。")
            sizes=[]
            for i in [1,0,2,3,4,5]:
                win.nav[i].click()
                QTest.qWait(920 if i in (0,1,2) else 100)
                assert win.stack.currentIndex()==i
                scroll=win.stack.currentWidget()
                sizes.append((i,scroll.horizontalScrollBar().maximum(),scroll.verticalScrollBar().maximum()))
                if i in (0,1,2):
                    image=win.grab()
                    v=win.stage.viewer
                    frame=v.grabFramebuffer()
                    assert not frame.isNull()
                    with QPainter(image) as p:
                        p.drawImage(v.rect().translated(v.mapTo(win,QPoint(0,0))),frame)
                    assert image.save(str(output/("win11-"+("sound","eq","device")[i]+".png")))
            check_pipe(win)
            win.nav[1].click()
            check_editor(win,output)
            wav=temp/"静音测试.wav"
            with wave.open(str(wav),"wb") as stream:
                stream.setnchannels(2)
                stream.setsampwidth(2)
                stream.setframerate(44100)
                stream.writeframes(bytes(44100*4))
            win.music.open([str(wav),str(wav)])
            assert win.music.player.state=="ready" and win.music.player.duration==1
            assert "44.1 kHz" in win.music.file_format.text()
            win.music.next.click()
            assert win.music.current==1 and win.music.player.state=="ready"
            win.music.seek.setValue(2500)
            win.music.jump()
            assert win.music.player.position==.25
            win.resize(950,600)
            QTest.qWait(840)
            win.stage.viewer.grabFramebuffer().save(str(output/"win11-stage-small.png"))
            win.data_buttons["live"].click()
            assert not win.stage.image.pixmap().isNull()
            a=win.stage.image.pixmap().height()
            win.zoom_in.click()
            assert win.stage.image.pixmap().height()>a
            QTest.mouseDClick(win.stage.image,Qt.LeftButton)
            assert win.stage.zoom==100
            narrow=[]
            for i in range(6):
                win.nav[i].click()
                QTest.qWait(25)
                narrow.append(win.stack.currentWidget().horizontalScrollBar().maximum())
            win.scenes.title.setText("夜间听歌")
            win.scenes.save()
            assert win.cfg["scenes"][0]["eq"]==3
            win.save()
            cfg=Settings(temp)
            assert cfg["curve"]==DEFAULT_CURVES["自然人声"] and cfg["scenes"]==win.cfg["scenes"]
            assert cfg["global_output"] and cfg["route"]
            assert not cfg["match_rate"]
            assert not win.headset.proc and not win.media.timer.isActive()
            win.headset.disconnect_device()
            assert not win.music.hardware.currentText()
            assert not errors,errors
            print("EH500 Connect | hidden test | 6 pages | 3D + fallback | PEQ + audition + cancel + presets | scroll",sizes,narrow)
            if any(x[1] for x in sizes) or any(narrow):raise AssertionError("页面宽度溢出")
        finally:
            win.shutdown()
            win.close()
            app.processEvents()
    (output/"ui-check.txt").write_text("PASS\n"+str(sizes)+"\n"+str(narrow),encoding="utf8")
    return 0
