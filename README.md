# 声屿

声屿是 Windows 上的本地 AI 语音工作台。它可以把 Dot、豆包等运行中的语音应用接进房间，通过两条虚拟音频线与通话软件互通。连接两边后，可以选择耳机实时听双方的声音。

项目目前处于开发阶段。语音路由和监听在本机完成，声屿不保存录音。

## 软件截图

以下为 Windows 版声屿的实际软件界面。

### 语音房间

在同一个工作台中选择 AI 语音应用与外部通话通道，配置音频线路、进行自检并开启监听。

![声屿 Windows 语音房间主界面](docs/screenshots/voice-room.png)

### 添加小号页面

通过标签栏的「＋」添加 QQ 小号或微信小号工作区。

![声屿添加 QQ 和微信小号页面](docs/screenshots/add-account.png)

## Windows 便携版

把 `shengyu-windows-x64.zip` 解压到一个新目录，从解压后的 `Shengyu` 文件夹运行 `Shengyu.exe`。便携版自带 Python 运行时，需要微软 WebView2 和实际使用的音频驱动。用户的页面选择和房间设备恢复记录保存在 `%LOCALAPPDATA%\Shengyu`。

安装新版本前先结束语音，点击「离开并恢复」并退出声屿，再从新目录启动。每个发行包附带 SHA-256 校验文件。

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
3. 需要旁听时，选择本机扬声器或耳机并开启监听。通话结束后，点「离开并恢复」。

同一程序的多个窗口可能共享音频设备设置。首次配置时，请在应用内确认麦克风和扬声器，避免用实体麦克风替代虚拟线路。

## 可选功能

- 点击标签栏的「＋」可添加 QQ 小号页面。声屿会检查 QQ 与 Sandboxie Plus，缺少时提供官方或上游下载入口。安装后点击「重新检测」。使用前在 Sandboxie Plus 创建名为 `ShengYuQQ` 的独立沙箱。可用 `SHENGYU_QQ_EXE` 和 `SHENGYU_SANDBOXIE_START` 指定自定义安装路径。
- QQ 工作区内使用应用自己的窗口，主窗口和弹窗可叠放。用「窗口」菜单找回收起的窗口。关闭标签只隐藏界面。要退出小号，从工作区点「关闭应用」；若 QQ 仍留在后台，可确认后结束后台进程。
- 在「＋」添加「微信小号」，通过独立的 ShengyuWeChat 沙箱打开官方微信。首次点「打开微信」时，声屿用 Sandboxie Plus 创建独立登录环境。在微信窗口点「切换账号」后用小号扫码，桌面大号可继续登录。外部通道选「微信小号 · 独立沙箱」或「QQ 小号 · 独立沙箱」，仅在对应小号窗口内选择 Hi-Fi Cable Input 作为播放设备、CABLE Output 作为麦克风。同一应用的两个实例同时运行时，桌面账号的自动设备切换会要求先退出另一个实例。
- 已接入旧机器人的开发环境也会提供 QQ 机器人标签。

桌面窗口适配沿用 `window_workspace.NativeWorkspace`，由页面上方的工具区和下方的原生窗口区组成。适配模块负责识别自己拥有的进程和窗口，并提供 `preview_workspace(bounds)`、`detach()`、`pids()` 和 `close_application(force=False)`。声屿通过 `studio.WINDOW_ADAPTERS` 路由请求，在应用占用麦克风或语音房间活动时拦截关闭。
- QQ 外呼适配的本地依赖列在 `requirements-qq-outbound.txt`。机器人调用端是独立集成。
- 原声通话和监听可以直接使用标准音频线路。RVC 变声需要另配本机推理环境和音色。

## 微信小号和窗口排查

- 微信小号页的「放大」可铺满工作区，「恢复大小」回到原尺寸。登录窗口是否允许放大取决于微信版本。声屿只显示微信客户区，并关闭专用沙箱的彩色描边。
- 点击声屿主窗口的 × 或开始安装更新时，如果微信小号仍在运行，先确认是否一起退出。关闭小号时会结束其中的通话，登录资料保留在沙箱中。
- Sandboxie Plus 的驱动和服务负责隔离微信小号的文件、注册表和进程。首次安装需通过 Windows 授权。「使用指南 → 微信小号的 Sandboxie 提示」可以关闭当前 Windows 用户的管理器按需自动启动，此设置也适用于该用户的其他沙箱。已出现的管理器图标可从托盘右键退出，可在 Sandboxie Plus 设置的「在沙箱程序启动时运行管理器」选项重新启用。驱动和服务继续提供隔离。
- **Sandboxie 提示 SBIE2189（WeChatAppEx.exe）**：这是微信组件的 Chromium 兼容性提示。声屿在 ShengyuWeChat 沙箱中单独设置 SpecialImage=chrome,WeChatAppEx.exe。若旧提示仍开着，关闭提示后重新打开微信小号。遇到小程序或网页打不开时，记下微信和 Sandboxie Plus 的版本再复查。参见 [Sandboxie 的兼容性说明](https://sandboxie-plus.com/sandboxie/useelectrondetection/)。
- **弹出「直接恢复」**：点「关闭」，微信的登录配置和数据库继续保存在沙箱里。声屿会在 ShengyuWeChat 单独关闭即时恢复（AutoRecover=n）。已有弹窗可以直接关闭。参见 [Sandboxie 的即时恢复说明](https://sandboxie-plus.com/sandboxie/immediaterecovery/)。
- **新增窗口适配**：原生窗口放进独立、无父窗口和所有者的原生工作区，由自己的线程处理窗口消息。声屿主窗口与外部应用各有输入队列。完成适配后，在有普通子窗口和模态弹窗两种情况下重复点击小号窗口、声屿标签栏和「关闭应用」，并验证切换到其他程序后工作区会收起。参见 [Microsoft 的窗口输入队列说明](https://devblogs.microsoft.com/oldnewthing/20130607-00/?p=4143/)。

## 测试与更新

在项目目录运行 `.\.venv\Scripts\python.exe -m unittest -q`。离线测试覆盖路由、窗口恢复、外呼保护和更新检查。实际通话和驱动需要在 Windows 上另外验收。

Windows 便携版会在启动时检查更新，也可在「使用指南」手动检查。发现新版后，结束通话并离开房间，再点「下载并更新」。下载时显示已下载大小、总大小和进度条。更新成功后会自动重启，桌面快捷方式仍指向原路径，设置保留在 %LOCALAPPDATA%\Shengyu。

私有仓库需要先安装 [GitHub CLI](https://cli.github.com/) 并运行 gh auth login，用有仓库权限的账号授权。v0.1.0 用户需要先手动下载并解压 v0.1.1。若便携包文件夹放了其他文件，请将官方 ZIP 单独解压到新文件夹。更新会在安装目录旁保留上一版以供恢复。

维护者可用 `python -m pip install -r requirements-build.txt` 和 `./build_windows.ps1` 重建便携版。GitHub 的 Windows 检查也会构建并上传测试包。

项目原创代码按 [MIT](LICENSE) 许可发布。第三方应用、模型和驱动适用各自许可。
