# 结构化会话源（Codex app-server）

2026-12-06 起，ChatGPT Remote 在原有「窗口读取 + 本机 SQLite」之外，多了一条**结构化只读通道**：
本机 `codex app-server` 的 thread/turn/item 直接映射成手机已经在用的消息结构。
窗口仍负责“当前是哪段对话”和所有写操作；结构化通道只改善“怎么读”。

## 为什么

参考 `codex-desktop-service` 的做法：它不读屏幕，而是把 Codex 的 JSON-RPC 会话翻译成手机事件。
我们做过实测，确认本机 ChatGPT 桌面自带的 Codex（`0.164.0`）确实暴露了同一套协议：

```powershell
codex app-server generate-json-schema --out <dir>   # 106 个请求方法、85 个通知、10 个服务端请求
codex app-server --listen stdio://                  # initialize → thread/list → thread/read
```

实测返回（`tools/probe_structured.py`）：

```
thread/list → 5 条真实会话（DSH 插件、YouArt、腾讯云、分享方案、华为云盘）
thread/read → 541 条消息，8 轮，activity 与正文分开
```

UI 自动化做不到的事情，这条通道天然具备：工具调用有 `status/durationMs`，无需猜“这一步是不是还在跑”；
正文有 `phase`（`analysis` / `final`），不用从排版推断；轮次有 `completed/failed/interrupted`。

## 结构

```
WindowsAgent/structured.py
├─ AppServerClient      stdio JSON-RPC：initialize / request / notify，按行分帧
├─ StructuredSource     懒启动单例；120 秒空闲回收；可用性探测缓存 60 秒
└─ normalize_thread()   thread → 现有 messages 结构（含 turnId / channel / work）
```

| app-server | 映射后 | 手机看到 |
| --- | --- | --- |
| `userMessage.content[].text` | `messages[] role=user` | 用户气泡 |
| `userMessage.content[].localImage/localFile` | `attachments[]` | 附件胶囊 |
| `agentMessage.phase=analysis` | `channel=reasoning` | 「工作过程」折叠 |
| `agentMessage.phase=final` | 正文 + `blocks` | Markdown 段落/代码 |
| `commandExecution` | `channel=activity`，`work.durationMs` | 「运行命令 · …」 |
| `mcpToolCall` | `channel=activity` | 「使用工具 · server.tool」 |
| `reasoning.summary[]` | `channel=reasoning` | 「思考 · …」 |
| `imageGeneration.savedPath` | `channel=image` + `attachments[{itemId,index}]` | 内嵌图片缩略图（走 `/api/v2/resource`） |
| 未知 item 类型 | 丢弃 | 不新增未验证的 UI |

上限：每页最近 8 轮、正文 40000 字符、附件 20 个。首页响应带 `historyBefore`（本页第一轮的 id）；
把它作为 `before` 再读一次即可向前翻页，直到没有 `historyBefore`。`truncated=true` 表示还有更早内容。
原始命令输出、`aggregatedOutput`、文件路径和工具参数**不会**离开电脑。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v2/capabilities` | `{structured, source}`，不启动子进程 |
| GET | `/api/v2/threads?limit=20` | `id/title/cwd/updatedAt`，最多 50 条 |
| GET | `/api/v2/conversation?threadId=...` | 规范化快照；HTTP 503 表示 codex 不可用 |
| GET | `/api/health` | 新增 `structured` 布尔字段 |

全部沿用设备 Bearer 令牌与外网入口门禁，不新增匿名面。图片接口只接受该 thread 条目里出现的路径，
按后缀白名单、12 MB 上限和存在性校验后返回，不接受客户端传入的文件路径。

## 融合方式（默认安全）

- `/api/conversation` 仍是唯一主路径。设置 `CR_STRUCTURED_MESSAGES=1` 后，如果窗口读到的对话
  能解析出 `threadId`，就用结构化消息替换 `messages`，保留 `key/epoch/composer/queue`；
  失败、超时或形状不符时静默回退到原读取。
- 写操作（发送、停止、模型、附件）仍走窗口：app-server 发消息会写进 Codex 线程，但不会驱动
  用户眼前的 ChatGPT 输入框，二者混用会造成“手机说发了、窗口没变”。
- 关闭开关即回到旧路径，无需回滚代码。

## 验证

- 单元测试 `WindowsAgent/tests/test_structured.py`：4 项通过（映射、上限、未知类型、stdio 请求应答）。
- 协议回归 `tests.test_protocol` 60 项：59 通过，1 项为既有的测试内导入路径问题
  （`from test_conversation import masked`，与本次改动无关）。
- 真机实读：`python -B tools/probe_structured.py` 输出 5 条会话与 541 条消息，证据在
  `_wip/AUTO_20261206HarmonyNative/`。

## 下一步

1. **事件化**：订阅 `item/*/delta`、`turn/started|completed`、`approval.updated`，替代轮询；
   只在手机打开结构化会话时订阅，关闭即退订。
2. **审批对象**：把 7 个服务端审批请求（command/fileChange/permissions/toolInput/mcp）映射成
   带 `actions[]` 的审批卡；这是目前窗口读弹窗最脆的地方。
3. **身份匹配**：用 thread 的标题 + 首条用户消息与窗口可见对话对齐，减少“窗口标题相同但线程不同”。
4. **发送分流**：对已匹配的结构化线程，尝试 `turn/start` 并在窗口回读确认；确认不了就保持只读。
   翻页已完成：`/api/v2/conversation?before=` 与手机端「加载更早的消息」已实测（154 条/页）。
5. ~~把 `/api/v2/*` 接到鸿蒙客户端~~ 已完成：侧栏「Codex」列出会话，打开为只读快照，详见
   `ChatGPTRemote-HM/README.md`；默认仍显示当前窗口。