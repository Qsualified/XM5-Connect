# 杰理 RCSP 依赖

来源为 [Jieli-Tech / WeChat-Mini-Program-OTA 的 CommonJS 发布目录](https://github.com/Jieli-Tech/WeChat-Mini-Program-OTA/tree/6db11194ba53e9f0caf08321bbbd683a7d904d60/lib/cjs)，版本 2.2.0，原始 [Apache 2.0 许可证](LICENSE) 随附。保留原文件名和内容。使用 [认证和初始化 API](https://doc.zh-jieli.com/Apps/Wechat/ota/zh-cn/master/developmentv2/development_desc.html) 和 [RCSP 协议](https://doc.zh-jieli.com/SDKWiki/master/Jieli-Tech/Android-JL_Bluetooth/architecture/rcsp-protocol.html) 的常规通信能力。项目没有集成固件更新流程。

| 文件 | SHA-256 |
| --- | --- |
| jl_rcsp_2.2.0_ota.js | 479574A737023157D6087C4C959E8164B869F46D6989835633C3175214880466 |
| jl_rcsp_2.2.0_ota.d.ts | 39BEBAB79F8391EB83082A76DF147E35A1EE7021B67D8E7B7F0CD537FB098DD6 |

Windows 端入口见 [jl-session.cjs](../../desktop/native/jl-session.cjs) 和 [Modern.cs](../../desktop/native/Modern.cs)。蓝牙组件使用构建时定位的本机 Node.js 24。重建前请确认 node.exe 和 pythonw.exe 仍在原位置。构建脚本核对运行库校验值，应用启动时不在线下载依赖。
