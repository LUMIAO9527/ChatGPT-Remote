# 交给 Windows 桌面 AI 的执行提示词

将本文件全文连同资料包交给能访问你 Windows 电脑和仓库的开发 AI。目标是继续实际开发和验证，而不是再产出一份泛泛的方案。

---

你现在接手 **ChatGPT Remote 的 Windows 原生连接与手机网页改造**。请持续执行开发、测试、修复和本机试用，直到得到可运行的结果或确认了具体的产品/平台阻断。遵守你运行环境的实际权限和项目指令；下面的要求不覆盖系统安全策略。

## 用户目标与已确定条件

- 目标机器是 **Windows，用户安装的最新官方 ChatGPT 桌面端**。读取并记录本机实际版本，不能把“最新”当版本号。
- 仓库：<https://github.com/LUMIAO9527/ChatGPT-Remote>。
- 本资料包基于提交 `20464322858c8d96147710c40c14be4941077e2e`，即 2.4.2 的当前源码。开发分支名称是 `codex/windows-mobile-v3`；包内补丁包含本轮具体实现。
- 手机先用浏览器；网页样式和交互参考 ChatGPT 手机端。后续原生 App 复用 `/v1` 协议，当前不重写 iOS/Android 客户端。
- 手机和电脑可以各自选择不同会话；手机发送、追加、停止和审批应精确作用于指定 thread/turn，不依赖抢占桌面焦点。
- 手机配对的是这台电脑。用户明确希望桌面切换账号后仍可连接；实际配对用 `--follow-account`，每次请求仍必须验证最新 accountScope。不能让旧账号消息/草稿/审批进入新账号。
- 稳定连接、流式响应、断线恢复、消息不重发，是优先目标。UI 已做大改，需要在本机复核，不要退回纯截图控制作为“原生连接成功”。

## 先读资料与保护工作现场

1. 先检查本机仓库路径、`git status`、现有分支、工作区改动和适用 `AGENTS.md`，保留用户现有工作。
2. 阅读包内 `README-FIRST.md`、`TEST-REPORT.md`，以及补丁中的 `docs/WINDOWS-NATIVE-DIAGNOSTICS.md`、`docs/MOBILE-V3-DESIGN.md`、`docs/MOBILE-MOTION.md`、`docs/NATIVE-API.md`。
3. 用新的 worktree 应用补丁。包内 `Apply-RemotePatch.ps1` 可以完成基于固定提交的新 worktree；也可使用等价的普通 Git 命令。不要直接 reset/覆盖用户正在使用的主分支。
4. 核对 `BASE_COMMIT.txt` 和 `SHA256SUMS.txt`。如果本机上游已前进，先在固定基线上验证，再把明确的提交合并到新上游并解决冲突，不能用覆盖整个目录掩盖冲突。

## 本轮代码已实现什么

先使用并检查已有实现，不要另起一个只做 mock 的全新项目：

| 文件 | 职责 |
|---|---|
| `WindowsAgent/web/index.html` + `mobile.css` | 现有 8765 兼容网页改版，保留原控制器、草稿、附件等逻辑 |
| `WindowsAgent/web/legacy.html` | 改版前页面，作为回退/比较入口，沿用原认证 |
| `WindowsAgent/web/native.html` + `native.js` | 实际 `/v1` 原生客户端：配对、列表、历史、发送、停止、审批、流式事件、外观和连接状态 |
| `WindowsAgent/native_bridge/` | 账号隔离、命令回执、去重、未知结果核对、SSE 回放、原生传输 |
| `WindowsAgent/native_server.py` | 原生 HTTP 服务，默认 8766；上游离线仍提供页面并重连 |
| `WindowsAgent/native_launcher.py` | 明确配置的 `plan/start/status/pair`，默认不创建新引擎 |
| `WindowsAgent/native_diagnostics.ps1` | 只读采集本机包版本、进程/监听端点、原生 exe 和 socket 候选 |
| `WindowsAgent/native_desktop_proxy.py` | 实验性 GUI JSONL ↔ 已有 WebSocket 转换入口；需阅读它的参数限制和 Windows 待验项 |
| `tools/build_review.py` | 从实际源文件生成可离线打开的网页预览，示例内容明确标注 |

原生模式和旧 UIA 模式是两种明确能力。旧入口默认 8765，新入口默认 8766。本分支没有默认替换已有插件的自启动进程，也没有完成 Windows 安装包发布。

