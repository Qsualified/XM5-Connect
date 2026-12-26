# EH500 Connect · Windows 0.3.1

SIMGOT EH500 的独立 Windows 客户端。设备页显示电量、降噪状态和 Windows 选用的蓝牙编码。音乐页支持本地文件播放、均衡器和预设。通过 VB-CABLE 可将其他应用的共享播放送入 EQ，再输出到 EH500。

本目录与仓库根目录的 XM5 客户端分开构建。使用 Windows 原生蓝牙音频，实际编码由系统和耳机协商。设备支持列表中出现 LDAC 不代表 Windows 已经启用 LDAC。

## 构建和启动

在 Windows 11 x64 下准备 PowerShell 7、Python 3.14 x64、Node.js 24、.NET Framework 4.x 编译器及含 Windows.winmd 的 Windows SDK。以下命令从仓库根目录开始。建议使用已安装依赖的虚拟环境，或按下列步骤创建。

```powershell
Set-Location .\eh500
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Get-Command python.exe, pythonw.exe, node.exe
& .\desktop\build.ps1
& '.\EH500 Connect.exe'
```

[构建脚本](desktop/build.ps1)会记录当前工程目录、pythonw.exe 和 node.exe 的位置。移动目录、换机或更换解释器后需重新构建。界面版本见 [window.py](desktop/window.py)，本版沿用启动器的程序集版本 0.2.2.0。

1. 先在 Windows 中配对并连接 EH500，再打开客户端。若耳机控制无响应，请检查手机上的控制应用是否仍在占用设置连接。
2. 本地播放器可直接使用。跨应用 EQ 需要另装 [VB-CABLE](https://vb-audio.com/Cable/)，建议先将单个播放器的输出指定为 CABLE Input，再开启转发。将虚拟线路与耳机设为双声道、48 kHz。全局模式会临时切换系统默认播放设备。
3. 界面显示“低延迟”时使用单进程回环。多个应用同时发声、首音或音量状态不适合时使用设备混音。退出请使用托盘菜单。手动指定到 CABLE Input 的应用需要自行切回正常输出。

## 离线检查

从本目录、在同一 Python 环境中运行。测试使用合成信号和模拟耳机状态，不验证真实耳机、无线编解码或端到端延迟。

```powershell
python -B -X utf8 -m unittest discover -s desktop/tests
python -B -X utf8 -m unittest desktop.transport_lab.test_scheduler
node --test desktop/tests/jl-controls.test.cjs
```

## 目录和来源

- [desktop](desktop/) 包含界面、播放器、音频路由、模型、预设和 Windows 辅助程序。[research](research/) 仅保留蓝牙桥在编译时引用的四个 C# 文件。
- 交互和部分 Qt 实现源自 [Qsualified 的 XM5 Connect](https://github.com/Qsualified/XM5-Connect/tree/85258c04b3077651ec0a04417812796bbeca23e9/desktop)，保留[完整原许可](desktop/LICENSE-XM5.txt)和适用的再分发条件。
- [杰理 RCSP 2.2.0](vendor/jl-rcsp/README.md) 用于新版控制协议，随附 [Apache 2.0 许可](vendor/jl-rcsp/LICENSE)。构建脚本校验运行库。客户端不提供固件升级。
