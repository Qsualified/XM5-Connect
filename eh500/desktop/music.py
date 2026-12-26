"""均衡器与用户选择的本地播放列表。"""
from pathlib import Path
import time
import numpy as np
from PySide6.QtCore import Qt,QTimer,QUrl,QSignalBlocker
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QFileDialog,QInputDialog,QMessageBox,QSlider,QMenu,QSizePolicy)
from device import EQ
from widgets import label,row,button,card,Bands
from studio import Chips,Toggle,DropChoice
from profiles import FLAT,DEFAULT_CURVES,apo_text,save_json,load_export,export_curves,valid_name
from music_tuning import FREQUENCIES,Parametric
from parametric import Editor,ResponseGraph,level
from local_eq import BASE_RATE,LocalEqPlayer,Eq10
from route import MusicRoute

AUDIO_EXTS={".flac",".mp3",".m4a",".opus",".ogg",".wav",".aac",".alac",".aiff",".wma",".ape"}


PRESET_TIPS={
    "平直":"全部归零，保留耳机原声。",
    "自然人声":"轻收低频，突出 1 至 2 kHz 的人声。",
    "温暖低频":"提升 62 Hz 附近，增加低频厚度。",
    "清透器乐":"轻抬 4 至 8 kHz，突出器乐细节。",
    "ASMR助眠":"减轻碰麦和高频摩擦声，保留耳语和左右定位。",
    "流行耐听":"适合蓝牙「均衡」与深度降噪。轻收低频，稍微突出歌声。",
    "星轨原声":"适合游戏原声与日系流行。保留鼓点，让密集伴奏里的歌声更清楚。",
    "ASMR轻语":"适合双耳低语和轻敲。轻收碰麦声和齿音，保留左右位置与细节。",
}


def clock(seconds):
    m,s=divmod(max(0,int(seconds)),60)
    return f"{m}:{s:02}"


def slider(limit=100):
    s=QSlider(Qt.Horizontal)
    s.setRange(0,limit)
    s.setFixedHeight(25)
    return s


