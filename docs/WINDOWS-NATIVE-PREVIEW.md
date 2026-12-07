# ChatGPT Remote 原生 Windows 试用版

适用于 Windows x64、PowerShell 7 和已安装的官方 ChatGPT 桌面应用。试用版使用专用桌面配置。官方桌面及浏览器通过同一个 Codex app-server 处理 Work 与 Codex 会话。

## 安装和启动

将 ZIP 解压到专用程序目录。把下列运行配置放在程序目录之外，以便不同版本沿用同一试用配置。首次打开桌面窗口时，在窗口内正常登录。

~~~powershell
$profile = 'D:\ChatGPTRemote-Preview-Profile'
.\Start-NativeRemote.ps1 -ProfilePath $profile
~~~

原生桥在前台运行，浏览器入口默认为 `http://127.0.0.1:8766/`。另开一个 PowerShell 窗口，在解压目录执行以下命令。

~~~powershell
.\Start-NativeRemote.ps1 -ProfilePath $profile -Action status
.\Start-NativeRemote.ps1 -ProfilePath $profile -Action pair
~~~

在浏览器打开 `pair` 返回的一次性链接。鸿蒙 USB 调试设备可用 HDC 反向转发 `hdc -t <设备> rport tcp:8766 tcp:8766`。通过网络使用时，由 HTTPS 反向代理转发同源网页及 `/v1`，并在启动时传入代理的公开源地址 `-PublicUrl`。代理需要实时转发 SSE。配对默认绑定当前账号，显式传入 `-FollowAccount` 可允许该设备跟随桌面账号切换。

按 Ctrl+C 结束前台桥。桌面仍打开时，可以执行 `-Action bridge` 重新连接。如果也要结束 app-server，退出本次启动的桌面窗口。

## 更新与回滚

将新包解压到另一个程序目录。退出试用桌面和前台桥后，从新目录使用同一 `-ProfilePath` 启动。核对桌面登录、`status` 和浏览器连接。回滚时按同样步骤从上一版目录启动。保留独立的运行配置目录以复用账号、浏览器配对和聊天历史。

## 构建

在源码目录用已安装 `WindowsAgent/requirements-native.txt` 和 `PyInstaller` 的 Windows x64 Python 执行。

~~~powershell
.\tools\Build-NativeRemote.ps1 -BuildDirectory .\_wip\native-build -OutputDirectory .\_wip\native-release
~~~
