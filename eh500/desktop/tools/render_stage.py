"""Render the model in a Qt surface that is never mapped on the desktop."""
import sys
from pathlib import Path
from PySide6 import QtQuick3D
from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtQuickWidgets import QQuickWidget

root=Path(__file__).resolve().parents[1]
app=QApplication([])
widget=QQuickWidget()
widget.setAttribute(Qt.WA_DontShowOnScreen)
widget.setResizeMode(QQuickWidget.SizeRootObjectToView)
widget.resize(610,640)
widget.setSource(QUrl.fromLocalFile(str(root/'Stage.qml')))
scene=widget.rootObject()
scene.setProperty('asset',QUrl.fromLocalFile(str(root/'assets/eh500.glb')))
scene.setProperty('page',0)
widget.show()
def save():
    im=widget.grabFramebuffer()
    print('ready',scene.property('loaded'),im.width(),im.height())
    ok=scene.property('loaded') and im.save(str(root/'assets/eh500.png'))
    app.exit(0 if ok and scene.property('loaded') else 1)
QTimer.singleShot(1800,save)
sys.exit(app.exec())