class Music:
    def __init__(self,window,layout):
        self.win=window
        self.cfg=window.cfg
        self.player=LocalEqPlayer(window)
        self.player.auto_rate=self.cfg["match_rate"]
        self.route=MusicRoute()
        self.route.global_output=self.cfg["global_output"]
        self.route_timer=QTimer(window,interval=800)
        self.route_timer.timeout.connect(self.update_route)
        self.route_rate=0
        self.editor=None
        self.peq=None
        self.paths=[]
        self.current=0
        self.generation=0
        self.fade=1.
        self.deadline=None
        self.sleep_timer=QTimer(window,interval=200)
        self.sleep_timer.timeout.connect(self.sleep_tick)
        self.hardware=Chips(EQ)
        self.hardware.picked.connect(lambda code:window.write(eq=code))
        self.hardware.setToolTip("应用到 EH500，影响所有音源。只在耳机回读后确认。")
        self.readback=label("等待连接")
        box=card(layout,"耳机预设",self.readback)
        box.addWidget(self.hardware)
        self.hardware_note=label("新版耳机预设请在 SIMGOT Control 中修改。下方十段均衡只调节电脑播放。","foot",True)
        self.hardware_note.hide()
        box.addWidget(self.hardware_note)
        box=card(layout)
        self.route_toggle=window.switch(box,"route","EH500 音频转发",self.toggle_route)
        self.global_toggle=window.switch(box,"global_output","自动接管全局播放",self.toggle_global)
        self.route_status=label("正在检查设备","gain",True)
        self.route_stats=label("","foot",True)
        box.addWidget(self.route_status)
        self.link_label=label("A2DP  ·  等待读取","artistLine",True)
        self.link_label.setToolTip("设备页可查看已选编码、支持列表与 Windows 输出格式。转发采样率取自应用回环或设备混音。")
        self.codec=""
        box.addWidget(self.link_label)
        box.addWidget(self.route_stats)
        box.addLayout(row(button("游戏和影音如何接入",self.route_help,"more"),None,
                          button("音量合成器",lambda:QDesktopServices.openUrl(QUrl("ms-settings:apps-volume")))))
        self.active=Toggle("十段均衡器")
        self.active.setChecked(self.cfg["enabled"])
        self.active.toggled.connect(self.apply)
        box=card(layout,"十段均衡器",self.active)
        self.eq_kind=label("","foot")
        self.advanced=button("参数均衡",self.edit_parameters)
        self.advanced.setToolTip("调节十个频点、Q 值和增益，查看实际叠加曲线")
        box.addLayout(row(self.eq_kind,None,self.advanced,
                          button("重置",lambda:self.choose("平直"),"more"),space=14))
        self.options=Chips({})
        self.options.picked.connect(self.choose)
        self.refresh()
        box.addWidget(self.options)
        self.bands=Bands(FREQUENCIES)
        self.plot_hz=np.exp(np.interp(np.linspace(0,9,217),np.arange(10),np.log(FREQUENCIES)))
        self.bands.changed.connect(self.apply)
        box.addWidget(self.bands)
        self.summary=ResponseGraph(compact=True)
        self.summary.setFixedHeight(191)
        box.addWidget(self.summary)
        self.peq_hint=label("总曲线不含前级。选择平直或普通预设可返回十段滑杆。","foot",True)
        box.addWidget(self.peq_hint)
        self.show_curve(self.cfg["curve"])
        self.preamp=label("","foot")
        self.save_button=button("保存为预设",lambda:self.save(),"primary")
        box.addLayout(row(self.preamp,None,self.save_button))
        box=card(layout,"本地播放",button("打开音乐",self.browse,"more"))
        self.track=label("选择或拖入音乐文件","songTitle")
        self.track.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.count=button("",self.show_list,"more")
        self.count.setAccessibleName("当前播放列表")
        self.count.hide()
        box.addLayout(row(self.track,None,self.count))
        self.track.setMinimumWidth(115)
        box.itemAt(1).layout().setStretch(0,1)
        self.seek=slider(10000)
        self.elapsed=label("0:00","foot")
        self.remaining=label("0:00","foot")
        self.seek.sliderReleased.connect(self.jump)
        self.seek.actionTriggered.connect(self.seek_action)
        self.seek.setAccessibleName("播放进度")
        self.seek.sliderMoved.connect(lambda pos:self.elapsed.setText(clock(self.player.duration*pos/10000)))
        box.addLayout(row(self.elapsed,self.seek,self.remaining))
        self.volume=slider()
        self.volume.setValue(self.cfg["volume"])
        self.volume.setAccessibleName("播放器音量")
        self.volume.setMaximumWidth(104)
        self.volume.valueChanged.connect(self.gain)
        self.level=label("","foot")
        self.gain(self.volume.value())
        self.prev=button("上一首",lambda:self.skip(-1))
        self.play=button("播放",self.toggle,"primary")
        self.next=button("下一首",lambda:self.skip(1))
        self.stop=button("停止",self.player.stop)
        box.addLayout(row(self.prev,self.play,self.next,self.stop,self.volume,self.level,space=5))
        self.message=label("输出仅限 EH500，打开文件后按播放。","foot",True)
        box.addWidget(self.message)
        window.switch(box,"match_rate","自动匹配音源采样率",self.set_match_rate)
        self.file_format=label("","foot",True)
        self.file_format.setToolTip("仅影响本地文件。第三方应用按实际回环采样率处理，Windows 仍可能进行混音和重采样。")
        box.addWidget(self.file_format)
        self.sleep=DropChoice()
        for minutes in [0,15,30,45,60,90,120]:
            self.sleep.addItem(f"{minutes} 分钟" if minutes else "关闭",minutes)
        self.sleep.currentIndexChanged.connect(self.sleep_change)
        self.countdown=label("最后 20 秒淡出","foot")
        box.addLayout(row(label("睡眠定时","artistLine"),None,self.countdown,self.sleep))
        self.loop=DropChoice()
        self.loop.addItems(["顺序播放","列表循环","单曲循环"])
        box.addLayout(row(label("播放顺序","artistLine"),None,self.loop))
        self.player.positionChanged.connect(self.position)
        self.player.stateChanged.connect(self.update)
        self.player.rateChanged.connect(lambda:self.update(self.player.state))
        self.player.error.connect(self.error)
        self.update("empty")
        self.apply()
        box=card(layout,"导出参数")
        box.addWidget(label("EH500 音频转发已内置调音算法，无需导出。已有其他均衡处理时，避免多次叠加。","note",True))
        box.addWidget(button("导出 Equalizer APO 配置",self.export_apo))
        self.toggle_route(self.cfg["route"])

    def close(self):
        if self.editor:self.editor.reject()
        self.route_timer.stop()
        self.route.enable(False)
        self.sleep_timer.stop()
        self.player.close()

    def route_help(self):
        QMessageBox.information(self.win,"全局播放 · EH500",
            "1. 连接 EH500，将它设为 Windows 默认播放设备。打开音频转发和全局播放。就绪后，普通和多媒体输出会临时切到 CABLE Input，只转发到 EH500。通话和麦克风保持原样。\n\n"
            "2. 游戏、B 站、浏览器、音乐软件选择「系统默认」，使用共享模式。如果声音仍走旧设备，重新打开对应应用。独占输出、受保护内容和指定了其他声卡的应用可能绕过处理。\n\n"
            "3. 关闭十段均衡器可对比原声。关闭全局播放或退出会归还仍由软件接管的默认输出。若手动切换声卡，软件会让出控制。\n\n"
            "只想处理指定应用时关闭全局播放，在音量合成器中单独选 CABLE Input（不要选 16ch）。固定到该线路的应用在转发停止后会静音。")

    def toggle_global(self,value):
        self.route.global_output=value
        if not self.win.preview and self.cfg["route"]:
            self.route.reconfigure.set()
        self.update_route()

    def toggle_route(self,value):
        self.global_toggle.setEnabled(value)
        if not self.win.preview:
            self.route.enable(value)
            self.route_timer.start()
        self.update_route()

    def update_route(self):
        status=self.route.status
        if self.win.preview:
            self.route_status.setText("界面预览，未启用实时转发")
        else:self.route_status.setText(status.label)
        if status.packets:
            self.route_stats.setText(
                f"处理 P95 {status.p95:.2f} ms   ·   排队 {status.pending:.0f} ms   ·   间断 {status.gaps} 次"
                + (f"   ·   丢弃 {status.drops} 帧" if status.drops else ""))
        elif self.cfg["route"]:
            self.route_stats.setText("游戏、B 站和浏览器等使用系统默认输出，保持本应用运行。"
                if self.cfg["global_output"] else "指定应用可选 CABLE Input（不带 16ch），仅转发到 EH500。")
        else:self.route_stats.setText("如需直接播放，请把固定到 CABLE 的应用切回系统默认。")
        if self.route_rate!=status.rate:
            self.route_rate=status.rate
            self.show_codec(self.codec)
            self.describe()

    def show_codec(self,codec):
        self.codec=codec
        text="A2DP  ·  "+(codec or "未确认")
        if self.route_rate:
            text+=f"      转发  ·  {self.route_rate/1000:g} kHz"
        self.link_label.setText(text)

    def set_match_rate(self,value):
        self.player.auto_rate=value
        self.show_file_format()
        if self.player.state in ("playing","paused"):
            self.win.notify("下次开始播放或切歌时应用采样率设置")

    def show_file_format(self):
        info=[]
        if self.player.source_rate:
            info.append(f"音源 {self.player.source_rate/1000:g} kHz")
        if self.player.state in ("playing","paused"):
            info.append(f"本地处理 {self.player.sample_rate/1000:g} kHz")
        elif self.player.auto_rate:
            info.append("自动匹配，优先回退到 48 kHz")
        else:
            info.append("以 48 kHz 为基准")
        self.file_format.setText("   →   ".join(info))

    def refresh(self):
        self.options.rebuild({k:k for k in {**DEFAULT_CURVES,**self.cfg["curves"]}},self.menu)
        for i,name in enumerate(DEFAULT_CURVES):
            self.options.group.button(i).setToolTip(PRESET_TIPS[name])

    def gain(self,value):
        self.level.setText(str(value)+"%")
        self.player.set_volume(value*self.fade/100)
        self.cfg["volume"]=value
        self.win.save_later()

    def sleep_change(self):
        minutes=self.sleep.currentData()
        self.deadline=time.monotonic()+60*minutes if minutes else None
        if minutes:
            self.sleep_timer.start()
            self.sleep_tick()
        else:
            self.sleep_timer.stop()
            self.fade=1.
            self.player.set_volume(self.volume.value()/100)
            self.countdown.setText("最后 20 秒淡出")

    def sleep_tick(self):
        if self.deadline is None:return
        left=self.deadline-time.monotonic()
        if left<=0:
            self.player.stop()
            self.sleep.setCurrentIndex(0)
            self.message.setText("定时结束，已停止本地播放。")
            return
        self.countdown.setText("剩余 "+clock(left))
        value=min(1.,left/20)**2
        if value!=self.fade:
            self.fade=value
            self.player.set_volume(self.volume.value()*self.fade/100)

    def choose(self,name):
        self.show_curve(({**DEFAULT_CURVES,**self.cfg["curves"]})[name])
        with QSignalBlocker(self.active):self.active.setChecked(True)
        self.apply()

    def show_curve(self,curve):
        custom=isinstance(curve,Parametric)
        self.peq=curve if custom else None
        if not custom:self.bands.set_values(curve)
        self.bands.setVisible(not custom)
        self.summary.setVisible(custom)
        self.peq_hint.setVisible(custom)
        self.eq_kind.setText("参数均衡  ·  10 段" if custom else "电脑播放  ·  ±6 dB")
        self.advanced.setText("编辑参数" if custom else "参数均衡")

    def current_curve(self):
        return self.peq or tuple(self.bands.values)

    def rate(self):
        if self.player.state in ("playing","paused"):return self.player.sample_rate
        return self.route_rate or BASE_RATE

    def edit_parameters(self):
        if self.editor:
            self.editor.raise_()
            return
        dlg=self.editor=Editor(self.win,self.current_curve(),self.rate(),self.options.selected,self.active.isChecked())
        if self.win.preview:dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.preview.connect(self.send_curve)
        dlg.finished.connect(self.end_edit)
        dlg.open()

    def end_edit(self,result):
        dlg,self.editor=self.editor,None
        if result==Editor.Accepted and dlg.commit.isEnabled():
            self.show_curve(dlg.curve)
            with QSignalBlocker(self.active):self.active.setChecked(True)
            self.apply()
            self.win.notify("参数已应用到电脑，可另存为预设")
        else:self.send_curve(self.current_curve() if self.active.isChecked() else FLAT)
        dlg.deleteLater()

    def send_curve(self,curve):
        self.player.set_gains(curve)
        self.route.gains=curve

    def apply(self,*_):
        gains=self.current_curve()
        enabled=self.active.isChecked()
        self.cfg.update(curve=gains,enabled=enabled)
        self.send_curve(gains if enabled else FLAT)
        curves={**DEFAULT_CURVES,**self.cfg["curves"]}
        self.options.select(next((k for k,v in curves.items() if v==gains),None))
        self.describe()
        self.win.save_later()

    def describe(self):
        rate=self.rate()
        if self.editor:self.editor.set_rate(rate)
        if self.peq:
            self.summary.set_curve(self.peq,rate)
            eq=self.summary.engine
            if max(self.peq.hz)*2>=rate:
                hint="部分频点超出当前采样率，已跳过这些段。"
            elif self.options.selected in PRESET_TIPS:
                hint=PRESET_TIPS[self.options.selected]+"图中未计前级。"
            else:
                hint="总曲线不含前级。选择平直或普通预设可返回十段滑杆。"
            self.peq_hint.setText(hint)
        else:
            eq=Eq10(rate,self.current_curve(),compensate=True)
            self.bands.set_response(level(eq.frequency_response(self.plot_hz,preamp=False)))
        if self.active.isChecked():
            self.preamp.setText(f"前级 {eq.preamp_db:.1f} dB   ·   {rate/1000:g} kHz")
        else:
            self.preamp.setText("已旁路，保留曲线")

    def menu(self,key,point):
        if key is None:
            self.save()
            return
        m=QMenu(self.win)
        m.addAction("另存当前曲线",lambda:self.save())
        if key not in DEFAULT_CURVES:
            m.addAction("用当前曲线覆盖",lambda:self.replace(key))
            m.addAction("重命名",lambda:self.save(key))
            m.addAction("删除预设",lambda:self.remove(key))
        m.exec(point)
        m.deleteLater()

    def replace(self,key):
        if QMessageBox.question(self.win,"覆盖预设",f"用当前曲线覆盖「{key}」？")==QMessageBox.Yes:
            self.cfg["curves"][key]=self.current_curve()
            self.apply()

    def remove(self,key):
        if QMessageBox.question(self.win,"删除预设",f"删除「{key}」？")==QMessageBox.Yes:
            del self.cfg["curves"][key]
            self.refresh()
            self.apply()

    def save(self,old=None):
        curves=self.cfg["curves"]
        if old is None and len(curves)>=96:
            self.win.notify("已保存 96 条，请先删除部分曲线。")
            return
        name,ok=QInputDialog.getText(self.win,"重命名" if old else "保存当前曲线","预设名称",text=old or "")
        if not ok or old==name.strip():return
        name=name.strip()
        if not valid_name(name) or name in curves:
            self.win.notify("请使用未占用的名称，限 24 字，不能包含 &。")
            return
        curves[name]=curves.pop(old) if old else self.current_curve()
        self.refresh()
        self.apply()
        self.options.select(name if curves[name]==self.current_curve() else self.options.selected)
        self.win.notify("已保存到本机")

    def export_apo(self):
        path,_=QFileDialog.getSaveFileName(self.win,"导出当前曲线","EH500-EQ.txt","Equalizer APO (*.txt)")
        if path:
            try:
                Path(path).write_text(apo_text(self.current_curve(),self.rate()),encoding="utf8")
                self.win.notify("已导出，未更改系统音效")
            except (OSError,ValueError) as exc:self.win.notify(str(exc))

    def share(self):
        path,_=QFileDialog.getSaveFileName(self.win,"导出曲线","EH500-presets.json","JSON (*.json)")
        if path:
            curves=self.cfg["curves"].copy()
            if self.current_curve() not in curves.values():
                name="当前曲线"
                while name in curves: name+="_"
                if len(curves)<96 and valid_name(name):
                    curves[name]=self.current_curve()
            try:
                save_json(Path(path),export_curves(curves))
                self.win.notify(f"已导出 {len(curves)} 条曲线")
            except OSError as exc:self.win.notify(str(exc))

    def restore(self):
        path,_=QFileDialog.getOpenFileName(self.win,"合并曲线","","JSON (*.json)")
        if path:
            try:
                before=len(self.cfg["curves"])
                self.cfg["curves"]=load_export(Path(path),self.cfg["curves"])
                self.refresh()
                self.apply()
                self.win.notify(f"已新增 {len(self.cfg['curves'])-before} 条曲线")
            except (OSError,ValueError,RecursionError) as exc:self.win.notify(str(exc))

    def browse(self):
        pattern=" ".join("*"+x for x in sorted(AUDIO_EXTS))
        paths,_=QFileDialog.getOpenFileNames(self.win,"选择本地音乐","",f"音频 ({pattern})")
        if paths:self.open(paths)

    def open(self,paths):
        self.paths=list(paths)
        self.load(0,False)
        self.win.stack.currentWidget().ensureWidgetVisible(self.play,0,65)

    def show_list(self):
        menu=QMenu(self.win)
        for i,path in enumerate(self.paths):
            item=menu.addAction(f"{i+1}    "+Path(path).stem.replace("&","&&")[:70])
            item.setCheckable(True)
            item.setChecked(i==self.current)
            item.triggered.connect(lambda _,k=i:self.load(k,self.player.state=="playing"))
        menu.exec(self.count.mapToGlobal(self.count.rect().bottomRight()))
        menu.deleteLater()

    def load(self,index,play):
        self.generation+=1
        self.current=index
        path=self.paths[index]
        self.count.setText(f"列表   {index+1} / {len(self.paths)}")
        self.count.show()
        self.track.setText(Path(path).stem)
        self.track.setToolTip(Path(path).name)
        self.message.setText("输出仅限 EH500")
        if self.player.load(path):
            self.update(self.player.state)
            if play and not self.win.preview:self.player.play()
        else:self.update("empty")

    def skip(self,delta):
        if self.paths:self.load((self.current+delta)%len(self.paths),self.player.state=="playing")

    def jump(self):
        if self.player.duration>0:self.player.seek(self.player.duration*self.seek.value()/10000)

    def seek_action(self,action):
        if self.seek.isSliderDown() or not self.player.duration:return
        target=self.player.duration*self.seek.sliderPosition()/10000
        QTimer.singleShot(0,lambda:self.player.seek(target))

    def toggle(self):
        if self.win.preview:return
        if self.player.state=="playing":self.player.pause()
        elif self.player.state=="empty":self.browse()
        else:self.player.play()

    def update(self,state):
        self.play.setText("暂停" if state=="playing" else "播放")
        self.prev.setEnabled(len(self.paths)>1)
        self.next.setEnabled(len(self.paths)>1)
        self.stop.setEnabled(state in ("playing","paused"))
        self.seek.setEnabled(self.player.duration>0)
        self.show_file_format()
        self.describe()
        if state=="ended" and self.paths and (self.current+1<len(self.paths) or self.loop.currentIndex()):
            generation=self.generation
            target=self.current if self.loop.currentIndex()==2 else (self.current+1)%len(self.paths)
            QTimer.singleShot(0,lambda:self.load(target,True)
                              if generation==self.generation and self.player.state=="ended" else None)

    def position(self,pos,length):
        if not self.seek.isSliderDown():
            self.seek.setValue(int(10000*pos/length) if length else 0)
            self.elapsed.setText(clock(pos))
        self.remaining.setText(clock(length))

    def error(self,text):
        self.message.setText(text)
        self.win.notify(text)
