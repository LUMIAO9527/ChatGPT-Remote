# Windows 原生连接：诊断、启动与桌面验证

本分支已增加一条真正的协议连接路径：手机 HTTP/SSE → 本项目 native bridge → **已有 app-server**。Windows 可以通过官方 `codex app-server proxy --sock` 转接已有 AF_UNIX socket；桥内完成 HTTP Upgrade、WebSocket 帧处理与 JSON-RPC 通信。它不启动新模型引擎，不会把独立 CLI 会话标记成已接管 ChatGPT 桌面。

**当前需要在目标 Windows 机器完成的关键验证，是最新 ChatGPT 桌面是否与该 endpoint 使用同一运行时。** Linux 上的真实管道/本机网络测试已经通过；Windows GUI、MSIX 生命周期、真实桌面账户切换与模型首字时间尚未在本环境验证。界面中的 `existing-runtime` 仅描述连接已有服务，`sharedDesktopVerified` 仍为 false。

## 1. 已确认的协议事实与边界

以官方 `openai/codex` 源码提交 `cf8dc497b7ccf4fa6c78287ec471bebd935e51e6` 为依据：

| 项目 | 能确认的事实 | 不能据此推出的结论 |
|---|---|---|
| Windows daemon | 官方 CLI daemon 支持 Windows，要求非提权进程及可创建 detached child 的宿主 | Windows ChatGPT 桌面一定启用了共享 daemon |
| 标准 socket | `<CODEX_HOME>/app-server-control/app-server-control.sock`；Windows 使用 AF_UNIX | 文件存在代表 endpoint 存活或来自桌面 |
| socket 协议 | WebSocket 上承载 JSON-RPC | 可以直接把 JSONL 写进 socket |
| 官方 proxy | `app-server proxy --sock PATH` 在 stdio 与 socket 之间转发原始字节；不 bootstrap daemon | proxy 已把 WebSocket 转为 JSONL |
| 本分支 adapter | `proxy_transport.py` 用 `websockets` Sans-I/O 处理 Upgrade、掩码、分帧、Ping/Pong、关闭；不另开中转 TCP 口 | 已经在用户 Windows 版本实测 |
| 生命周期 | bridge 只回收自身的 proxy 子进程；不发 daemon stop/shutdown RPC | 关闭桥会关闭 ChatGPT 桌面 |
| 权限证据 | 官方自动发现还检查 socket 目录、当前用户、非提权 peer 与内核 peer PID | 本脚本的文件存在/部分 ACL 元数据等价于全部验证 |

官方参考：

