from pathlib import Path
import math
from PySide6.QtCore import QTimer, QUrl, Qt, QPointF, QRectF, Signal, QEvent
from PySide6.QtGui import QPen, QBrush, QColor, QPainter, QPainterPath, QPixmap, QLinearGradient, QFont
from PySide6.QtWidgets import QWidget, QLabel, QVBoxLayout, QHBoxLayout, QPushButton, QFrame, QSizePolicy, QStackedLayout
from device import ROOT

ACCENT="#EEE4D6"
BLUE="#389aff"
GRAY="#999CA7"

def label(text="", role="note", wrap=False):
    w=QLabel(str(text),objectName=role)
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(wrap)
    if wrap: w.setMinimumWidth(0)
    return w

def button(text, fn, role=""):
    b=QPushButton(text,objectName=role)
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(lambda _checked=False:fn())
    return b

def row(*items, space=8):
    box=QHBoxLayout()
    box.setSpacing(space)
    for item in items:
        if item is None: box.addStretch()
        elif isinstance(item,QWidget): box.addWidget(item)
        else: box.addLayout(item)
    return box

def card(layout, title=None, extra=None):
    shell=QFrame(objectName="card")
    inner=QVBoxLayout(shell)
    inner.setContentsMargins(18,16,18,17)
    inner.setSpacing(12)
    if title:
        head=row(label(title,"section"), None)
        if extra is not None: head.addWidget(extra)
        inner.addLayout(head)
    layout.addWidget(shell)
    return inner

class Stage(QWidget):
    zoomChanged=Signal(int)

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
        self.stack=QStackedLayout(self)
        self.image=QLabel(alignment=Qt.AlignCenter)
        self.image.installEventFilter(self)
        self.zoom=100
        self.image.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
        self.stack.addWidget(self.image)
        self.viewer=None
        self.page=0
        self.mode="off"
        self.online=False
        self.live=False
        self.failed=False
        self.fallback=QPixmap(str(ROOT/'assets/eh500.png'))

    def resizeEvent(self,e):
        super().resizeEvent(e)
        self.update_image()

    def update_image(self):
        if not self.fallback.isNull():
            self.image.setPixmap(self.fallback.scaled(self.size()*(.97*self.zoom/100),Qt.KeepAspectRatio,Qt.SmoothTransformation))

    def change_zoom(self,step):
        self.zoom=max(60,min(200,self.zoom+step)) if step else 100
        if self.viewer and (root:=self.viewer.rootObject()):
            root.setProperty("zoom",self.zoom/100)
            if not step:root.resetView()
        if self.stack.currentWidget() is self.image:self.update_image()
        self.zoomChanged.emit(self.zoom)

    def eventFilter(self,watched,event):
        if event.type()==QEvent.Wheel and event.angleDelta().y():
            self.change_zoom(10 if event.angleDelta().y()>0 else -10)
            event.accept()
            return True
        if event.type()==QEvent.MouseButtonDblClick and event.button()==Qt.LeftButton:
            self.change_zoom(0)
            return True
        return super().eventFilter(watched,event)

    def set_live(self, enabled):
        self.live=enabled
        if enabled and not self.viewer and not self.failed:
            try:
                from PySide6 import QtQuick3D
                from PySide6.QtQuickWidgets import QQuickWidget
                q=QQuickWidget(self)
                q.setResizeMode(QQuickWidget.SizeRootObjectToView)
                q.setClearColor(QColor("#0b0b0d"))
                q.sceneGraphError.connect(self.fail)
                q.setSource(QUrl.fromLocalFile(str(ROOT/'Stage.qml')))
                if q.rootObject() is None:
                    self.fail()
                    return
                self.viewer=q
                q.installEventFilter(self)
                q.rootObject().setProperty("zoom",self.zoom/100)
                self.stack.addWidget(q)
                q.rootObject().unavailable.connect(self.fail)
                q.rootObject().setProperty("asset",QUrl.fromLocalFile(str(ROOT/'assets/eh500.glb')))
            except (ImportError, RuntimeError):
                self.fail()
                return
        self.sync()

    def fail(self,*_):
        self.failed=True
        QTimer.singleShot(0,self.sync)

    def sync(self):
        use=self.live and self.viewer is not None and not self.failed
        self.stack.setCurrentWidget(self.viewer if use else self.image)
        if not use: self.update_image()
        if self.viewer is not None and (root:=self.viewer.rootObject()) is not None:
            for k,v in [('active',use and self.isVisible()),('online',self.online),('mode',self.mode),('page',self.page)]:
                root.setProperty(k,v)

    def showEvent(self,e):
        super().showEvent(e)
        self.sync()

    def hideEvent(self,e):
        super().hideEvent(e)
        if self.viewer is not None and (root:=self.viewer.rootObject()) is not None:
            root.setProperty("active",False)


