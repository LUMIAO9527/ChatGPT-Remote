# 2026-12-07 Windows 原生连接验收

在 Windows 11 专业版 x64，内核构建 26200 上验收。官方 ChatGPT 的 MSIX 版本为 `26.1201.5006.0`，包内应用版本为 `26.1201.41126`，实际桌面子进程使用的 CLI 为 `codex-cli 0.174.0-alpha.17`。

## 通过桌面启动适配器共用运行时

在独立、未登录的 Windows 桌面配置中，官方 MSIX 实测接受进程级 `CODEX_CLI_PATH`。桌面先调用原生 CLI 的启动 OAuth 或策略读取，再启动会话服务。实验适配器将这些启动调用原样交给官方 CLI。会话服务保留桌面传入的 Code Mode 和 analytics 参数，使用一个带令牌的本地回环 WebSocket，桌面的 JSONL 由包内 wrapper 转发。

| 实验项目 | 状态 | 观察 |
| --- | --- | --- |
| 官方桌面连接受控 app-server | PASS | 桌面在 WebSocket 上收到自己的 `initialize` 回执，并继续发出 `account/read`。 |
| 第二个原生客户端操作同一进程 | PASS | 第二连接创建一条临时会话，桌面连接收到 `thread/started`，两个会话 ID 完全匹配。 |
| MXC 沙箱就绪 | PASS | 空配置返回 `notConfigured`。在独立配置中显式启用 `windows.sandbox = "mxc"` 后，共用运行时的 `windowsSandbox/readiness` 返回 `ready`。 |
| 原生网页桥接到该运行时 | PASS | 实际网页 HTTP 200，`/v1/health` 到达上游账号读取阶段并报告 `account_identity_unavailable`。 |
| 登录账号后的手机配对、真实增量和停止 | NOT RUN | 隔离桌面未登录，配对接口返回 503，模型回合为 0。 |
| 实际账号的 Windows 权限、MCP 与审批等价性 | NOT RUN | Override 路径未传入注册核心和沙箱包身份变量。MXC 的就绪状态已测，账号环境和真实工具审批待测。 |

这条路线的实现位置是 Windows 桌面的启动适配器。桌面和浏览器继续使用各自的客户端协议，两个连接把会话与任务操作交给同一个官方 app-server。下一轮从隔离桌面正常登录，先完成真实模型增量、精确停止和双会话验收，达到发布门槛后再接插件生命周期和安装器。

脱敏证据在 `_wip/AUTO_20261207NativeDevkit/evidence/` 下的 `desktop-launch-preflight.json`、`desktop-shared-runtime-confirmation.json`、`desktop-shared-runtime-mxc.json` 和 `desktop-shared-runtime-v1.json`。

## 附着已运行的默认桌面

桌面有一个活动 app-server 子进程，经默认 stdio 接入，无 TCP listener。该 Windows 安装包的桌面宿主代码把本地共享 daemon 分支限定在非 Windows 平台。原来安装的另一套 daemon CLI 为 `0.164.0`。使用官方 CLI 访问其控制 socket 时，`app-server daemon version` 退出码为 1，系统返回 10061。

Windows 原生桥的 `plan` 选择官方字节代理。实际 `start` 后，`127.0.0.1:8766` 返回网页 HTTP 200，`/v1/health` 返回 `connected=false`、`runtime_unavailable` 和 `sharedDesktopVerified=false`。配对命令返回 `account_identity_unavailable`，未签发票据。Ctrl+C 后监听端口和服务状态文件均已清除。

