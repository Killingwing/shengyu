# 声屿

声屿是 Windows 上的本地 AI 语音工作台。它可以把 Dot、豆包等运行中的语音应用接进房间，通过两条虚拟音频线与通话软件互通。连接两边后，可以选择耳机实时听双方的声音。

项目目前处于开发阶段。语音路由和监听在本机完成，声屿不保存录音。

## 从源码启动

需要 64 位 Windows、Python 3.10 或更新版本，以及 Microsoft Edge WebView2 Runtime。音频线路自检需要安装 [VB-CABLE 与 Hi-Fi Cable](https://vb-audio.com/Cable/)。进程回环要求 Windows 10 2004 或更新版本。

在项目目录运行：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe studio.py
```

创建虚拟环境后，也可以双击 `声屿.cmd` 启动。

1. 打开语音应用和外部通道，先结束正在进行的通话或语音。
2. 在语音房间选中两个应用，运行静音自检并进入房间。小号 QQ 的扬声器选 Hi-Fi Cable Input，麦克风选 CABLE Output。
3. 需要旁听时，选择本机耳机并开启监听。通话结束后，点「离开并恢复」。

同一程序的多个窗口可能共享音频设备设置。首次配置时，请在应用内确认麦克风和扬声器，避免用实体麦克风替代虚拟线路。

## 可选功能

- QQ 小号窗口需要另行安装 QQ 和 Sandboxie-Plus，并准备独立的 `ShengYuQQ` 沙箱。应用支持 `SHENGYU_QQ_EXE` 和 `SHENGYU_SANDBOXIE_START` 指定安装路径。
- QQ 外呼适配的本地依赖列在 `requirements-qq-outbound.txt`。机器人调用端是独立集成。
- 原声通话和监听可以直接使用标准音频线路。RVC 变声需要另配本机推理环境和音色。

## 测试与更新

在项目目录运行 `.\.venv\Scripts\python.exe -m unittest -q`。离线测试覆盖路由、窗口恢复、外呼保护和更新检查。实际通话和驱动需要在 Windows 上另外验收。

设置了正式发行源的构建可以在「使用指南」点「检查更新」。发现新版后，从 GitHub 发行页下载。

项目原创代码按 [MIT](LICENSE) 许可发布。第三方应用、模型和驱动适用各自许可。
