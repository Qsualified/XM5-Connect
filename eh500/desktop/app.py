"""EH500 Connect 桌面入口。--self-test 使用独立临时数据，不打开物理设备。"""
import sys
import os
from pathlib import Path

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
CHECK=sys.argv[1:]==["--self-test"]
HOME=ROOT.parent/"local-captures" if CHECK else Path(os.environ.get("LOCALAPPDATA",Path.home()))/"EH500 Connect"
HOME.mkdir(parents=True,exist_ok=True)
if sys.stderr is None:
    sys.stderr=(HOME/("check.log" if CHECK else "error.log")).open("a",encoding="utf8",buffering=1)
if sys.stdout is None:sys.stdout=sys.stderr

from PySide6.QtWidgets import QApplication
from PySide6.QtNetwork import QLocalServer,QLocalSocket
from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon


def main():
    app=QApplication(["EH500 Connect"])
    app.setApplicationName("EH500 Connect")
    app.setStyle("Fusion")
    if os.name=="nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Simgot.EH500.Connect")
    app.setWindowIcon(QIcon(str(ROOT/"assets/pixel.ico")))
    # Windows 本机命名管道。再次启动只唤醒已有窗口。
    import hashlib
    name="EH500.Connect."+hashlib.sha256(str(HOME).encode()).hexdigest()[:18]
    if CHECK:name+=f".check.{os.getpid()}"
    client=QLocalSocket()
    client.connectToServer(name)
    if client.waitForConnected(600):
        # 旧版刚连通就退出，托盘实例没显示窗口也会被当作启动成功。
        client.write(b"show\n")
        client.flush()
        if not client.canReadLine():client.waitForReadyRead(9000)
        ok=bytes(client.readLine()).strip()==b"visible"
        client.disconnectFromServer()
        return 0 if ok else 3
    server=QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    if not server.listen(name):
        raise RuntimeError(server.errorString())
    if CHECK:
        from tools.preview import check
        try:
            test=QLocalSocket()
            test.connectToServer(name)
            assert test.waitForConnected(1000)
            test.disconnectFromServer()
            return check(app,HOME)
        finally:
            server.close()
    from window import Window
    win=Window(HOME)
    def wake():
        while server.hasPendingConnections():
            conn=server.nextPendingConnection()
            ok=win.restore()
            conn.write(b"visible\n" if ok else b"failed\n")
            conn.flush()
            conn.disconnectFromServer()
            conn.deleteLater()
    server.newConnection.connect(wake)
    app.aboutToQuit.connect(win.shutdown)
    if sys.argv[1:]!=["--tray"] or not win.tray:
        if not win.restore():
            win.shutdown()
            server.close()
            return 3
    if server.hasPendingConnections():QTimer.singleShot(0,wake)
    result=app.exec()
    server.close()
    return result


if __name__=="__main__":
    raise SystemExit(main())