从这台机器的官方 CLI 生成的 schema 包含 `thread/list`、`thread/items/list`、`model/list`、`turn/start`、`turn/steer` 和 `turn/interrupt`。桌面自带的 Codex 工具实际读取了当前聊天的用户消息、助手消息、模型与推理强度。外部桥的账号、模型目录与活动轮次验证需要当前桌面提供可访问的传输入口。普通 ChatGPT 云聊的外部接入范围未确认。 [Codex App Server](https://learn.chatgpt.com/docs/app-server)

开发分支已合入上游 `fa54ede` 的 `/api/v2` 只读会话接口。该接口通过自己的 CLI stdio 进程读取已保存的 Codex 历史。上游记录了先前的成功样本。本轮从当前执行环境启动独立 CLI 时，初始化前进程以退出码 1 结束，Windows 返回 5（Access denied）。本次可用的真实读取证据来自桌面自带的 Codex 工具。 [结构化历史接口](STRUCTURED.md)

本机 CLI 的 `queue` 支持向已有 Codex 会话的队列添加文本，沿用会话模型。其 `--resume` 依赖运行中的 daemon 或指定的 app-server。官方 `remote-control` 管理 CLI daemon，官方 ChatGPT 手机连接由桌面应用配对。当前验收范围是浏览器桥接到正在运行的 Windows 桌面实例。 [CLI 开发命令](https://learn.chatgpt.com/docs/developer-commands) · [官方远程连接](https://learn.chatgpt.com/docs/remote-connections)

## 验收结果

| 项目 | 状态 | 证据 |
| --- | --- | --- |
| 开发包及补丁 | PASS | 30 个 SHA-256 校验值通过。基线 `20464322858c8d96147710c40c14be4941077e2e`，补丁树 `7c32c4a342cb870590646593c421af3e83bfbb55`。 |
| Windows 回归 | PASS | 合入上游后 Python 460 通过、16 跳过、0 失败。原生子集 103 通过、3 跳过。网页 262 通过、0 失败。现有兼容插件测试所需的构建在隔离测试副本中完成。 |
| 原生服务启动和退出 | PASS | 已实测原生命令的 `plan`、`start`、`status` 和 Ctrl+C。 |
| 附着当前官方 Windows 桌面 | FAIL | 桌面使用 stdio。现有控制 socket 返回 10061。 |
| 手机配对到真实桌面 | FAIL | `account_identity_unavailable`，未签发票据。 |
| 当前聊天原生读回 | PASS | 桌面自带的 Codex 工具读回本聊天的消息和已选模型。 |
| `/api/v2` 的独立历史进程 | FAIL | 当前执行环境中 `0.164.0` 的 stdio 子进程在初始化前退出，Windows 错误 5。 |
| 外部桥读取真实会话、消息、可用模型 | NOT RUN | 主机身份和当前账号未进入连接态。 |
| 桌面增量、手机停止、桌面同步、两端独立会话 | NOT RUN | 需要同一活动 Windows 运行时及真实手机配对。 |
| 真实账号切换、真实审批、断线恢复与模型首字 | NOT RUN | 涉及真实运行时的验收待接入。 |
| 真实网页与合成上游 | PASS | 鸿蒙手机通过 USB 回环完成配对、中文候选确认、增量、一次发送、一次中断、审批刷新和 SSE 恢复。增量在发送后的首次界面采样约 1.49 秒内可见，采样包含设备工具耗时。 |
| 丢失回执和会话隔离 | PASS | Chromium 双页面与合成上游。丢弃一次真实 HTTP 回执后，刷新恢复，只有一次上游发送，另一个会话保持原内容。 |
| 合成账号 A→B→A | PASS | Chromium 中配对保持，旧账号草稿与当前账号隔离。 |
| 长对话与审批可见性 | PASS | Chromium 加载 180 条合成历史，分页锚定偏移 0 px。流式更新引发的旧节点反复移除从 840 次降到 0，文字选择保留。新审批在真机对话底部完全可见，刷新后可处理，每项审批只收到一次响应。 |
| 平板交互和真实网络切换 | NOT RUN | 已在 MatePad Pro 的浏览器打开合成入口，交互验收按用户要求暂缓。 |
| 原生插件生命周期、依赖打包、试用安装、升级及回滚 | NOT RUN | 共享 Windows 运行时门槛未通过。 |

## 启动入口

在 worktree 根目录使用具备 `WindowsAgent/requirements-native.txt` 依赖的 Python。配置格式和字段见 [Windows 诊断与原生启动](WINDOWS-NATIVE-DIAGNOSTICS.md)。

```powershell
$configPath = Join-Path $env:LOCALAPPDATA 'ChatGPT-Remote\native\native-bridge.json'
python -B .\WindowsAgent\native_launcher.py plan --config $configPath
python -B .\WindowsAgent\native_launcher.py start --config $configPath
```

另开终端可用同一配置运行 `status`。运行时连接且账号身份就绪后，`pair --follow-account --config $configPath` 签发一次性手机入口。使用 Ctrl+C 停止前台服务。本机实测没有可用的真实手机配对入口。

合成验收入口由 `python -B .\tools\serve_native_fixture.py` 启动。浏览器地址为 `http://127.0.0.1:4174/__fixture`。在鸿蒙测试设备建立同端口 HDC 反向转发后，可从该设备的浏览器访问。测试服务已结束。

脱敏机器记录位于原项目的 `_wip/AUTO_20261207NativeDevkit/evidence/windows-native-connection.json`。
