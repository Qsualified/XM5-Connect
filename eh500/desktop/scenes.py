"""本地场景，可手动触发或由时间、应用启动触发。"""
from datetime import datetime
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLineEdit,QMessageBox
from widgets import row,button,card,label
from profiles import scene_ok
from studio import DropChoice
from device import LEVELS,EQ,MODES


def choice(options):
    w=DropChoice()
    for value,text in options.items():w.addItem(text,value)
    return w


class Scenes:
    def __init__(self,win,layout):
        self.win=win
        self.data=win.cfg["scenes"]
        self.matches=set()
        self.previous=None
        box=card(layout,"自动场景")
        self.pick=DropChoice()
        self.apply=button("应用",self.run,"primary")
        box.addLayout(row(self.pick,self.apply))
        self.pick.currentIndexChanged.connect(self.select)
        self.title=QLineEdit(placeholderText="场景名称，如晚间听歌",maxLength=24)
        self.mode=choice({(1,i):v+"降噪" for i,v in enumerate(LEVELS)} | {(3,0):"通透",(2,0):"正常"})
        self.eq=choice(EQ)
        box.addWidget(self.title)
        box.addLayout(row(self.mode,self.eq))
        self.exe=QLineEdit(placeholderText="应用启动，如 QQMusic.exe",maxLength=99)
        self.when=QLineEdit(placeholderText="每天 22:00",maxLength=5)
        self.when.setMaximumWidth(110)
        box.addLayout(row(self.exe,self.when))
        self.hint=label("","foot",True)
        box.addWidget(self.hint)
        self.delete=button("删除",self.remove,"more")
        box.addLayout(row(self.delete,None,button("保存场景",self.save)))
        self.refresh()
        self.timer=QTimer(win,interval=5000)
        self.timer.timeout.connect(self.tick)
        if not win.preview:self.timer.start()

    def refresh(self,index=0):
        self.pick.blockSignals(True)
        self.pick.clear()
        self.pick.addItem("＋ 新建场景")
        self.pick.addItems([s["name"] for s in self.data])
        self.pick.setMinimumWidth(180)
        self.pick.setCurrentIndex(index)
        self.pick.blockSignals(False)
        self.select(index)
        self.previous=None

    def select(self,index):
        self.delete.setEnabled(index>0)
        self.apply.setEnabled(index>0)
        s=self.data[index-1] if index>0 else dict(name="",mode=2,level=0,eq=3,exe="",when="")
        self.title.setText(s["name"])
        self.when.setText(s["when"])
        self.exe.setText(s["exe"])
        self.mode.setCurrentIndex([(1,0),(1,1),(1,2),(3,0),(2,0)].index((s["mode"],s["level"] if s["mode"]==1 else 0)))
        self.eq.setCurrentIndex(self.eq.findData(s["eq"]))

    def save(self):
        mode,level=self.mode.currentData()
        item=dict(name=self.title.text().strip(),mode=mode,level=level,eq=self.eq.currentData(),
                  exe=self.exe.text().strip(),when=self.when.text().strip())
        index=self.pick.currentIndex()
        if not scene_ok(item) or any(s["name"]==item["name"] and i!=index for i,s in enumerate(self.data,1)):
            self.win.notify("请检查名称、应用文件名和时间（如 22:00）。")
            return
        if index:self.data[index-1]=item
        else:
            self.data.append(item)
            index=len(self.data)
        self.refresh(index)
        self.win.save_later()
        self.win.notify("场景已保存")

    def remove(self):
        if QMessageBox.question(self.win,"删除场景","删除此场景及自动触发条件？")==QMessageBox.Yes:
            self.data.pop(self.pick.currentIndex()-1)
            self.refresh()
            self.win.save_later()

    def run(self):
        if self.pick.currentIndex()>0:self.trigger(self.data[self.pick.currentIndex()-1])

    def trigger(self,item):
        st=self.win.headset.state
        self.win.write(mode=item["mode"],level=item["level"],eq=None if st and st.rcsp else item["eq"])

    def tick(self):
        if not self.data:return
        targets={s["exe"].casefold() for s in self.data if s["exe"]}
        found=set()
        if targets:
            import psutil
            for p in psutil.process_iter(["name"]):
                name=(p.info.get("name") or "").casefold()
                if name in targets:found.add(name)
        now=datetime.now().strftime("%H:%M")
        if self.previous is not None and self.win.headset.state:
            for s in self.data:
                if (s["when"]==now!=self.previous or s["exe"].casefold() in found-self.matches):
                    self.trigger(s)
                    break
        self.previous=now
        self.matches=found