## 第一步：建立本机可复现基线

在独立 worktree 中创建自己的虚拟环境并安装依赖，避免污染用户其他 Python 项目：

```powershell
py -3 -m venv .venv-native
$python = Join-Path $PWD '.venv-native\Scripts\python.exe'
& $python -c "import sys; print(sys.version); assert sys.version_info >= (3, 11)"
& $python -m pip install -r .\WindowsAgent\requirements.txt -r .\WindowsAgent\requirements-native.txt
& $python -m unittest discover -s .\WindowsAgent\tests -p 'test_native*.py' -v
$webTests = @(Get-ChildItem .\WindowsAgent\tests\test_*.mjs | ForEach-Object FullName)
node --test $webTests
```

完整 Windows 回归按仓库 `Verify.ps1` 与依赖要求运行。资料包记录了 Linux 基线的 Windows 专属失败，不能照抄为 Windows 通过；也不要为了绿灯删除用例。为发现的真实缺陷写有行为意义的回归。

先打开 `previews/native-mobile.html` 体验新网页，确认侧边栏、输入框、模型菜单、暗色、审批和离线状态；它使用合成数据，不代表真实桌面已连接。

本轮 UI 已按用户提供的 8 张新版手机截图调整：悬浮圆形菜单、居中两行会话/电脑胶囊、右侧新建/更多胶囊、浅灰画布、灰色工具步骤、底部配置面板。空闲输入框是一行胶囊，聚焦或有文字时展开；模型选择从展开输入框进入。保留这些交互，继续根据真机结果修正键盘、安全区与手势。

动效证据见 `MOBILE-MOTION.md`：已有 OpenAI 官方公开视频支持输入框展开、发送后收起和键盘退出的状态关系；140/260/180ms 是本项目采用的按压/进入/退出值，不是测得的官方参数。流式 delta 直接渲染，不用逐字动画故意拖慢。模型与思考强度必须来自实际 catalog；effort 只在 `turn.start` 发送，不能让不可用按钮假装成功。

## 第二步：找到并验证桌面正在使用的运行实例

运行 `native_diagnostics.ps1`，记录 Windows、ChatGPT 包、原生 runtime 的实际版本。按 `WINDOWS-NATIVE-DIAGNOSTICS.md` 核对官方 exe 的 `--version` 和 `app-server proxy --help`。仅基于观察到的路径/端点创建配置，不猜端口，不扫描其他用户资源。

**关键事实：**标准控制 socket 上运行的是 WebSocket；官方 `app-server proxy --sock` 是原始字节转发，不是 JSONL 转换。本分支 `proxy_transport.py` 已实现相应握手和帧处理。官方 CLI daemon 支持 Windows，不意味着 ChatGPT Windows GUI 已接入同一 daemon。某个 socket 存在、`initialize` 成功或读到相同历史，都不能证明共享桌面。

优先使用已经存在、归属明确的 WS 或官方 proxy/socket。不要为了得到“connected”就暗中创建另一个 CLI 引擎。若桌面仅用私有 stdio：

- 使用本分支实验 wrapper 做独立、可回滚的研究；先核对实际 Windows 包是否支持普通的 runtime override。
- wrapper 透明转发 GUI 自己的 initialize、request id、通知和审批，不能额外占用握手，也不能改成 first-party 客户端身份。
- 当前 wrapper 对会改变运行时行为的未支持参数明确拒绝。尤其 `CODEX_CLI_PATH` 默认调用可能携带 `-c` 和 analytics 参数；先证明已有 daemon 的配置等价，再扩展适配，不能静默丢掉这些参数。
- 不修改签名安装资源，不注入进程，不绕过 Windows 沙箱、DACL、认证或平台限制。若 override 未被当前版本接受，记录确切原因并保留正常桌面启动方式。

`sharedDesktopVerified` 当前故意保持 false。不要增加“用户勾一下就设为 true”的配置来绕过验收。

## 第三步：启动真实链路并配对

根据本机证据建立 `%LOCALAPPDATA%\ChatGPT-Remote\native\native-bridge.json`。`plan` 输出参数验证结果，`start` 启动 bridge，`status` 检查状态。使用现有的 HTTPS/Tailscale/中继入口转发到本机 8766，配置正确的 `publicUrl` 和流式转发；不要启用代理响应缓冲。

