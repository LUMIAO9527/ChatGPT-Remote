# Native bridge API v1

这是本项目自己的客户端协议，不是 OpenAI 承诺长期兼容的 ChatGPT 手机配对 API。它把已有 app-server 的有界能力映射为手机可用的 HTTP + SSE 接口；当前不会创建替代引擎、转发任意 RPC 或自动退回 UIA。

## 运行边界

原生服务默认 `127.0.0.1:8766`，页面、脚本和接口同源。旧 `agent.py` 服务默认 8765，仍使用 `/api/*`，与本文件不同。通过 HTTPS 反向代理使用时设置 `--public-url`；代理要保留流式响应，关闭缓存/缓冲。手机端无需 OpenAI 密钥。

包装后的 NX 原生桥支持 `POST /v1/uploads?hostId=…&accountScope=…&name=…`。上传请求使用设备凭据，文件作为 HTTP 请求体发送。拿到 `attachment.id` 后可把它加入 `turn.start` 或 `turn.steer` 的 `payload.attachmentIds`。图片作为 app-server 的 `localImage` 输入，其他文件以电脑上的附件路径交给当前会话读取。每个文件最大 20 MB，每条消息最多 8 个附件。

`attachmentMode: existing-runtime` 表示桥附加到已有运行时；`sharedDesktopVerified: false` 表示尚未取得实际 Windows GUI 共用实例的证据。这两个字段不能互相替代。

`--proxy-binary` / `--proxy-socket` 只启动官方字节代理来连接已有 socket，不启动另一个 app-server；桥关闭时只回收自己拥有的代理子进程。代理握手、协议读取和合成多客户端测试通过，也不能证明它连接的是当前 Windows ChatGPT 窗口使用的同一实例。当前实现始终返回 `sharedDesktopVerified: false`，没有配置开关可将其改成已验证。实验性的桌面 stdio 代理同样受此证据边界约束。

## 设备与账号作用域

本机管理端持有私有 management-token，向 `POST /v1/pair` 申请短期 ticket。管理请求必须来自 loopback，且带 `X-Management-Token`。

```json
{"action":"ticket","followAccount":true}
```

手机使用一次性 ticket 完成配对：

```http
POST /v1/pair
Content-Type: application/json
```

```json
{"ticket":"电脑签发的短期票据","name":"我的手机"}
```

返回设备 token 与 deviceId。后续每个受保护请求带 `Authorization: Bearer <device-token>`。token 不放 URL，浏览器读到配对票据后清除地址栏 query。配对跟随电脑账号只保留设备信任，不允许跳过最新账号 scope 检查。

`followAccount` 默认为 false，设备绑定签发时的账号；只有显式 true 才允许设备跟随此电脑切换账号。ticket 有效期为 120 秒且只能消费一次。运行时或账号身份尚未就绪时，签发和消费 ticket 都返回 503；离线消费失败不会消耗票据。

`GET /v1/hosts` 返回当前允许访问的主机、accountScope、连接状态与能力。线程、模型、命令查询及 events 接口要求 query 中明确的 `hostId`、`accountScope`。账号变更使旧作用域失效；重新读取 hosts，再按新作用域读取列表，清空旧视图和异步响应。

## 接口表

| 方法与路径 | 用途 |
|---|---|
| `GET /v1/health` | 无凭证的最小服务健康状态，不返回账户或内容 |
| `POST /v1/pair` | 本机签发 ticket / 手机消费 ticket |
| `GET /v1/hosts` | 设备可访问主机与当前作用域 |
| `GET /v1/models` | 当前原生 runtime 的 model/list，带真实分页 |
| `GET /v1/threads` | 当前账号会话目录，支持 limit/cursor |
| `GET /v1/threads/{threadId}` | metadata、有效审批快照、firstTurnPending 提示；不是完整历史 |
| `GET /v1/threads/{threadId}/turns` | 原生 turns 分页 |
| `GET /v1/threads/{threadId}/items` | 原生 items 分页；可选 turnId、sortDirection |
| `POST /v1/commands` | 严格限定的变更操作 |
| `GET /v1/commands/{commandId}` | 查询/核对提交结果，不重新执行 |
| `GET /v1/events` | 已认证 fetch/SSE，支持 Last-Event-ID |

`models`、`turns`、`items` 的分页 cursor 由桥签名并绑定上下文，不能直接替换为原生 cursor；`threads` 目录的 cursor 目前原样传递上游不透明值，查询仍强制 `currentAccountOnly: true`。客户端应只把对应接口返回的 cursor 传回同一查询，不解析或跨账号、主机、会话混用。

### 会话 metadata 与首次发送

metadata 读取使用原生 `thread/read` 的 `includeTurns: false`，并返回 `historyPaged: true`。完整消息通过 `/items` 分页读取；`/turns` 返回 turn 摘要，可用于检查活动任务，不应把其中的摘要 items 当成完整正文。

顶层 `firstTurnPending` 只在以下条件同时满足时为 true：当前桥成功创建了该线程；账号 scope、运行时代际和账号 revision 仍与创建时一致；桥尚未开始派发该线程的 `turn.start` / `turn.steer`，也未观察到该线程的 turn/item 事件。发送尝试、外部原生 turn/item 事件、线程关闭或账号/运行时冻结都会清除此提示。`false` 不表示历史一定非空，`true` 也不是上游提供的通用“未物化”字段。

本机 0.174.0-alpha.17 实测：新建线程在首条用户消息前可以读取 metadata，但 items/turns 历史接口会因尚未物化而失败；已持久化线程可以正常分页。客户端在本次 create 成功后，或读取到上述有效提示时，可先等待 SSE `ready` 再发送首条消息，跳过此时尚不可用的历史读取。普通线程应正常读取历史并处理错误，不能把任意 502 或 `readState: null` 当成空历史。`readState` 是已读位置状态，与物化判断无关。

