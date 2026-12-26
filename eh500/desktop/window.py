"""EH500 Connect for Windows 11."""
import os
import ctypes
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from PySide6.QtCore import Qt,QThreadPool,QTimer,QUrl,Signal,Slot
from PySide6.QtGui import QColor,QDesktopServices,QIcon,QPixmap
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QFrame,QVBoxLayout,QHBoxLayout,
    QStackedWidget,QScrollArea,QSystemTrayIcon,QMenu,QSizePolicy)
from device import Headset,Media,MODES,EQ,LEVELS,ROOT
from widgets import Stage,label,button,card,row,BatteryGraph
from studio import theme,NavigationButton,Chips,Toggle,Swatch
from profiles import ACCENTS,Journal,Settings
from music import Music,AUDIO_EXTS
from scenes import Scenes,choice
from audio_link import AudioLink,read_link

PAGES=[
    ("sound","声音","降噪与环境声"),
    ("eq","均衡器","游戏、影音与音乐  ·  EH500"),
    ("device","设备","灰羽白  ·  收听与电量"),
    ("bluetooth","连接","Windows 蓝牙与设备状态"),
    ("settings","偏好","外观、快捷键与自动场景"),
    ("sync","同步","曲线备份与控制权切换"),
]
KEYS=[("降噪","N",1),("通透","A",3),("正常","O",2),("连接或释放","H",0)]
VERSION="0.3.1"


