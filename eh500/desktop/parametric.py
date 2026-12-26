"""EH500 参数均衡编辑器。所有增益与曲线都来自播放器正在使用的滤波器。"""
from math import log10, ceil
import numpy as np
from PySide6.QtCore import Qt, QRectF, QPointF, QSignalBlocker, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractSpinBox, QDialog, QDoubleSpinBox, QHBoxLayout,
                               QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget)
from local_eq import Eq10
from music_tuning import Parametric
from profiles import FLAT
from studio import Toggle
from widgets import label, button, row, card


def db_text(value):
    return f"{value:+.2f}" if abs(value)>=.005 else "0.00"


def level(response):
    return 20*np.log10(np.abs(response))


class ResponseGraph(QWidget):
    """曲线用同一组实际系数计算。横轴为对数 Hz，手柄表示每段自身的增益。"""
    picked=Signal(int)
    moved=Signal(int,float)
    width_step=Signal(int)

    def __init__(self,compact=False):
        super().__init__()
        self.compact=compact
        self.curve=None
        self.drag=None
        self.index=0
        self.span=6
        self.include_preamp=False
        self.setMinimumHeight(140 if compact else 156)
        self.setMouseTracking(not compact)
        self.setAccessibleName("十段叠加频率响应")
        if not compact:
            self.setToolTip("拖动圆点修改频率和单段增益，滚轮调节选中段的 Q 值。")

    def set_curve(self,curve,rate,index=0,include_preamp=False):
        self.curve,self.index=curve,index
        self.include_preamp=include_preamp
        self.limit=min(20000,int((rate-1)//2))
        self.engine=eq=Eq10(rate,curve,compensate=True)
        self.offset=eq.preamp_db if include_preamp else 0.
        # 加入中心频率，避免图线跨过高 Q 的窄峰。
        self.freq=np.unique(np.r_[np.geomspace(20,self.limit,720),[v for v in curve.hz if v<=self.limit]])
        self.total=level(eq.frequency_response(self.freq,preamp=include_preamp))
        self.single=level(eq.frequency_response(self.freq,band=index))
        if self.drag is None:
            self.auto_range()
        self.update()

    def auto_range(self):
        peak=max(abs(self.total).max(),max(map(abs,self.curve.db)))
        self.span=max(2 if self.compact else 6,ceil(peak/2-1e-8)*2)

    def rect_plot(self):
        return QRectF(33,14,self.width()-55,self.height()-42)

    def point(self,hz,db):
        r=self.rect_plot()
        return QPointF(r.left()+log10(hz/20)/log10(self.limit/20)*r.width(),
                       r.center().y()-db*r.height()/(2*self.span))

    def handle(self,i):
        return self.point(self.curve.hz[i],self.curve.db[i])

    def nearest(self,pos):
        dist=lambda i:(pos-self.handle(i)).manhattanLength()
        nearest=min(range(10),key=lambda i:(dist(i),i!=self.index))
        return nearest if dist(nearest)<17 and self.curve.hz[nearest]<=self.limit else None

    def mousePressEvent(self,e):
        if self.compact or e.button()!=Qt.LeftButton:return
        i=self.nearest(e.position())
        if i is not None:
            self.picked.emit(i)
            self.drag=e.position()-self.handle(i)
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self,e):
        if self.compact:return
        if self.drag is None:
            self.setCursor(Qt.OpenHandCursor if self.nearest(e.position()) is not None else Qt.ArrowCursor)
            return
        pos=e.position()-self.drag
        r=self.rect_plot()
        fraction=max(0.,min(1.,(pos.x()-r.left())/r.width()))
        hz=round(20*(self.limit/20)**fraction)
        gain=round((r.center().y()-pos.y())*2*self.span/r.height(),2)
        self.moved.emit(hz,max(-6.,min(6.,gain)))

    def mouseReleaseEvent(self,e):
        if self.drag is not None:
            self.drag=None
            self.auto_range()
            self.setCursor(Qt.OpenHandCursor)
            self.update()

    def wheelEvent(self,e):
        if self.compact or not e.angleDelta().y():return e.ignore()
        self.width_step.emit(1 if e.angleDelta().y()>0 else -1)
        e.accept()

    def paintEvent(self,event):
        if self.curve is None:return
        r=self.rect_plot()
        ink=self.window().accent
        blue=QColor("#70baff")
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            font=QFont("Segoe UI")
            font.setPixelSize(11 if self.compact else 12)
            p.setFont(font)
            for tick in (-1,-.5,0,.5,1):
                val=tick*self.span
                y=self.point(20,val).y()
                p.setPen(QPen(QColor("#52535e" if tick==0 else "#2d2d35"),1))
                p.drawLine(QPointF(r.left(),y),QPointF(r.right(),y))
                p.setPen(QColor("#a3a5b0"))
                p.drawText(QRectF(0,y-10,26,20),Qt.AlignVCenter|Qt.AlignRight,f"{val:+g}" if tick else "0")
            ticks=(20,50,100,250,500,1000,2000,5000,10000,20000)
            for hz in ticks:
                if hz>self.limit:continue
                x=self.point(hz,0).x()
                p.setPen(QPen(QColor("#2b2b32"),1))
                p.drawLine(QPointF(x,r.top()),QPointF(x,r.bottom()))
                p.setPen(QColor("#a3a5b0"))
                p.drawText(QRectF(x-19,r.bottom()+5,38,21),Qt.AlignCenter,
                           str(hz) if hz<1000 else f"{hz//1000}k")

            xs=r.left()+np.log10(self.freq/20)*r.width()/log10(self.limit/20)
            def trace(values):
                ys=r.center().y()-values*r.height()/(2*self.span)
                path=QPainterPath(QPointF(xs[0],ys[0]))
                for x,y in zip(xs[1:],ys[1:]):path.lineTo(x,y)
                return path
            p.save()
            p.setClipRect(r.adjusted(-1,-2,1,2))
            line=trace(self.total)
            area=QPainterPath(line)
            area.lineTo(r.bottomRight())
            area.lineTo(r.bottomLeft())
            fill=QLinearGradient(0,r.top(),0,r.bottom())
            tint=QColor(ink)
            tint.setAlpha(68)
            fill.setColorAt(0,tint)
            tint.setAlpha(2)
            fill.setColorAt(1,tint)
            p.fillPath(area,fill)
            p.setPen(QPen(ink,2.1))
            p.drawPath(line)
            if not self.compact:
                # 虚线表示单段滤波器，不含整个链路共用的前级。
                p.setPen(QPen(blue,1.5,Qt.DashLine))
                p.drawPath(trace(self.single))
                x=self.handle(self.index).x()
                p.setPen(QPen(QColor("#59728b"),1,Qt.DotLine))
                p.drawLine(QPointF(x,r.top()),QPointF(x,r.bottom()))
            p.restore()
            if self.compact:return
            for i in [n for n in range(10) if n!=self.index]+[self.index]:
                if self.curve.hz[i]>self.limit:continue
                active=i==self.index
                pos=self.handle(i)
                if active:
                    p.setBrush(QColor(112,186,255,42))
                    p.setPen(Qt.NoPen)
                    p.drawEllipse(pos,12,12)
                p.setPen(QPen(blue if active else ink,2))
                p.setBrush(blue if active else QColor("#19191e"))
                radius=6 if active else 4
                p.drawEllipse(pos,radius,radius)


class Editor(QDialog):
    preview=Signal(object)

    def __init__(self,window,original,rate,name,enabled):
        super().__init__(window)
        self.accent=window.accent
        self.rate=rate
        self.original=original
        self.start=self.curve=Parametric.from_curve(original,rate)
        self.audible=original if enabled else FLAT
        self.index=5
        if isinstance(original,Parametric) and not original.db[self.index]:
            active=[i for i,g in enumerate(original.db) if g and 300<=original.hz[i]<=8000]
            if active:
                self.index=max(active,key=lambda i:abs(original.db[i]))
        self.setWindowTitle("EH500 Connect · 参数均衡器")
        self.setWindowModality(Qt.WindowModal)
        self.setObjectName("peq")
        self.setStyleSheet("""
            QDialog#peq {background:#0b0b0d;}
            QSpinBox, QDoubleSpinBox {background:#0e0e12; border:1px solid #34343b;
                border-radius:8px; padding:4px 7px; color:#faf9f6; font:14px 'Segoe UI';}
            QSpinBox:focus,QDoubleSpinBox:focus {border-color:#70baff;}
            QPushButton#band {padding:3px; border:1px solid #303037; border-radius:10px;
                background:#18181d; color:#c7c7d0; font:13px 'Segoe UI';}
            QPushButton#band:hover {background:#24242d;}
            QPushButton#band:checked {background:#172a40; border-color:#70baff; color:#cde6ff;}
        """)
        layout=QVBoxLayout(self)
        layout.setContentsMargins(22,18,22,18)
        layout.setSpacing(14)
        self.live=Toggle("实时试听")
        self.live.setToolTip("开启后用当前播放内容试听草稿。关闭或取消可回到编辑前的声音。")
        self.live.toggled.connect(self.audition)
        self.clock=label("","foot")
        self.title=label("基于 "+name if name else "当前曲线","keyCap")
        self.title.setMaximumWidth(240)
        self.title.setToolTip(name or "当前曲线")
        layout.addLayout(row(label("参数均衡器","title"),self.title,None,self.clock,
                             label("实时试听","artistLine"),self.live,space=12))
        middle=QHBoxLayout()
        middle.setSpacing(12)
        layout.addLayout(middle,1)
        chart=card(middle)
        middle.setStretch(0,1)
        self.gain_box=QPushButton("计入前级",checkable=True,objectName="chip")
        self.gain_box.setFixedSize(86,33)
        self.gain_box.setToolTip("只切换图中总曲线的显示。实际播放始终使用自动前级。")
        self.gain_box.toggled.connect(self.paint_response)
        key=label("┄  单段","artistLine")
        key.setStyleSheet("color:#70baff;")
        chart.addLayout(row(label("━  总曲线","gain"),key,None,self.gain_box,space=14))
        self.graph=ResponseGraph()
        self.graph.picked.connect(self.pick)
        self.graph.moved.connect(lambda f,g:self.change(hz=f,db=g))
        self.graph.width_step.connect(self.wheel_q)
        chart.addWidget(self.graph,1)
        self.total=label("","artistLine")
        self.headroom=label("","gain")
        chart.addLayout(row(self.total,None,self.headroom))

        controls=card(middle)
        controls.parentWidget().setFixedWidth(245)
        controls.setSpacing(7)
        self.current=label("","section")
        self.reset_band=button("还原本段",self.restore_band,"more")
        controls.addLayout(row(self.current,None,self.reset_band))
        controls.addStretch()
        self.numbers={}
        self.sliders={}
        for k,text,lo,hi,step in (("hz","频率 · Hz",20,20000,1),("q","Q 值",.1,10,.05),("db","增益 · dB",-6,6,.1)):
            field=QSpinBox() if k=="hz" else QDoubleSpinBox()
            field.setAccessibleName(text)
            field.setButtonSymbols(QAbstractSpinBox.NoButtons)
            field.setAlignment(Qt.AlignCenter)
            field.setFixedWidth(83)
            field.setKeyboardTracking(False)
            field.setRange(lo,hi)
            field.setSingleStep(step)
            field.valueChanged.connect(lambda v,key=k:self.change(**{key:v}))
            self.numbers[k]=field
            bar=QSlider(Qt.Horizontal)
            if k=="hz":bar.setRange(0,3000)
            else:bar.setRange(round(lo*100),round(hi*100))
            bar.setAccessibleName(text+"滑杆")
            bar.setFixedHeight(24)
            bar.valueChanged.connect(lambda v,key=k:self.slide(key,v))
            self.sliders[k]=bar
            controls.addLayout(row(label(text,"artistLine"),None,field))
            controls.addWidget(bar)
            controls.addStretch()
        controls.addWidget(label("Q 值越大，影响的频带越窄。","foot",True))

        group=card(layout)
        self.revert=button("撤销全部修改",self.restore_all,"more")
        self.zero=button("增益归零",self.zero_gains,"more")
        group.addLayout(row(label("十段峰值滤波器","section"),label("Hz  /  dB","foot"),None,self.zero,self.revert,space=16))
        strip=QHBoxLayout()
        strip.setSpacing(6)
        group.addLayout(strip)
        self.tabs=[]
        for i in range(10):
            tab=QPushButton(checkable=True,objectName="band")
            tab.setFixedHeight(57)
            tab.clicked.connect(lambda _,j=i:self.pick(j))
            strip.addWidget(tab,1)
            self.tabs.append(tab)
        self.hint=label("","foot",True)
        self.cancel=button("取消",self.reject)
        self.commit=button("应用到电脑",self.accept,"primary")
        self.commit.setMinimumWidth(115)
        footer=row(self.hint,self.cancel,self.commit,space=12)
        footer.setStretch(0,1)
        layout.addLayout(footer)
        for b in self.findChildren(QPushButton):b.setAutoDefault(False)
        # 合并拖动期间的中间值，避免在十毫秒交叉淡化期间反复重建处理链。
        self.timer=QTimer(self,interval=22,singleShot=True)
        self.timer.timeout.connect(self.audition)
        self.pick(self.index)
        screen=window.screen().availableGeometry()
        self.resize(min(972,screen.width()-40),min(650,screen.height()-70))

    def pick(self,i):
        self.index=i
        self.current.setText(f"第 {i+1} 段")
        c=self.curve
        for k,field in self.numbers.items():
            value=getattr(c,k)[i]
            with QSignalBlocker(field):field.setValue(value)
            bar=self.sliders[k]
            with QSignalBlocker(bar):
                bar.setValue(round(1000*log10(value/20)) if k=="hz" else round(value*100))
        for j,tab in enumerate(self.tabs):
            tab.setChecked(j==i)
            tab.setText(f"{c.hz[j]}\n{db_text(c.db[j])}")
            tab.setAccessibleName(f"第 {j+1} 段，{c.hz[j]} Hz，Q {c.q[j]:.2f}，{db_text(c.db[j])} dB")
            tab.setToolTip(tab.accessibleName())
        self.paint_response()

    def paint_response(self):
        c,i=self.curve,self.index
        self.graph.set_curve(c,self.rate,i,self.gain_box.isChecked())
        eq=self.graph.engine
        self.clock.setText(f"{self.rate/1000:g} kHz")
        self.headroom.setText(f"自动前级  {eq.preamp_db:.2f} dB")
        hz=c.hz[i]
        if hz<=self.graph.limit:
            value=level(eq.frequency_response(hz,preamp=self.gain_box.isChecked()))
            self.total.setText(f"{hz} Hz  ·  合计 {db_text(value)} dB")
        else:self.total.setText("此段超出当前采样范围")
        dirty=c!=self.start
        self.commit.setEnabled(dirty and max(c.hz)<=self.graph.limit)
        self.revert.setEnabled(dirty)
        if max(c.hz)>self.graph.limit:
            text=f"当前采样率下，超过 {self.graph.limit} Hz 的段已旁路。请降低频率。"
        elif self.live.isChecked():
            text="正在试听草稿。关闭试听可对比修改前的声音，取消会恢复原设置。"
        else:
            text="拖动圆点调频率和增益，滚轮调 Q。仅影响电脑播放，不写入耳机。"
        self.hint.setText(text)

    def set_rate(self,rate):
        if rate==self.rate:return
        self.rate=rate
        clean=self.curve==self.start
        self.start=Parametric.from_curve(self.original,rate)
        if clean:self.curve=self.start
        self.pick(self.index)
        self.audition()

    def slide(self,key,value):
        v=round(20*10**(value/1000)) if key=="hz" else value/100.
        self.change(**{key:v})

    def wheel_q(self,step):
        q=round(self.curve.q[self.index]+.05*step,2)
        self.change(q=min(10.,max(.1,q)))

    def change(self,**values):
        self.replace(self.curve.edit(self.index,**values))

    def restore_band(self):
        i=self.index
        self.change(hz=self.start.hz[i],q=self.start.q[i],db=self.start.db[i])

    def restore_all(self):
        self.replace(self.start)

    def zero_gains(self):
        self.replace(Parametric(self.curve.hz,self.curve.q,FLAT))

    def replace(self,curve):
        self.curve=curve
        self.pick(self.index)
        if self.live.isChecked() and not self.timer.isActive():self.timer.start()

    def audition(self,*toggled):
        self.timer.stop()
        if toggled:self.paint_response()
        if self.live.isChecked():
            self.preview.emit(self.original if self.curve==self.start else self.curve)
        else:self.preview.emit(self.audible)

    def done(self,code):
        self.timer.stop()
        super().done(code)
