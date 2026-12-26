"""Presentation controls used by the six desktop sections."""
from PySide6.QtCore import Qt, QRectF, Signal, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QSizePolicy, QAbstractButton, QButtonGroup, QComboBox, QGridLayout, QLabel, QPushButton, QWidget, QStyle, QStyleOptionButton,
)


STYLE = """
QWidget {color:#f2f2f4; font:14px "Segoe UI Variable","Microsoft YaHei UI";}
QInputDialog, QInputDialog QLineEdit, QMainWindow, QStackedWidget, QScrollArea, QWidget#paper, QMessageBox {background:#0b0b0d;}
QFrame#sidebar {background:#0e0e11; border-right:1px solid #202023;}
QFrame#settings {border-left:1px solid #29292d;}
QLabel#brand {font-size:16px; font-weight:600;}
QLabel#songTitle {font-size:15px; font-weight:550;}
QLabel#artistLine {font-size:13px; color:#d5d5dc;}
QLabel#section {font-size:15px; font-weight:550;}
QLabel#keyCap {font-size:12px; padding:3px 7px; color:#bebec6; border:1px solid #34343b; border-radius:6px; background:#1e1e22;}
QWidget#sidebar QLabel#note {font-size:12px;}
QLabel#title {font-size:26px; font-weight:300;}
QLabel#note, QPushButton#status {color:#9c9ca3; font-size:13px;}
QLabel#foot {color:#90909a; font-size:12px;}
QLabel#value {color:#9c9ca3;}
QLabel#gain {font-size:13px; font-weight:500; color:ACCENT;}
QLabel#number {font-size:54px; font-weight:200;}
QLabel#unit {font-size:20px; color:#9c9ca3; padding-bottom:9px;}
QFrame#card {background:#141417; border:1px solid #252528; border-radius:16px;}
QFrame#divider {background:#252528; min-height:1px; max-height:1px;}
QFrame#segments {background:#1b1b1f; border-radius:14px;}
QPushButton, QComboBox, QLineEdit, QSpinBox, QTimeEdit {
    background:#1b1b1f; border:1px solid #2c2c31; padding:7px 9px; border-radius:10px;
}
QComboBox QLineEdit {border:none; padding:0;}
QComboBox::drop-down {width:22px; border:none;}
QComboBox::down-arrow {width:0; height:0;}
QComboBox QAbstractItemView, QMenu {background:#141417; border:1px solid #29292e;
    selection-background-color:#303036; selection-color:ACCENT;}
QMenu {padding:5px;}
QMenu::item {padding:9px 22px; border-radius:8px;}
QMenu::item:disabled {color:#8b8b93;}
QMenu::item:checked {color:ACCENT;}
QMenu#trayMenu::item {padding:8px 18px 8px 26px;}
QMenu#trayMenu::indicator {left:8px; width:10px; height:10px; border:0; border-radius:5px; background:transparent;}
QMenu#trayMenu::indicator:checked {background:ACCENT;}
QMenu#trayMenu::indicator:checked:disabled {background:#8b8b93;}
QMenu::separator {height:1px; background:#28282c; margin:4px 12px;}
QPushButton#nav {border:none; padding:0; background:transparent; color:#9c9ca3;}
QPushButton#nav:checked {background:#202024; color:#f2f2f4; border-radius:10px;}
QPushButton#segment {background:transparent; padding:0; border-radius:10px; color:#9c9ca3; border:none;}
QPushButton#status, QPushButton#more, QPushButton#row {
    border:none; padding:0; background:transparent; color:#9c9ca3;
}
QPushButton#row {text-align:left; color:#c0c0ca; padding:6px 4px;}
QPushButton#status:hover, QPushButton#row:hover, QPushButton#more:hover {color:ACCENT;}
QPushButton#chip {background:transparent; color:#9c9ca3; border:1px solid #28282d;
    border-radius:16px; padding:0 6px; font-size:12px;}
QPushButton#chip:checked {background:SOFT; color:#f2f2f4; border-color:EDGE;}
QPushButton:hover, QPushButton#chip:hover, QPushButton#segment:hover, QPushButton#nav:hover,
QComboBox:hover, QMenu::item:selected {background:#25252a;}
QPushButton#primary, QPushButton#segment:checked {background:ACCENT; color:#0b0b0d; border:none; font-weight:500;}
QPushButton:disabled, QPushButton#segment:disabled, QPushButton#primary:disabled, QComboBox:disabled,
QCheckBox:disabled, QPushButton#chip:disabled {color:#787882; background:transparent;}
QComboBox#field {background:transparent; border:none; color:#a9a9b2; padding:4px 0;}
QComboBox#field:enabled:hover {background:#222226; color:ACCENT;}
QSlider::groove:horizontal {background:#252529; height:4px; border-radius:2px;}
QSlider::groove:vertical {background:#252529; width:4px; border-radius:2px;}
QSlider::handle {background:ACCENT; border:4px solid #0b0b0d; border-radius:10px;}
QSlider::handle:horizontal {width:12px; margin:-8px 0;}
QSlider::handle:vertical {height:12px; margin:0 -8px;}
QSlider::handle:disabled {background:#686870;}
QScrollBar:vertical {background:transparent; width:5px;}
QScrollBar::handle:vertical {background:#313136; min-height:32px; border-radius:2px;}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
QCheckBox::indicator {width:14px; height:14px; background:#303036; border:1px solid #626267; border-radius:7px;}
QCheckBox::indicator:checked {background:ACCENT; border-color:ACCENT;}
"""