class Window(QMainWindow):
    link_read=Signal(object)

    def __init__(self,folder,preview=False):
        super().__init__()
        self.preview=preview
        self.cfg=Settings(folder)
        self.folder=folder
        self.accent=QColor(self.cfg["accent"])
        self.headset=Headset(self)
        self.media=Media(self)
        self.session=None
        self.journal=None
        self.keys=set()
        self.tray=None
        self.low=False
        self.closed=False
        self.link_busy=False
        self.link_read.connect(self.show_link,Qt.QueuedConnection)
        self.link_timer=QTimer(self,interval=5000)
        self.link_timer.timeout.connect(self.refresh_link)
        self.data_buttons={}
        self.headset.poller.stop()
        self.saver=QTimer(self,singleShot=True,interval=350)
        self.saver.timeout.connect(self.save)
        self.toast=QTimer(self,singleShot=True,interval=4200)
        self.toast.timeout.connect(self.footer)
        self.setAcceptDrops(True)
        self.setWindowTitle("EH500 Connect")
        self.setWindowIcon(QIcon(str(ROOT/"assets/pixel.ico")))
        self.setMinimumSize(920,555)
        available=QApplication.primaryScreen().availableGeometry()
        self.resize(min(1320,available.width()-36),min(836,available.height()-60))
        self.layout_main()
        self.build_sound(self.pages[0])
        self.music=Music(self,self.pages[1])
        self.build_device(self.pages[2])
        self.build_link(self.pages[3])
        self.build_prefs(self.pages[4])
        self.build_sync(self.pages[5])
        for box in self.pages:box.addStretch()
        self.set_accent(self.cfg["accent"])
        self.show_page(self.cfg["page"])
        self.stage.set_live(self.cfg["live"])
        self.headset.updated.connect(self.set_state)
        self.headset.progress.connect(self.progress)
        self.media.track.connect(self.on_track)
        self.media.cover.connect(self.on_cover)
        self.report_timer=QTimer(self,interval=5000)
        self.report_timer.timeout.connect(self.sample)
        self.report_ticks=0
        self.set_state(None)
        self.progress("等待耳机" if self.cfg["auto"] else "未连接")
        if not preview:
            self.make_tray()
            self.headset.enabled=self.cfg["auto"]
            self.headset.poller.start()
            QTimer.singleShot(500,self.headset.poll)
            self.set_keys(self.cfg["keys"])
            self.media.enable(self.cfg["media"])
            self.set_history(self.cfg["history"])
        if self.cfg.warning:self.notify(self.cfg.warning)

    def layout_main(self):
        shell=QWidget(objectName="paper")
        self.setCentralWidget(shell)
        overall=QHBoxLayout(shell)
        overall.setContentsMargins(0,0,0,0)
        overall.setSpacing(0)
        rail=QFrame(objectName="sidebar")
        self.rail=rail
        rail.setFixedWidth(202)
        overall.addWidget(rail)
        nav=QVBoxLayout(rail)
        nav.setContentsMargins(11,23,11,23)
        nav.setSpacing(4)
        name=label("SIMGOT EH500","brand")
        name.setIndent(13)
        nav.addWidget(name)
        self.dot=label("●","foot")
        self.dot.setIndent(13)
        self.online=button("未连接",lambda:self.show_page(3),"status")
        self.online.setStyleSheet("font-size:13px")
        nav.addLayout(row(self.dot,self.online,None,space=5))
        nav.addSpacing(14)
        self.nav=[]
        for i,(icon,title,_) in enumerate(PAGES):
            item=NavigationButton(icon,title)
            item.clicked.connect(lambda _,idx=i:self.show_page(idx))
            nav.addWidget(item)
            self.nav.append(item)
        nav.addStretch()
        self.version=label("","foot")
        self.version.setIndent(13)
        nav.addWidget(self.version)
        center=QWidget()
        center.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Expanding)
        overall.addWidget(center,1)
        stagecol=QVBoxLayout(center)
        stagecol.setContentsMargins(0,24,0,22)
        stagecol.setSpacing(3)
        self.heading=label("","title")
        self.subtitle=label("","note")
        self.heading.setIndent(30)
        self.subtitle.setIndent(30)
        self.open_music=button("打开音乐",lambda:self.music.browse(),"more")
        title_row=row(self.heading,None,self.open_music)
        title_row.setContentsMargins(0,0,24,0)
        stagecol.addLayout(title_row)
        stagecol.addWidget(self.subtitle)
        self.stage=Stage()
        self.stage.setToolTip("拖动旋转，滚轮缩放，双击恢复全貌")
        stagecol.addWidget(self.stage,1)
        self.zoom_out=button("−",lambda:self.stage.change_zoom(-10))
        self.zoom_fit=button("适配  100%",lambda:self.stage.change_zoom(0),"more")
        self.zoom_in=button("＋",lambda:self.stage.change_zoom(10))
        for b,tip in ((self.zoom_out,"缩小耳机"),(self.zoom_fit,"恢复完整耳机视图"),(self.zoom_in,"放大耳机")):
            b.setAccessibleName(tip)
            b.setToolTip(tip)
            b.setFixedSize(96 if b is self.zoom_fit else 34,32)
            if b is not self.zoom_fit:b.setStyleSheet("padding: 0; font-size: 18px; border-radius: 16px;")
        self.stage.zoomChanged.connect(self.zoom_changed)
        stagecol.addLayout(row(None,self.zoom_out,self.zoom_fit,self.zoom_in,None))
        self.bottom=label("","note",True)
        self.bottom.setAlignment(Qt.AlignCenter)
        self.bottom.setMinimumHeight(23)
        stagecol.addWidget(self.bottom)
        self.stack=QStackedWidget()
        self.stack.setFixedWidth(456)
        overall.addWidget(self.stack)
        self.pages=[]
        for _ in PAGES:
            scroll=QScrollArea()
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidgetResizable(True)
            paper=QWidget(objectName="paper")
            scroll.setWidget(paper)
            layout=QVBoxLayout(paper)
            layout.setContentsMargins(6,23,21,23)
            layout.setSpacing(13)
            self.pages.append(layout)
            self.stack.addWidget(scroll)

    def zoom_changed(self,value):
        self.zoom_out.setEnabled(value>60)
        self.zoom_in.setEnabled(value<200)
        self.zoom_fit.setText(f"适配  {value}%")

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,"stack"):
            self.rail.setFixedWidth(min(210,max(168,self.width()//6)))
            self.stack.setFixedWidth(min(490,max(420,int(self.width()*.35))))

    def show_page(self,index):
        self.stack.setCurrentIndex(index)
        self.heading.setText(PAGES[index][1])
        self.subtitle.setText(PAGES[index][2])
        self.open_music.setVisible(index==1)
        for i,b in enumerate(self.nav):b.setChecked(i==index)
        self.stage.page=index
        self.stage.sync()
        self.cfg["page"]=index
        self.save_later()
        if index==2:self.report()
        if index in (1,2):self.refresh_link()

    def showEvent(self,event):
        super().showEvent(event)
        if not self.preview:
            self.link_timer.start()
            self.refresh_link()

    def hideEvent(self,event):
        self.link_timer.stop()
        super().hideEvent(event)

    def refresh_link(self):
        if (self.preview or self.closed or self.link_busy or not self.isVisible()
                or self.isMinimized() or self.stack.currentIndex() not in (1,2)):return
        self.link_busy=True
        self.link_refresh.setEnabled(False)
        QThreadPool.globalInstance().start(self.query_link)

    def query_link(self):
        # 驱动与 WASAPI 只在工作线程查询，不阻塞界面或音频转发。
        try:
            result=read_link()
        except Exception as exc:
            result=AudioLink(note=f"读取播放格式失败（{type(exc).__name__}）")
        self.link_read.emit(result)

    @Slot(object)
    def show_link(self,result):
        if self.closed:return
        self.link_busy=False
        self.link_refresh.setEnabled(True)
        self.music.show_codec(result.codec)
        self.link_fields["A2DP 已选编码"].setText(result.codec or "未确认")
        self.link_fields["耳机支持"].setText("  ·  ".join(result.capabilities) or "未确认")
        self.link_fields["Windows 混音"].setText(f"{result.mix_rate/1000:g} kHz" if result.mix_rate else "—")
        self.link_fields["驱动输入"].setText(
            f"{result.driver_rate/1000:g} kHz  ·  {result.bits} 位 PCM" if result.driver_rate else "—")
        self.link_note.setText(result.note)

    def switch(self,box,key,text,action=None):
        control=Toggle(text)
        control.setChecked(self.cfg[key])
        def change(value):
            self.cfg[key]=value
            if action:action(value)
            self.save_later()
        control.toggled.connect(change)
        box.addLayout(row(label(text,"section"),None,control))
        self.data_buttons[key]=control
        return control

    def build_sound(self,layout):
        self.current_mode=label()
        box=card(layout,"环境声音控制",self.current_mode)
        self.modes=Chips(MODES)
        self.modes.picked.connect(lambda v:self.write(mode=v))
        box.addWidget(self.modes)
        box.addWidget(label("降噪强度","section"))
        self.strength=Chips(dict(enumerate(LEVELS)))
        self.strength.picked.connect(lambda v:self.write(mode=1,level=v))
        box.addWidget(self.strength)
        box.addWidget(label("选择强度会开启降噪。切回通透或正常时，保留上次的降噪强度。","foot",True))
        box=card(layout)
        self.switch(box,"media","系统媒体控制",self.set_media)
        self.album=label("♫","title")
        self.album.setFixedSize(60,60)
        self.album.setStyleSheet("background:#202026;border-radius:10px")
        self.album.setAlignment(Qt.AlignCenter)
        self.track_name=label("","songTitle",True)
        self.artist=label("","note",True)
        details=QVBoxLayout()
        details.addWidget(self.track_name)
        details.addWidget(self.artist)
        box.addLayout(row(self.album,details))
        self.media_keys=[]
        for name,cmd in [("上一首","prev"),("播放 / 暂停","toggle"),("下一首","next")]:
            self.media_keys.append(button(name,lambda c=cmd:self.media.request(c)))
        box.addLayout(row(*self.media_keys))
        box.addWidget(label("控制 Windows 当前媒体会话。全局输出和十段调音在「均衡器」中设置。","foot",True))
        self.on_track(False,"","")
        box=card(layout,"音乐")
        box.addWidget(button("打开均衡器",lambda:self.show_page(1),"primary"))
        box.addWidget(button("设置自动场景",self.to_scenes))

    def to_scenes(self):
        self.show_page(4)
        self.stack.currentWidget().ensureWidgetVisible(self.scenes.title,0,85)

    def set_media(self,enabled):
        self.on_track(False,"","")
        if not self.preview:self.media.enable(enabled)

    def on_track(self,playing,title,artist):
        active=self.cfg["media"]
        valid=active and bool(title or artist)
        if not valid or self.track_name.text()!=title:self.album.setText("♫")
        self.track_name.setText(title[:80] if valid else ("暂无媒体会话" if active else "媒体控制已关闭"))
        self.artist.setText(artist[:65] if valid else ("等待播放器" if active else "开启后读取当前曲目"))
        self.session=(title[:150],artist[:100],"系统媒体") if valid and playing else None
        self.media_keys[1].setText("暂停" if valid and playing else "播放")
        for b in self.media_keys:b.setEnabled(valid and not self.preview)

    def on_cover(self,data):
        pix=QPixmap()
        if self.cfg["media"] and pix.loadFromData(data):
            self.album.setPixmap(pix.scaled(60,60,Qt.KeepAspectRatio,Qt.SmoothTransformation))

    def build_device(self,layout):
        box=card(layout,"SIMGOT EH500",label("灰羽白"))
        self.battery=label("—","number")
        box.addLayout(row(self.battery,label("%","unit"),None,label("剩余电量")))
        self.info={}
        for name in ("固件版本","当前模式","耳机预设","高音质解码","双设备连接","游戏模式"):
            self.info[name]=label()
            box.addLayout(row(label(name,"artistLine"),None,self.info[name]))
        box.addWidget(label("后三项只读。开启高音质后，实际编码还取决于电脑。","foot",True))
        self.link_refresh=button("刷新",self.refresh_link,"more")
        box=card(layout,"蓝牙音频",self.link_refresh)
        self.link_fields={}
        for name in ("A2DP 已选编码","耳机支持","Windows 混音","驱动输入"):
            value=self.link_fields[name]=label("—")
            box.addLayout(row(label(name,"artistLine"),None,value))
        self.link_note=label("正在读取 EH500 立体声输出","foot",True)
        box.addWidget(self.link_note)
        box.addWidget(label("驱动输入显示电脑端的 PCM 格式。无线采样率未测得，通话时可能切换到免提。","foot",True))
        box=card(layout)
        self.switch(box,"history","收听与电量记录",self.set_history)
        self.period=choice({1:"今天",7:"近 7 天",30:"近 30 天",180:"近 180 天"})
        self.period.currentIndexChanged.connect(self.report)
        box.addLayout(row(self.period,None,button("复制报告",self.copy_report,"more")))
        self.graph=BatteryGraph()
        box.addWidget(self.graph)
        self.stats=label("","artistLine",True)
        self.stats.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(self.stats)
        box.addWidget(label("只保存在本机。按本地播放和连接期间的系统媒体会话估算，无法确认每段音频的实际输出。","foot",True))
        self.report()

    def set_history(self,enabled):
        if enabled and not self.journal:self.journal=Journal(self.folder)
        if enabled:
            self.report_timer.start()
            self.sample()
        else:
            self.report_timer.stop()
            if self.journal:
                self.journal.db.close()
                self.journal=None
        self.report()

    def sample(self):
        if not self.journal:return
        st=self.headset.state
        track=self.session if st else None
        if self.music.player.state=="playing":
            track=(self.music.track.text(),"","本地播放")
        self.journal.tick(st.battery if st else None,track)
        self.report_ticks+=1
        if self.stack.currentIndex()==2 and self.report_ticks%3==0:self.report()

    def report(self,*_):
        if self.journal:
            data,summary=self.journal.report(self.period.currentData())
            self.graph.data=data
            self.graph.update()
            self.stats.setText(summary)
        else:self.stats.setText("开启记录后，在此查看播放时长、常听歌曲和电量趋势。")
        self.graph.setVisible(bool(self.journal))
        self.period.setEnabled(bool(self.journal))

    def copy_report(self):
        if not self.journal:return self.notify("请先开启收听与电量记录")
        self.report()
        QApplication.clipboard().setText("EH500  ·  "+self.period.currentText()+"\n"+self.stats.text())
        self.notify("已复制收听报告")

    def build_link(self,layout):
        self.control=button("连接耳机",self.toggle_link,"primary")
        self.reload=button("刷新",self.read)
        box=card(layout,"电脑直连")
        self.message=label("","artistLine",True)
        box.addWidget(self.message)
        self.metrics=label("","foot",True)
        box.addWidget(self.metrics)
        box.addLayout(row(self.control,self.reload))
        self.switch(box,"auto","自动连接",self.automatic)
        box.addWidget(label("自动连接仅在系统已连接到 EH500 时尝试。释放控制不会中断 Windows 蓝牙音频。","foot",True))
        box=card(layout,"Windows 11")
        box.addWidget(button("打开蓝牙和设备",lambda:QDesktopServices.openUrl(QUrl("ms-settings:bluetooth"))))
        box.addWidget(button("打开声音设置",lambda:QDesktopServices.openUrl(QUrl("ms-settings:sound"))))
        box=card(layout,"连接帮助")
        box.addWidget(label("先在 Windows 中连接 SIMGOT EH500。若一直读不到状态，请退出手机上的兴戈应用，再点「连接耳机」。","note",True))
        box.addWidget(label("自动识别原版和新版固件。新版通过杰理 RCSP 连接，耳机 EQ 请在 SIMGOT Control 中调整。","note",True))

    def build_prefs(self,layout):
        box=card(layout,"外观")
        self.switch(box,"live","3D 耳机模型",self.stage.set_live)
        self.swatches={}
        for name,color in ACCENTS.items():
            b=Swatch(dict(name=name,swatch=color))
            b.setToolTip(name)
            b.clicked.connect(lambda _,c=color:self.set_accent(c))
            self.swatches[color]=b
        box.addLayout(row(label("主题色","artistLine"),None,*self.swatches.values()))
        box=card(layout,"应用")
        self.switch(box,"tray","关闭窗口时收至托盘")
        self.switch(box,"battery_alert","电量降至 20% 时提醒")
        self.switch(box,"keys","全局快捷键",self.set_keys)
        for name,key,_ in KEYS:
            box.addLayout(row(label(name,"note"),None,label("Ctrl + Alt + "+("Shift + " if key in "AO" else "")+key,"keyCap")))
        self.scenes=Scenes(self,layout)
        box=card(layout,"关于",label("v"+VERSION))
        box.addWidget(label("界面基于 Qsualified 的 XM5 Connect 改编。灰羽白模型按 EH500 外观重建。","note",True))
        box.addWidget(button("查看原项目许可",lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(str(ROOT/"LICENSE-XM5.txt"))),"more"))

    def set_accent(self,value):
        self.accent=QColor(value)
        self.cfg["accent"]=value
        self.setStyleSheet(theme(value))
        for color,b in self.swatches.items():b.setChecked(value==color)
        self.save_later()

    def build_sync(self,layout):
        box=card(layout,"预设备份")
        box.addWidget(label("用 JSON 文件在电脑之间迁移十段曲线。导入会保留同名的不同版本，耳机设置保持不变。","note",True))
        box.addLayout(row(button("导入预设",self.music.restore),button("导出预设",self.music.share,"primary")))
        box=card(layout,"切换到手机")
        box.addWidget(label("释放电脑上的控制连接后，可以在小米 15 打开兴戈应用。切回电脑时，请退出手机应用并重新连接。","note",True))
        self.release=button("释放电脑控制",self.disconnect)
        box.addWidget(self.release)
        box.addWidget(button("返回电脑连接",lambda:self.show_page(3)))
        box.addWidget(label("当前使用蓝牙直连，手机通知和局域网同步尚未接入。","foot",True))

    def save_later(self):
        if not self.closed:self.saver.start()

    def save(self):
        try:self.cfg.save()
        except OSError as e:self.notify("偏好保存失败  "+str(e))

    def notify(self,msg):
        self.bottom.setText(msg[:135])
        self.toast.start()

    def footer(self):
        if self.toast.isActive():return
        st=self.headset.state
        self.bottom.setText(("●  电脑直连  ·  "+st.sound+"  ·  "+st.eq_label) if st else self.message.text())

    def set_state(self,st):
        ready=st is not None
        modern=bool(st and st.rcsp)
        writable=ready and st.can_set_mode
        self.modes.select(st.mode if st else None)
        self.strength.select(st.level if st and st.mode==1 else None)
        self.music.hardware.select(st.eq if ready and not modern else None)
        self.music.hardware.setVisible(not modern)
        self.music.hardware_note.setVisible(modern)
        self.scenes.eq.setVisible(not modern)
        self.scenes.hint.setText("新版固件的场景只切换环境声，保留耳机 EQ。" if modern else
            "两项留空可手动使用。填写后会在触发时切换耳机模式和预设，断开后不补发。")
        self.current_mode.setText(st.sound if st else "未连接")
        self.music.readback.setText(st.eq_label if st else "等待连接")
        for w in (self.modes,self.strength):w.setEnabled(writable)
        self.music.hardware.setEnabled(ready and not modern)
        self.reload.setEnabled(ready)
        self.stage.online=ready
        self.stage.mode={1:"nc",3:"amb",2:"off"}[st.mode] if ready else "off"
        self.stage.sync()
        self.battery.setText(str(st.battery) if ready else "—")
        self.version.setText((f"固件 {st.firmware}  ·  " if ready else "")+"v"+VERSION)
        self.version.setToolTip("RCSP  ·  "+st.rcsp if modern else "")
        self.online.setText(f"已连接 {st.battery}%" if ready else "未连接")
        self.dot.setStyleSheet("color:"+("#63d79c" if ready else "#74747d"))
        for i,field in enumerate(self.info.values()):
            field.setText([st.firmware,st.sound,st.eq_label,*["开启" if flag else "关闭" for flag in (st.hd,st.dual,st.game)]][i] if ready else "—")
        if self.tray:
            self.tray.setToolTip("EH500  ·  "+self.online.text())
            for key,action in self.actions.items():
                what,value=key
                available=writable if what=="mode" else ready and not modern
                action.setEnabled(available)
                action.setChecked(bool(available and getattr(st,what)==value))
            if st and self.cfg["battery_alert"] and st.battery<=20 and not self.low:
                self.tray.showMessage("EH500 电量较低",f"剩余 {st.battery}%")
            if st:self.low=st.battery<=20
        self.footer()

    def progress(self,text):
        if text=="已连接" and self.headset.state and self.headset.state.rcsp:
            text+="  ·  RCSP" + ("" if self.headset.state.can_set_mode else "  ·  当前固件只读")
        self.message.setText(text)
        h=self.headset
        if h.waits:
            times=sorted(h.waits)
            self.metrics.setText(f"最近 {len(times)} 次交换  ·  中位 {times[len(times)//2]} ms"
                                 f"  ·  P95 {times[(len(times)*95-1)//100]} ms\n"
                                 f"已确认 {h.confirmed}  ·  合并 {h.merged}  ·  异常 {h.failed}")
        else:self.metrics.setText("回读后显示蓝牙往返时间")
        held=self.headset.proc is not None or bool(self.headset.state)
        self.control.setText("释放控制" if held else "连接耳机")
        self.release.setEnabled(held)
        if self.headset.busy:
            self.online.setText("确认中…" if self.headset.state else "连接中…")
        elif not self.headset.state:self.online.setText("等待耳机" if self.headset.enabled else "未连接")
        self.footer()

    def write(self,**kwargs):
        self.set_state(self.headset.state)
        if self.preview:return
        if self.headset.state and self.headset.state.rcsp:
            if not self.headset.state.can_set_mode:return self.notify("当前固件仅支持读取")
            if kwargs.get("eq") is not None:
                self.notify("新版固件保留耳机 EQ，场景只切换环境声" if "mode" in kwargs else "请在 SIMGOT Control 内切换耳机 EQ")
                del kwargs["eq"]
                if not kwargs:return
        if not self.headset.apply(**kwargs):
            self.notify("正在读取耳机，请稍后重试" if self.headset.busy else "请先连接 EH500")

    def read(self):
        if not self.preview and not self.headset.schedule("read"):self.notify("读取中，请稍候")

    def automatic(self,enabled):
        if self.preview:return
        self.headset.enabled=enabled
        if enabled:self.headset.poll()

    def disconnect(self):
        self.data_buttons["auto"].setChecked(False)
        self.headset.enabled=False
        self.headset.disconnect_device("已释放控制，自动连接已关闭")

    def toggle_link(self):
        if self.preview:return
        if self.headset.proc:self.disconnect()
        else:
            self.headset.connect_device()
            self.headset.enabled=self.cfg["auto"]

    def make_tray(self):
        if not self.preview and not QSystemTrayIcon.isSystemTrayAvailable():return
        self.tray=QSystemTrayIcon(self.windowIcon(),self)
        self.tray_menu=m=QMenu(self,objectName="trayMenu")
        m.addAction("打开 EH500 Connect",self.restore)
        self.actions={}
        for what,options in (("mode",MODES),("eq",EQ)):
            m.addSeparator()
            for key,name in options.items():
                action=m.addAction(name)
                action.setCheckable(True)
                action.triggered.connect(lambda _,w=what,v=key:self.write(**{w:v}))
                self.actions[(what,key)]=action
        m.addSeparator()
        m.addAction("退出",self.exit_app)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda reason:self.restore() if reason in
                                  (QSystemTrayIcon.Trigger,QSystemTrayIcon.DoubleClick) else None)
        if not self.preview:self.tray.show()
        self.set_state(self.headset.state)

    def set_keys(self,enabled):
        if self.preview or os.name!="nt":return
        api=ctypes.windll.user32
        hwnd=wintypes.HWND(int(self.winId()))
        for code in self.keys:api.UnregisterHotKey(hwnd,code)
        self.keys.clear()
        if not enabled:return
        failed=[]
        for i,(name,key,mode) in enumerate(KEYS):
            if api.RegisterHotKey(hwnd,700+i,0x4003 | (4 if key in "AO" else 0),ord(key)):
                self.keys.add(700+i)
            else:failed.append(name)
        if failed:self.notify("快捷键已被占用  "+"、".join(failed))

    def nativeEvent(self,kind,message):
        if os.name=="nt" and getattr(self,"keys",None):
            event=wintypes.MSG.from_address(int(message))
            if event.message==0x0312 and event.wParam in self.keys:
                mode=KEYS[event.wParam-700][2]
                if mode:self.write(mode=mode)
                else:self.toggle_link()
                return True,0
        return super().nativeEvent(kind,message)

    def dragEnterEvent(self,e):
        if self.audio_paths(e):e.acceptProposedAction()

    def dropEvent(self,e):
        paths=self.audio_paths(e)
        if paths:
            self.show_page(1)
            self.music.open(paths)
            e.acceptProposedAction()

    @staticmethod
    def audio_paths(e):
        return [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()
                and Path(u.toLocalFile()).suffix.casefold() in AUDIO_EXTS]

    def restore(self):
        if self.isMinimized():self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        # Windows 的首次 ShowWindow 可能沿用启动进程的 SW_HIDE，Qt 此时已记录为可见。
        if os.name=="nt":
            handle=ctypes.c_void_p(int(self.winId()))
            user=ctypes.windll.user32
            if not user.IsWindowVisible(handle) or user.IsIconic(handle):
                user.ShowWindow(handle,9)
            if not user.IsWindowVisible(handle):user.ShowWindow(handle,5)
        self.raise_()
        self.activateWindow()
        return bool(user.IsWindowVisible(handle)) if os.name=="nt" else self.isVisible()

    def closeEvent(self,e):
        if self.tray and self.cfg["tray"] and not self.closed:
            e.ignore()
            self.hide()
        else:
            e.accept()
            self.shutdown()

    def exit_app(self):
        self.shutdown()
        self.close()
        QApplication.quit()

    def shutdown(self):
        if self.closed:return
        self.closed=True
        self.link_timer.stop()
        self.saver.stop()
        self.save()
        self.set_keys(False)
        self.scenes.timer.stop()
        self.report_timer.stop()
        self.stage.set_live(False)
        self.music.close()
        self.headset.close()
        self.media.close()
        if self.journal:self.journal.db.close()
        if self.tray:self.tray.hide()