- [daemon 平台与生命周期说明](https://github.com/openai/codex/blob/cf8dc497b7ccf4fa6c78287ec471bebd935e51e6/codex-rs/app-server-daemon/README.md)
- [CLI 的 proxy 子命令与参数](https://github.com/openai/codex/blob/cf8dc497b7ccf4fa6c78287ec471bebd935e51e6/codex-rs/cli/src/main.rs)
- [proxy 原始字节转发实现](https://github.com/openai/codex/blob/cf8dc497b7ccf4fa6c78287ec471bebd935e51e6/codex-rs/cli/src/app_server_proxy.rs)
- [标准 socket 路径](https://github.com/openai/codex/blob/cf8dc497b7ccf4fa6c78287ec471bebd935e51e6/codex-rs/app-server-transport/src/transport/mod.rs)
- [官方控制客户端的 WebSocket 握手](https://github.com/openai/codex/blob/cf8dc497b7ccf4fa6c78287ec471bebd935e51e6/codex-rs/app-server-daemon/src/client.rs)
- [Windows AF_UNIX 实现](https://github.com/openai/codex/blob/cf8dc497b7ccf4fa6c78287ec471bebd935e51e6/codex-rs/uds/src/lib.rs)、[目录验证](https://github.com/openai/codex/blob/cf8dc497b7ccf4fa6c78287ec471bebd935e51e6/codex-rs/uds/src/windows_socket_validation.rs)、[peer 验证](https://github.com/openai/codex/blob/cf8dc497b7ccf4fa6c78287ec471bebd935e51e6/codex-rs/uds/src/windows_peer.rs)
- [websockets 16 Sans-I/O 集成说明](https://websockets.readthedocs.io/en/16.0/howto/sansio.html)

Windows 地址长度限制针对**解析 junction 后的规范地址**，包括终止符最多 108 字节。诊断中的输入路径长度只是线索；脚本没有完成内核级规范路径与 peer 校验，也不会改 ACL、创建 junction 或移动用户的 CODEX_HOME。

proxy adapter 的握手 URL 是 `ws://localhost/`。这与官方 daemon 客户端使用的根路径一致。官方 [Unix socket acceptor](https://github.com/openai/codex/blob/cf8dc497b7ccf4fa6c78287ec471bebd935e51e6/codex-rs/app-server-transport/src/transport/unix_socket.rs) 只把 `/daemon/shutdown` 作为特殊关闭路径，其他路径正常升级，因此桌面包出现的 `/rpc` 与本 adapter 的 `/` 在该实现中都进入普通连接。adapter 不请求关闭路径，也不发送自定义压缩协商头。

## 2. 在目标电脑取得实际版本与候选端点

在普通、非管理员 PowerShell 中，先切换到此项目根目录。保留正常运行的 ChatGPT 桌面。

```powershell
powershell.exe -NoProfile -File .\WindowsAgent\native_diagnostics.ps1 -Output "$env:TEMP\chatgpt-native-diagnostics.json"
```

脚本读取当前用户 MSIX 版本、ChatGPT/Codex 进程的 PID/父 PID/文件版本/签名状态、这些进程已有的 TCP listener、受限范围内的 `codex.exe` 候选和标准 socket 元数据。它不连接任何端点，不执行 daemon 生命周期操作，不读取账户文件、聊天数据库、进程命令行或内存。默认把用户目录替换成 `%USERPROFILE%`。

需要在本机填写配置时，可显式保留完整路径：

```powershell
powershell.exe -NoProfile -File .\WindowsAgent\native_diagnostics.ps1 -IncludePaths
```

如果已有明确的自定义 CODEX_HOME：

```powershell
powershell.exe -NoProfile -File .\WindowsAgent\native_diagnostics.ps1 -CodexHome 'C:\实际的运行时目录' -IncludePaths
```

脚本运行受 PowerShell 策略限制时记录错误，遵从本机组织策略；不要自动改全局执行策略。查不到默认路径不是“该桌面绝对没有接口”的证据。TCP listener 的协议默认记为未知，不能把某个监听端口直接当成 app-server。

从报告中选择**实际的官方原生 exe**，核对版本与子命令；不要选择 npm 的 `.cmd` shim 或未知包装器：

```powershell
$runtimeBinary = 'C:\报告中的真实路径\codex.exe'
& $runtimeBinary --version
& $runtimeBinary app-server proxy --help
```

这两条命令只查询版本和帮助。记录原始版本号，不使用“最新版”代替可复现的版本号。如果当前二进制没有 `proxy --sock`，停止这条连接方式并记录不兼容；launcher 不会改成 `app-server` 新建引擎。

## 3. 安装依赖并运行本机测试

源码入口要求 Python 3.11 或更新版本；现有打包 exe 尚未把此入口注册为新的 executable role。

```powershell
py -3 -c "import sys; print(sys.version); assert sys.version_info >= (3, 11)"
py -3 -m pip install -r .\WindowsAgent\requirements-native.txt
py -3 -W error -m unittest discover -s .\WindowsAgent\tests -p 'test_native_proxy.py' -v
py -3 -W error -m unittest discover -s .\WindowsAgent\tests -p 'test_native_launcher.py' -v
py -3 -W error -m unittest discover -s .\WindowsAgent\tests -p 'test_native_bridge_runtime.py' -v
py -3 -W error -m unittest discover -s .\WindowsAgent\tests -p 'test_native_desktop_proxy.py' -v
```

proxy 测试启动本机合成 WebSocket 服务与真实字节转发子进程，覆盖认证头、中文 UTF-8 跨帧、Ping/Pong、ACK 超时不重发、锁竞争下账户 guard、关闭代理后上游继续存活以及握手失败信息脱敏。它不调用真实模型。其成功不能证明桌面已共享此运行时。

## 4. 建立显式配置

### A. 发现了已有 Windows AF_UNIX socket

把以下两处路径替换为诊断与本机检查得到的实际路径。此步骤不调用 `daemon start` 或 `bootstrap`。

```powershell
$runtimeBinary = 'C:\报告中的真实路径\codex.exe'
$socketPath = 'C:\真实运行时目录\app-server-control\app-server-control.sock'
Get-Item -LiteralPath $runtimeBinary, $socketPath

$nativeFolder = Join-Path $env:LOCALAPPDATA 'ChatGPT-Remote\native'
New-Item -ItemType Directory -Path $nativeFolder -Force | Out-Null
$configPath = Join-Path $nativeFolder 'native-bridge.json'
@{
    schemaVersion = 1
    mode = 'existing-runtime'
    proxyBinary = $runtimeBinary
    proxySocket = $socketPath
    dataDir = (Join-Path $nativeFolder 'state')
    bind = '127.0.0.1'
    port = 8766
} | ConvertTo-Json | Set-Content -LiteralPath $configPath -Encoding UTF8

py -3 .\WindowsAgent\native_launcher.py plan --config $configPath
```

launcher 固定传递 `--proxy-binary` / `--proxy-socket` 给 native_server，后者构造精确 argv：`[exe, app-server, proxy, --sock, path]`。没有 shell 字符串拼接，也没有任意 `command` 配置。桥启动一个转发子进程，**不会创建 app-server daemon**。这一模式不使用 `nativeTokenFile`。

### B. 已确认的 WebSocket endpoint

若有明确的 WS/WSS 接口，把 `proxyBinary` / `proxySocket` 两个字段替换为一个 `endpoint`。明文 WS 仅接受 `127.0.0.1`、`localhost`、`::1`；远端使用 WSS。不要把令牌写进 URL。

```json
{
  "schemaVersion": 1,
  "mode": "existing-runtime",
  "endpoint": "wss://实际已确认的主机/实际路径",
  "dataDir": "C:\\用户自己的目录\\ChatGPT-Remote\\native\\state",
  "bind": "127.0.0.1",
  "port": 8766
}
```

只有上游确实要求显式本机 bearer 文件时才配置 `nativeTokenFile`。它是文件路径，不是令牌内容；该文件仅由桌面桥读取，不发给手机。`plan` 不读这些文件、不建立连接、不创建 state 目录或进程；它只验证字段与生成 argv。不要凭空填写示例中的域名或端口。

## 5. 启动、状态和本机管理员配对

```powershell
py -3 .\WindowsAgent\native_launcher.py start --config "$env:LOCALAPPDATA\ChatGPT-Remote\native\native-bridge.json"
```

这是前台运行的 bridge。它与既有 UIA 服务的 8765 端口并存，原生入口默认 8766。上游离线时状态保持 unavailable/reconnecting，不启动替代引擎，也不自动转入 UIA。退出该 launcher 只终止自己启动的 bridge；bridge 关闭自己拥有的 proxy，不关闭桌面应用或外部 daemon。

另一个 PowerShell 窗口：

```powershell
py -3 .\WindowsAgent\native_launcher.py status --config "$env:LOCALAPPDATA\ChatGPT-Remote\native\native-bridge.json"
py -3 .\WindowsAgent\native_launcher.py pair --config "$env:LOCALAPPDATA\ChatGPT-Remote\native\native-bridge.json"
```

`pair` 委托 native_server 从本机私有 state 目录取得 management-token 与服务元数据，再通过本机管理接口申请短期配对票据。它不会把上游账户 token 用作手机 token，也不会打印 management-token 文件内容。上游离线时不签发配对票据。输出 URL 是供手机完成配对的临时入口，应只交给需要配对的设备。

仅监听 `127.0.0.1` 时，手机无法直接访问电脑的 loopback。配置已有的 HTTPS 中继/Tailscale Serve/反向代理，把该入口转发到本机 8766，并把真实可达 HTTPS 入口填入配置 `publicUrl`。本文件不假定某种中继已经部署。需要直接私有隧道 HTTP 绑定时必须显式填写 `allowPrivateHttp: true`；默认不会开放所有网卡。

默认手机权限绑定当前账户。明确希望手机随此桌面切换账户时，可在新建配对票据时使用：

```powershell
py -3 .\WindowsAgent\native_launcher.py pair --follow-account --config "$env:LOCALAPPDATA\ChatGPT-Remote\native\native-bridge.json"
```

这不改变上游账户，不读取其他账户凭据。已经观察到的账户变化会使旧请求失效；尚未被桥观察到的远端切换仍须靠目标机器端到端验证。

## 6. 怎样证明连接的是桌面当前运行时

单看 `initialize`、`account/read` 或历史列表成功不够：另一引擎也可能读到相同的历史文件。用无敏感内容的临时会话完成以下验收，记录实际 app 版本、runtime 版本和结果：

1. 在桌面创建临时会话并开始一轮正常回复。桥订阅同一 thread，检查**正在生成的** turn/item 与增量事件，而非轮询历史文件。
2. 从手机向该 thread 发送测试文本，确认桌面同一会话立即出现该轮输入与流式回复。
3. 从手机停止这轮请求，确认桌面同一活动 turn 停止；不要仅因桥返回 ACK 就算成功。
4. 同时打开两个 thread，验证各自增量、审批与停止动作没有串流。断开手机重连，确认已有事件回放而不是再次生成。
5. 在桌面正常切换账户，检查 host/account 状态更新、旧 session/request 失效与手机新权限范围。不要复制或手改 auth 文件模拟桌面切换。
6. 关闭 bridge 后继续使用桌面；随后重新启动 bridge，确认桌面引擎没有被重建。

当前代码不会让用户在配置中勾选 `sharedDesktopVerified` 来跳过这些证据。若只完成独立 daemon 验证，结果必须写成“已有 daemon 原生连接成功，桌面共享待验证”。若普通 ChatGPT 聊天/其他 Work 类型未出现在该 app-server，分别记录缺失范围，不把 Codex 任务访问等同于完整 ChatGPT 产品访问。

## 7. 桌面 JSONL wrapper：已提供转换器，入口仍须在 Windows 验证

本机后续在独立 Windows 配置中实测了 `CODEX_CLI_PATH`、OAuth 启动转发和同一 app-server 的双连接。试验保留原始启动参数，真实账号与生产安装待验。 [Windows 原生连接验收](WINDOWS-VALIDATION-2026-12-07.md#通过桌面启动适配器共用运行时)

公开下载的 Linux 桌面包 `26.1201.41126` / native `0.174.0-alpha.17` 的 `.vite/build/app-server-host.js` 显示：

- 该包的共享 daemon 分支显式排除 `win32`，还要求 local host、没有额外 config overrides、特定启用开关、没有 force-CLI 和 runtime override。
- `CODEX_CLI_PATH` 或 `hostConfig.codex_cli_command` 可以选择 override，并走 JSONL stdio 分支。默认 argv 是 `-c features.code_mode_host=true app-server --analytics-default-enabled`，还可能附加其他配置覆盖。显式 `codex_cli_command` 使用其自带的参数数组。
- override 路径会改变部分 Windows registered-core/沙箱包身份相关环境的处理；不能假设工具、MCP 与 Windows 沙箱照常可用。

这是**当前下载包的静态观察**，不是 Windows 版本的正式插件契约。不要直接改这些开关后宣称 Windows 已接入共享 daemon，也不要修改签名安装目录中的 JS。

### 7.1 转换器的实际能力

本分支新增 `WindowsAgent/native_desktop_proxy.py`，可作为源码入口，也可在 Windows 打包成用户开发目录内的 exe。它直接在桌面 JSONL 与已有 WebSocket 间转发，不调用 `NativeClient.connect()`，不会额外创建 initialize。`clientInfo`、数字/字符串 id、双向审批、其他原始字段保持不变；只移除已验证 JSON 中用于排版的实际换行，让上游多行 JSON 成为一条 JSONL。数字的原始文本也不重新序列化。

| 调用 | 当前行为 |
|---|---|
| `app-server` | 连接配置中的已有 endpoint，透明转发 |
| `app-server --listen stdio://` / `--listen=stdio://` | 同上 |
| `--version`、`--help`、`app-server --help` 等有限只读查询 | argv 数组转交明确的真实官方 exe，stdout 原样返回，stderr 内容不外泄 |
| `-c` / `--analytics-default-enabled` / MCP launch-cwd / 其他 app-server flags | 返回明确不兼容错误；不能把这些参数应用到已有 daemon |
| `daemon start`、`bootstrap`、登录、exec、其他非白名单命令 | 拒绝，不创建引擎、不修改账户 |
| 上游断线 | 退出并报告 no-replay，不重连重发旧命令 |

**因此，当前把 `CODEX_CLI_PATH` 直接指向 wrapper 会因标准桌面默认 flags 而失败。** 这是有意保留的配置边界，不是一键 Windows 补丁。当前实验入口是经目标版本证实可配置的显式 `hostConfig.codex_cli_command`，或等价的正常用户配置接口。不得靠删掉 GUI 的运行时配置来宣称兼容。

### 7.2 创建 wrapper 的独立配置并预检

不要与手机 bridge 的 `native-bridge.json` 混用。下面的路径仍须来自本机实际诊断：

```powershell
$wrapperConfig = Join-Path $env:LOCALAPPDATA 'ChatGPT-Remote\native\desktop-proxy.json'
@{
    schemaVersion = 1
    mode = 'existing-runtime'
    realCodexBinary = 'C:\真实官方运行时路径\codex.exe'
    proxySocket = 'C:\真实运行时目录\app-server-control\app-server-control.sock'
} | ConvertTo-Json | Set-Content -LiteralPath $wrapperConfig -Encoding UTF8

py -3 .\WindowsAgent\native_desktop_proxy.py --bridge-config $wrapperConfig --bridge-plan -- app-server
py -3 .\WindowsAgent\native_desktop_proxy.py --bridge-config $wrapperConfig -- --version
```

如果实际已有 WS/WSS endpoint，把 `proxySocket` 换为 `endpoint`；两者互斥。只有 endpoint 模式可选 `nativeTokenFile`。真实 exe 不能指回 wrapper，不能使用 `.cmd`/`.bat`/`.ps1`。配置可通过 `--bridge-config`，或专用环境变量 `CHATGPT_REMOTE_DESKTOP_PROXY_CONFIG` 明确指定；不会从桌面账户目录自动寻找或提取凭据。

### 7.3 在目标 Windows 打包

以下使用本仓库已固定的 PyInstaller 版本。它仅生成用户开发目录中的文件，不写 ChatGPT 安装目录；构建方式参考 [PyInstaller 官方选项](https://pyinstaller.org/en/stable/usage.html)。`--console` 用于保留 stdio，不能改为 `--noconsole`。

```powershell
py -3 -m pip install PyInstaller==6.22.3
$buildFolder = Join-Path $env:LOCALAPPDATA 'ChatGPT-Remote\desktop-proxy-dev'
New-Item -ItemType Directory -Path $buildFolder -Force | Out-Null
py -3 -m PyInstaller --onedir --console --name chatgpt-native-desktop-proxy --collect-all websockets --collect-all aiohttp --specpath $buildFolder --workpath (Join-Path $buildFolder 'work') --distpath (Join-Path $buildFolder 'dist') .\WindowsAgent\native_desktop_proxy.py
$wrapperExe = Join-Path $buildFolder 'dist\chatgpt-native-desktop-proxy\chatgpt-native-desktop-proxy.exe'
& $wrapperExe --bridge-config $wrapperConfig --bridge-plan -- app-server
& $wrapperExe --bridge-config $wrapperConfig -- --version
```

**打包命令尚未在 Windows 执行**；需检查 bundle 的依赖、标准输入输出、外部 exe 的 DLL 搜索行为以及返回码。不能把 Linux 源码测试写成 Windows exe 验收成功。

### 7.4 显式桌面 host 命令的候选形状

下面只是 host 的参数数组形状，**不是一个已证实存在的 Windows 设置文件路径**。桌面 AI 应先在当前 Windows 版本的正常设置/API/只读代码中确定可用入口，保存原设置，再做可回滚的实验：

```json
{
  "codex_cli_command": [
    "C:\\用户开发目录\\chatgpt-native-desktop-proxy.exe",
    "--bridge-config",
    "C:\\用户目录\\desktop-proxy.json",
    "app-server"
  ]
}
```

如果当前版本仍附加 config overrides，wrapper 会拒绝该调用；下一步应验证已有 daemon 的实际配置与这些参数是否等价，之后才能开发明确的参数映射。不能增加“忽略未知 flags”的开关。

仅测试环境继承时，可给**一次子进程启动**设置 wrapper 配置路径，而不改全局环境：

```powershell
$start = New-Object System.Diagnostics.ProcessStartInfo
$start.FileName = 'C:\诊断得到的真实桌面程序.exe'
$start.UseShellExecute = $false
$start.EnvironmentVariables['CHATGPT_REMOTE_DESKTOP_PROXY_CONFIG'] = $wrapperConfig
# 前提：已通过正常 host 配置指定 wrapper，并确认当前 MSIX 激活方式支持该启动。
[System.Diagnostics.Process]::Start($start) | Out-Null
```

这段命令不设置 `CODEX_CLI_PATH`，也不自动实现 host override。单实例已运行、MSIX 激活忽略环境、找不到正常用户配置入口等情况都应记录为未通过；不要注入进程或修改签名应用。恢复原 host 设置并从正常桌面入口启动即可回滚实验。

### 7.5 已测试和仍待测试的边界

Linux 上的 10 个 wrapper 测试使用真实 GUI 管道、真实 wrapper 子进程、独立合成 WebSocket 服务；其中一项还启动真实 raw-proxy 子进程。已覆盖透明 initialize、碰撞的双向 id/审批、中文跨帧、精确数字文本、多行 JSON、GUI stdin 保持打开时上游断线退出、不重发、原生查询环境原样继承、stderr 脱敏以及只回收自己的代理。两项 POSIX 可执行 fixture 测试在 Windows 明确跳过，不冒充原生 Windows exe 结果。

Windows 桌面仍需确认：当前版本的可配置入口、附加参数、账户上下文、普通聊天与 Work/Codex 会话边界、沙箱/MCP/工具路径、MSIX 生命周期、子进程回收以及第 6 节的同一活动 thread 双向验证。wrapper 保留它实际收到的环境，不自行伪造/补回 originator、沙箱包身份或授权数据；若桌面在 override 分支已经移除了某些变量，本代码不能证明功能等价。已有 daemon 继承的是其启动时的环境，后来的 GUI MCP/工具环境不会自动注入。

本分支现在提供了协议转换与可复现测试，可供目标电脑继续集成；**尚未把 Windows ChatGPT 原生 GUI 共享运行时验证为成功，也没有自动设置任何 override 或开机启动项**。

## 8. 与现有插件启动生命周期的衔接

`native_launcher.py start --config <明确配置>` 是可供现有插件调用的入口。只有配置已指向实际端点、并完成目标 Windows 验收后，才应把它接入插件的启动/关闭钩子；钩子只管理自己创建的 bridge 子进程，不能按名称杀掉 codex.exe。当前分支没有暗中注册计划任务、登录启动项或修改已有 8765 生命周期，也不保证桌面切换账户会加载新的插件实例。

交接时提供：脱敏诊断 JSON、精确版本号、选择的 transport、上述测试结果、桌面与手机双向验证结果、未支持的会话/工具类别以及失败的脱敏错误。不要把 state 数据库、management-token、配对票据或账户 JSON 放进交接包。