```powershell
$configPath = Join-Path $env:LOCALAPPDATA 'ChatGPT-Remote\native\native-bridge.json'
& $python .\WindowsAgent\native_launcher.py plan --config $configPath
& $python .\WindowsAgent\native_launcher.py start --config $configPath
# 在另一窗口中运行：
& $python .\WindowsAgent\native_launcher.py status --config $configPath
& $python .\WindowsAgent\native_launcher.py pair --follow-account --config $configPath
```

手机只收到本 bridge 的设备凭证，不接收 OpenAI 账号 JSON。配对入口、运行数据和凭证不进入 Git、截图或交付日志。不要要求用户在手机上导入账户 token。

## 第四步：逐项验收并修复

把每项记录为 `PASS / FAIL / NOT RUN`，附版本、时间、条件和简短证据。

1. **同一活动运行时**：桌面开始临时会话 A，手机订阅到该活动 turn 的真实增量；手机发送/停止同一个 turn，桌面能立即反映；关闭 bridge 后桌面仍能继续工作。
2. **独立会话**：桌面停留 B，手机选择 A 并发送/审批，电脑焦点与当前页面不被切换。两段对话同时流式输出不能串流。
3. **发送确定性**：连续点击、刷新、HTTP 断开、ACK 丢失，都不产生重复模型调用。`unknown` 必须保留原 commandId 并核对证据，不能自动换 id 重发；追加消息也按 `clientUserMessageId` 精确关联。
4. **恢复与历史**：手机后台/前台、Wi-Fi 切换、临时中继断开、电脑睡眠恢复，能补齐增量；历史分页不覆盖已有流式正文，审批不会因换页丢失；缺失过多事件时重新同步而非假装连续。
5. **账号切换**：实际通过桌面正常界面切换 A→B→A，设备保留配对；旧账号消息、列表、模型、草稿、未决命令与审批不能混入新账号；处理中切换要阻止旧作用域继续写入。
6. **能力覆盖**：分别验证普通聊天、Work/Codex 任务、工具与审批、文件附件等。某类会话不在 app-server 中就明确记录，不能把 Codex 任务成功等同于全部 ChatGPT 功能。原生附件当前没有接通，不要做会吞文件的假按钮。
7. **手机体验**：360/390/430px，浅色/深色，中文输入法候选确认、长消息、长代码、滚动位置保持、键盘弹出、安全区、返回手势和桌面宽屏。测试实际手机浏览器，不把桌面 iframe 当成键盘/手势验收。
8. **性能**：分别测模型首字时间、原生事件到手机可见的转发时间、重连恢复时间；使用同模型/同网络的桌面或官方客户端作参考。合成回环的亚毫秒结果不是手机真实首字时间。

建议产品门槛：一次正常配对后无需频繁重配；两端独立运行稳定；连续使用和反复断线/账号切换无重复提交、跨账号显示或丢审批。具体手机网络条件和统计样本必须写进报告，不凭体感宣布“与官方一样快”。

## 第五步：形成可试用成品

只有在实际共享运行时验证通过后，继续把 native launcher 接入现有插件生命周期：跟随桌面运行、切换账号保持设备配对、桌面退出时正确停止自身 bridge/proxy；不按进程名杀掉用户所有 codex.exe。完成配置迁移、依赖打包、升级/回滚、连接设置与明确错误提示，然后产出 Windows 试用包。

检查 `tools/build_plugin.py`、现有 executable role 与 runtime manifest。当前原生 Python 入口不在旧插件的 import 图中，不能只复制网页就宣称 native 已打包。将实际需要的模块与依赖加入构建，运行干净 Windows 环境验收。先保留 8765 回退路径，待稳定后再决定默认模式，不制造 UIA 自动伪装原生的降级。

不要停在“可以做”或重复方案。在现有授权下主动修复、运行测试、提交清晰的本地 commit，并交付可启动的试用结果。若遇到平台认证、原生接口缺失或权限边界，完成其余可做工作，报告具体阻断；不要通过伪造状态或隐藏错误来满足验收。

## 交付要求

提供：本机实际版本；修改文件和 Git 提交；启动/停止/回滚命令；真实手机入口；已执行验收矩阵；测试摘要；截图；性能测量方法和结果；尚未支持的功能。如果需要继续协作，把**脱敏诊断与差异补丁**交回本对话，保留原 commandId/测试标签等可关联的合成证据，不传账户 JSON、management-token 或聊天数据库。

现在开始检查工作区并执行，不要仅回复计划。
