# Windows 原生连接验收

2026-12-07 在 Windows 11 x64（构建 26200）验收。官方 ChatGPT MSIX 为 `26.1201.5006.0`，桌面应用为 `26.1201.41126`，包内 CLI 为 `0.174.0-alpha.17`。平板为 MatePad Pro（PCE-W30，OpenHarmony `6.1.1.120`），使用 Huawei Browser 经 USB 反向转发连接。

试用启动器让官方桌面的 JSONL 连接和浏览器的 `/v1` HTTP/SSE 接入同一个官方 Codex app-server。启动后的 Work 本地执行器也使用 MSIX 随附的 CLI。试用配置中已验证 MXC 就绪。 [Codex App Server](https://learn.chatgpt.com/docs/app-server)

| 验收项 | 状态 | 证据 |
| --- | --- | --- |
| 开发包与基线 | PASS | 30 个 SHA-256 校验通过。基线 `20464322858c8d96147710c40c14be4941077e2e`，补丁树 `7c32c4a342cb870590646593c421af3e83bfbb55`。 |
| 共享官方运行时 | PASS | 桌面传输收到与 `/v1` 创建结果相同的会话 ID。解压版通过适配器启动 MSIX 内的官方 app-server。 |
| 平板配对、模型和历史 | PASS | 原配对在最终包启动后可用，恢复原测试会话。模型目录返回 8 项，默认 GPT-6.2 Sol、`low`。可读回已保存的中断轮次。 |
| 平板输入和发送 | PASS | 在测试对话中从平板发送短文本。原生消息的正文与输入一致，带有客户端消息 ID，任务完成。 |
| 增量、停止与独立会话 | PASS | 一次长回复的首个增量在 2.43 秒内抵达 `/v1`。平板停止 A，另一个已订阅的原生客户端收到同一轮 `interrupted`。同时运行的 B 正常完成，两条历史分别读回各自输入。 |
| 断线和去重 | PASS | 首增量后断掉 SSE，以 `Last-Event-ID` 重连后收到中断事件。重复提交同一 `commandId`，原生历史只新增一条 `clientId` 匹配的用户消息。 |
| 真实审批恢复 | PASS | 命令审批断线后可从 `pendingApprovals` 读回。选择原生接口实际提供的取消后收到 `serverRequest/resolved`，重复处理被拒绝。 |
| Windows 试用包、升级与回滚 | PASS | 解压运行。用同一试用配置在新旧构建目录间切换并恢复，账号、历史、配对及中断状态继续可读。 |
| 页面布局和长内容 | PASS | 1024 px 与 320 px 视口中代码及审批统一宽度和外观。模型、模型列表、设置共用弹层宽度。Chromium 实测 182 条消息滚动、定位最新、短视口的发送和停止。 |
| 附着日常已启动的 Windows 桌面 | FAIL | 日常窗口使用私有 stdio，当前无可附着的 TCP 监听。旧控制 socket 返回 10061。现有聊天可由桌面自带工具读回。 |
| 官方桌面窗口显示同轮停止 | NOT RUN | 已验证桌面传输的会话通知及原生订阅的停止事件，窗口显示尚未确认。 |
| 真实账号 A→B→A | NOT RUN | 本次验证使用一个登录账号。已有合成 A→B→A 切换和草稿隔离回归。 |
| 平板输入法、触摸动效与真实网络切换完整验收 | NOT RUN | 当前覆盖平板 USB 连通、短文本发送、停止、原会话恢复和模型面板。 |
| 日常插件接管、生产升级及普通云聊天 | NOT RUN | 当前交付为 Work 与 Codex 的独立 Windows 试用版。日常窗口的接入仍依赖启动链路。 |

最后一轮 `Verify.ps1` 中 Python 465 通过、16 跳过、0 失败，JavaScript 263 通过、0 失败。兼容插件在隔离副本中构建后参与现有回归。

## 启动和诊断

使用 [试用版安装和启动](WINDOWS-NATIVE-PREVIEW.md)。本机已配对平板在 USB 转发期间访问 `http://127.0.0.1:8766/`。

最终试用包 `ChatGPTRemote-Native-2.4.2-Windows-x64-Preview.zip` 由提交 `e94b55e` 构建。SHA-256 为 `3C31457E2A344BD4F2699747E16FE7324CC2E32C76373B4FAD0B3B488BA7893C`。

原项目 `_wip/AUTO_20261207NativeDevkit/evidence/` 保留脱敏证据。`native-package-unified.json` 是最终包和复连读回，`signed-native-gate.json`、`signed-native-concurrency.json`、`signed-native-approval.json`、`signed-matepad-send-refined.json` 是真实运行时验证，`native-ui-design-check.json` 是浏览器几何与行为验证。