顶层 `pendingApprovals` 是当前线程、scope、运行时代际和 revision 下仍有效的审批快照：

```json
{
  "requestId":"桥签发的审批标识",
  "method":"item/commandExecution/requestApproval",
  "request":{"threadId":"目标线程","turnId":"目标任务","command":"原生请求内容"},
  "decisions":["accept","decline"],
  "state":"waiting"
}
```

`state` 可能为 `waiting`、`dispatching`、`response_written`、`unknown` 或 `rejected`；已 resolved 的请求从快照移除。只有 waiting 状态允许提交，`dispatching` 及之后的状态不能再次提交。快照之后重放旧 `approval_requested` 时，也不能把更晚的审批状态降级成 waiting。

## 命令

```json
{
  "commandId":"客户端生成并持久化的唯一 id",
  "hostId":"local",
  "accountScope":"来自 hosts 的当前 scope",
  "threadId":"明确目标 thread，创建时省略",
  "operation":"turn.start",
  "payload":{"input":[{"type":"text","text":"你好"}]}
}
```

支持：`thread.create`、`turn.start`、`turn.steer`、`turn.interrupt`、`approval.respond`。payload 由 `native_bridge/core.py` 的 allowlist 严格验证。`thread.create` 可用 `textOnly: true` 明确请求无本地工作环境；普通项目任务应保留实际环境，不因服务器测试环境限制而默默改成无工具聊天。`turn.steer` 需要准确的 `expectedTurnId`，中断也必须指向当前指定 turn。

| operation | 当前允许的 payload 字段 |
|---|---|
| `thread.create` | 可选 `cwd`、`model`、严格布尔值 `textOnly`；不带 threadId |
| `turn.start` | 必填文本数组 `input`，可选 `model`、`effort` |
| `turn.steer` | 必填文本数组 `input`、`expectedTurnId`；不接受 model 或 effort |
| `turn.interrupt` | 必填 `turnId` |
| `approval.respond` | 必填桥签发的 `requestId`、原生提供的 `decision` |

模型目录原样保留 `supportedReasoningEfforts: [{reasoningEffort, description}]` 和 `defaultReasoningEffort`。客户端只应提供所选模型实际公布的 effort 值；它是非空字符串，不应写死为固定枚举。更换模型时应重新核对或清除旧选择。目录未提供选项时保留原生默认，不虚构强度或速度选项。effort 只用于 `turn.start`，不能在正在执行的任务上通过 steer 更改。当前桥也不接受 serviceTier、任意配置或环境参数。

审批只处理已适配的 commandExecution/fileChange 请求，decision 限原生提供的 `accept`、`decline`、`cancel`；不会自动 approve。不认识的原生请求产生 `native_request_required`，需要在电脑上继续。

命令回执的关键状态：

- `dispatching`：尚在处理；查询原 commandId。
- `acknowledged`：上游已确认收到操作，不等于模型整轮成功。
- `unknown`：操作可能已经写入；保留原 id 和草稿，核对历史/事件，不能自动重新发送。
- `rejected`：明确未被接受；展示可理解的原因。
- `response_written`：审批响应已写到上游，仍需等待原生 resolved 事件；不能提前宣称操作完成。

桥给开始/追加消息分配确定性的 `clientUserMessageId`，以原生 userMessage.clientId 匹配事件或分页历史。这是**发送证据关联**，不是对 OpenAI 服务端去重行为的承诺。不能仅凭相同文字、同一 turn 或另一个 userMessage 就删除当前 pending。

正常 `turn.start` 回执中的任务标识在 `result.turn.id`；正常 `turn.steer` 回执在 `result.turnId`，两者都会附带 `result.clientUserMessageId`。由历史或事件证据恢复的回执使用 `result.turn.id` 并附带 `result.evidence`，其含义是观察到对应用户消息，仍不等于任务完成。

`GET /v1/commands/{commandId}` 对所有命令都可查持久化记录；仅 unknown 的 start/steer 会额外进行有界只读历史核对（最多 3 页、每页 100 项、6 秒总时限）。没有精确证据就保持 unknown，不会再次派发。前端不应因 create 或 steer 不是 start 就跳过命令记录查询。

## 流式恢复

使用 `fetch` 读取 SSE，才能带 Authorization；不要把设备 token 放在 EventSource URL 中。`threadIds` 明确订阅目标，会话操作不切桌面焦点。SSE 的 `id`/cursor 持久化为已处理位置，短断线带 `Last-Event-ID` 重连；缓存过期、scope/runtime 变化或队列过载时服务明确发送重同步信号。

历史快照和流式事件可能交错。客户端必须按 itemId 合并，完整 snapshot/完成事件不能被早到或晚到的 item/started 空正文覆盖；已包含在快照中的 delta 不能再加一遍。首次打开/重开应恢复仍有效的审批；已经写入或已解析的审批不能重复响应。

后台/前台、离线、账号变更、请求超时都是常规状态。旧 context 的异步结果必须丢弃；只恢复读取，不自动重放写入。原生历史/事件结构以本机生成的 schema 为准。

## 当前能力边界

网页已接入文本对话与任务/审批展示；原生附件上传、语音、图像生成完整交互和某些动态工具请求仍需明确适配。不支持的能力应解释并引导到电脑，不能显示假成功。后续手机 App 可以复用同一协议，把设备 token 放入系统安全存储，并分别验证前后台网络行为。