def theme(accent):
    return (STYLE.replace("ACCENT", accent)
            .replace("SOFT", "#29" + accent[1:])
            .replace("EDGE", "#66" + accent[1:]))


class Toggle(QAbstractButton):
    """A two-state control with the numeric values from the device report."""
    def __init__(self, label, on_value=1):
        super().__init__()
        self.setAccessibleName(label)
        self.setCheckable(True)
        self.setFixedSize(42, 26)
        self.on_value = on_value

    def currentData(self):
        return self.on_value if self.isChecked() else 1 - self.on_value

    def paintEvent(self, event):
        active = self.isChecked()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            if not self.isEnabled():
                painter.setOpacity(.5)
            accent = self.window().accent
            painter.setPen(QPen(accent) if self.hasFocus() else Qt.NoPen)
            painter.setBrush(accent if active else QColor("#222226"))
            painter.drawRoundedRect(QRectF(.5, 1, 41, 24), 12, 12)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#0b0b0d" if active else "#9c9ca3"))
            painter.drawEllipse(21 if active else 3, 4, 18, 18)


class Chips(QWidget):
    """Compact, keyboard-accessible preset choices. Reports determine selection."""
    picked = Signal(object)

    def __init__(self, options):
        super().__init__()
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        self.rebuild(options)

    def rebuild(self, options, menu=None):
        grid = self.layout()
        while grid.count():
            button = grid.takeAt(0).widget()
            if isinstance(button, QAbstractButton):
                self.group.removeButton(button)
            button.hide()
            button.deleteLater()
        self.page = 0
        self.selected = None
        self.paged = bool(menu and len(options) > 15)
        # 八个预设加「＋」正好三行，避免最后一行只剩添加按钮。
        columns = 3 if menu and len(options) == 8 else 4
        self.values = list(options)
        self.names = options
        for i, (value, name) in enumerate(options.items()):
            button = QPushButton(name, checkable=True, objectName="chip")
            button.setFixedHeight(33)
            button.setCursor(Qt.PointingHandCursor)
            if menu:
                button.setToolTip(name + " · 右键管理")
                button.setAccessibleName(name)
                button.setMinimumWidth(0)
                button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
                button.setContextMenuPolicy(Qt.CustomContextMenu)
                button.customContextMenuRequested.connect(
                    lambda point, k=value, b=button: menu(k, b.mapToGlobal(point)))
            self.group.addButton(button, i)
            button.clicked.connect(lambda _, v=value: self.picked.emit(v))
            grid.addWidget(button, (i % 12 if self.paged else i) // columns, i % columns)

        if menu:
            self.add = QPushButton("＋", objectName="chip")
            self.add.setFixedHeight(33)
            self.add.setToolTip("添加预设")
            self.add.setAccessibleName("添加预设")
            self.add.clicked.connect(lambda: menu(None, self.add.mapToGlobal(self.add.rect().bottomLeft())))
            if self.paged:
                self.prev = QPushButton("‹", objectName="chip")
                self.next = QPushButton("›", objectName="chip")
                self.counter = QLabel(objectName="note", alignment=Qt.AlignCenter)
                self.prev.setAccessibleName("上一页预设")
                self.next.setAccessibleName("下一页预设")
                self.prev.clicked.connect(lambda: self.show_page(self.page - 1))
                self.next.clicked.connect(lambda: self.show_page(self.page + 1))
                for col, control in enumerate((self.prev, self.counter, self.next, self.add)):
                    control.setFixedHeight(33)
                    grid.addWidget(control, 3, col)
                self.show_page(0)
            else:
                grid.addWidget(self.add, len(options) // columns, len(options) % columns)
            for col in range(4):
                grid.setColumnStretch(col, int(col < columns))
            QTimer.singleShot(0, self, self.elide_names)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.elide_names()

    def elide_names(self):
        if hasattr(self, "add"):
            for i, name in enumerate(self.names.values()):
                button = self.group.button(i)
                label = button.fontMetrics().elidedText(name, Qt.ElideRight, max(18, button.width() - 12))
                button.setText(label.replace("&", "&&"))

    def show_page(self, page):
        last = (len(self.values) - 1) // 12
        self.page = max(0, min(last, page))
        for index in range(len(self.values)):
            self.group.button(index).setVisible(index // 12 == self.page)
        self.prev.setEnabled(self.page > 0)
        self.next.setEnabled(self.page < last)
        self.counter.setText(f"{self.page+1} / {last+1}")
        QTimer.singleShot(0, self, self.elide_names)

    def select(self, value):
        if self.paged and self.selected != value and value in self.values:
            self.show_page(self.values.index(value) // 12)
        self.selected = value
        self.group.setExclusive(False)
        for i, item in enumerate(self.values):
            self.group.button(i).setChecked(item == value)
        self.group.setExclusive(True)

    def currentIndex(self):
        return self.group.checkedId()

    def currentText(self):
        button = self.group.checkedButton()
        return self.names[self.values[self.currentIndex()]] if button else ""


class NavigationButton(QPushButton):
    def __init__(self, symbol, name):
        super().__init__(name, checkable=True, objectName="nav")
        self.symbol = symbol
        self.setFixedHeight(44)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, event):
        # Draw the standard button background and keep the glyph in its own column.
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        with QPainter(self) as painter:
            self.style().drawControl(QStyle.CE_PushButton, option, painter, self)
            checked = self.isChecked()
            color = self.window().accent if checked else QColor("#93939e")
            self.draw_symbol(painter, color)
            painter.setFont(self.font())
            painter.setPen(QColor("#f2f2f4" if checked else "#9c9ca3"))
            painter.drawText(46, 0, self.width()-50, self.height(), Qt.AlignLeft | Qt.AlignVCenter, self.text())

    def draw_symbol(self, painter, color):
        painter.save()
        painter.translate(13, (self.height() - 20) / 2)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(color, 1.55, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        if self.symbol == "sound":
            speaker = QPainterPath()
            speaker.moveTo(2, 7)
            for x, y in [(5, 7), (10, 3), (10, 17), (5, 13), (2, 13)]:
                speaker.lineTo(x, y)
            speaker.closeSubpath()
            painter.drawPath(speaker)
            painter.drawArc(QRectF(5, 5, 10, 10), -40 * 16, 80 * 16)
            painter.drawArc(QRectF(2, 2, 16, 16), -45 * 16, 90 * 16)
        elif self.symbol == "eq":
            for x, top, bottom in ((3, 7, 13), (7, 3, 17), (11, 6, 14), (15, 4, 16), (19, 8, 12)):
                painter.drawLine(x, top, x, bottom)
        elif self.symbol == "device":
            painter.drawArc(QRectF(2, 2, 16, 17), 0, 180 * 16)
            for left in (2, 14):
                painter.drawRoundedRect(QRectF(left, 10, 4, 7.5), 1.5, 1.5)
        elif self.symbol == "bluetooth":
            glyph = QPainterPath()
            glyph.moveTo(4, 5)
            for x, y in ((15, 14), (10, 18), (10, 2), (15, 6), (4, 15)):
                glyph.lineTo(x, y)
            painter.drawPath(glyph)
        elif self.symbol == "settings":
            for y, knob in ((5, 12), (10, 7), (15, 13)):
                painter.drawLine(2, y, knob - 2, y)
                painter.drawLine(knob + 2, y, 18, y)
                painter.drawEllipse(QRectF(knob - 1.8, y - 1.8, 3.6, 3.6))
        elif self.symbol == "sync":
            for _ in range(2):
                painter.drawArc(QRectF(2.5, 2.5, 15, 15), 25 * 16, 133 * 16)
                painter.drawLine(17, 3, 17, 7)
                painter.drawLine(17, 7, 13, 7)
                painter.translate(20, 20)
                painter.rotate(180)
        painter.restore()


class Swatch(QPushButton):
    def __init__(self, item):
        super().__init__()
        self.setAccessibleName(item["name"])
        self.setToolTip(item["name"])
        self.setFixedSize(34, 34)
        self.setCursor(Qt.PointingHandCursor)
        self.fill = QColor(item["swatch"])
        self.setCheckable(True)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            if self.isChecked() or self.hasFocus() or self.underMouse():
                painter.setPen(QPen(self.window().accent if self.isChecked() else QColor("#797980"), 1.7))
                painter.drawEllipse(QRectF(2, 2, 30, 30))
            painter.setBrush(self.fill)
            painter.setPen(QColor(255, 255, 255, 46))
            painter.drawEllipse(QRectF(6, 6, 22, 22))


def draw_chevron(painter, x, y):
    painter.setRenderHint(QPainter.Antialiasing)
    painter.drawLine(x - 4, y - 2, x, y + 2)
    painter.drawLine(x, y + 2, x + 4, y - 2)


class DropChoice(QComboBox):
    """Qt's platform arrow can disappear when a dark style sheet is applied."""
    def paintEvent(self, event):
        super().paintEvent(event)
        if self.count() > 0 and self.isEnabled():
            with QPainter(self) as painter:
                painter.setPen(QPen(QColor("#b3b3bc"), 1.3))
                draw_chevron(painter, self.width() - 13, self.height() // 2)


class FieldChoice(QComboBox):
    """A right-aligned value that retains native combo box keyboard and popup behavior."""
    def paintEvent(self, event):
        with QPainter(self) as painter:
            active = self.isEnabled() and (self.underMouse() or self.hasFocus())
            painter.setPen(self.window().accent if active else QColor("#9c9ca3"))
            value = self.currentText() or self.placeholderText()
            area = self.rect().adjusted(0, 0, -18 if self.isEnabled() else 0, 0)
            label = self.fontMetrics().elidedText(value, Qt.ElideRight, area.width())
            painter.drawText(area, Qt.AlignRight | Qt.AlignVCenter, label)
            if self.isEnabled():
                draw_chevron(painter, self.width() - 7, self.height() // 2)