class Bands(QWidget):
    """十段目标曲线。标尺对称，起点为 0 dB，键盘和鼠标均可调。"""
    changed=Signal(list)
    def __init__(self, frequencies):
        super().__init__()
        self.freqs=frequencies
        self.values=[0.0]*len(frequencies)
        self.response=(0.,0.)
        self.setMinimumSize(312,224)
        self.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Fixed)
        self.setFixedHeight(242)
        self.drag=None
        self.index=0
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName("十段均衡器，左右选频点，上下调节，双击归零")
        self.setToolTip("拖动调节，双击单段归零。方向键切换频点或微调。")

    def set_values(self, values):
        if len(values)!=10 or any(not math.isfinite(float(x)) or abs(float(x))>6 for x in values):
            raise ValueError("Invalid EQ values")
        self.values=[float(v) for v in values]
        self.update()

    def set_response(self,db):
        self.response=tuple(db)
        self.update()

    def axis(self,i):
        return 20+(self.width()-40)*i/9

    def pos_index(self,x):
        return max(0,min(9,round((x-20)*9/(self.width()-40))))

    def edit(self,value):
        v=max(-6,min(6,round(value*10)/10))
        if v!=self.values[self.index]:
            self.values[self.index]=v
            self.update()
            self.changed.emit(self.values.copy())

    def mousePressEvent(self,e):
        if e.button()==Qt.LeftButton and 71<=e.position().y()<=213:
            self.drag=self.index=self.pos_index(e.position().x())
            self.mouseMoveEvent(e)

    def mouseReleaseEvent(self,e):
        self.drag=None

    def mouseDoubleClickEvent(self,e):
        self.index=self.pos_index(e.position().x())
        self.drag=None
        self.edit(0)

    def mouseMoveEvent(self,e):
        if self.drag is not None:
            self.edit((142-e.position().y())*6/61)

    def keyPressEvent(self,e):
        if e.key() in [Qt.Key_Left,Qt.Key_Right]:
            self.index=max(0,min(9,self.index+(1 if e.key()==Qt.Key_Right else -1)))
            self.update()
        elif e.key() in [Qt.Key_Down,Qt.Key_Up]:
            self.edit(self.values[self.index]+(.1 if e.key()==Qt.Key_Up else -.1))
        elif e.key()==Qt.Key_Home:
            self.edit(0)
        else:super().keyPressEvent(e)

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            font=QFont("Segoe UI")
            font.setPixelSize(11 if self.width()<360 else 12)
            p.setFont(font)
            path=QPainterPath()
            scale=20/max(6.,max(map(abs,self.response)))
            for i,g in enumerate(self.response):
                x,y=self.axis(9*i/(len(self.response)-1)),26-g*scale
                if i:path.lineTo(x,y)
                else:path.moveTo(x,y)
            p.setPen(QPen(QColor(ACCENT),1.8))
            p.drawPath(path)
            path.lineTo(self.axis(9),51);path.lineTo(self.axis(0),51)
            fill=QLinearGradient(0,0,0,52)
            fill.setColorAt(0,QColor(236,224,206,85));fill.setColorAt(1,QColor(236,224,206,0))
            p.fillPath(path,fill)
            for i,v in enumerate(self.values):
                x=self.axis(i)
                y=142-61*v/6
                focus=self.hasFocus() and i==self.index
                p.setPen(QColor(BLUE if focus else ACCENT))
                p.drawText(QRectF(x-19,48,38,23),Qt.AlignCenter,f'{v:+.1f}' if v else '0')
                p.setPen(QPen(QColor('#30333b' if focus else '#25262c'),12,Qt.SolidLine,Qt.RoundCap))
                p.drawLine(QPointF(x,81),QPointF(x,203))
                p.setPen(QPen(QColor(BLUE),12,Qt.SolidLine,Qt.RoundCap))
                p.drawLine(QPointF(x,142),QPointF(x,y+.01))
                p.setPen(QPen(QColor(BLUE),1.7))
                p.setBrush(QColor('#fcfcfe'))
                p.drawEllipse(QPointF(x,y),6.4,6.4)
                p.setPen(QColor(GRAY))
                f=self.freqs[i]
                p.drawText(QRectF(x-19,215,38,20),Qt.AlignCenter,str(f) if f<1000 else str(f//1000)+'k')


class BatteryGraph(QWidget):
    def __init__(self):
        super().__init__()
        self.data=[]
        self.setFixedHeight(112)
    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QColor("#303037"))
            for y in (12,50,88):p.drawLine(0,y,self.width(),y)
            if not self.data:
                p.setPen(QColor(GRAY))
                p.drawText(self.rect(),Qt.AlignCenter,"连接后记录电量")
                return
            start=self.data[0][0]
            span=max(self.data[-1][0]-start,60)
            last=None
            for when,pct in self.data:
                point=QPointF(4+(self.width()-8)*(when-start)/span,88-pct*.76)
                p.setPen(QPen(QColor(ACCENT),2))
                if last and when-last[0]<=600:p.drawLine(last[1],point)
                p.setBrush(QColor(ACCENT));p.drawEllipse(point,1.7,1.7)
                last=(when,point)
            from datetime import datetime
            p.setPen(QColor(GRAY))
            for t,align in [(start,Qt.AlignLeft),(self.data[-1][0],Qt.AlignRight)]:
                p.drawText(QRectF(0,90,self.width(),20),align|Qt.AlignVCenter,datetime.fromtimestamp(t).strftime('%H:%M'))
