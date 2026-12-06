# 通用 HTTP 聊天 API（不接 QQ）

`QQ_ADAPTER=api` 时，小朵不连接 QQ，而是通过本机 HTTP API 接收群消息、返回回复。引擎、权限、100 条历史、@ 历史判断、话题接话全部复用；**随机冒泡不会启动**。

---

## 启动

`.env`：

```dotenv
QQ_ADAPTER=api
API_HOST=127.0.0.1
API_PORT=8790
# 本机测试可留空；对外提供服务时务必设置
API_TOKEN=change-me
API_REPLY_TIMEOUT_SECONDS=90
RANDOM_ENABLED=false
```

```bash
make run
```

启动后：

- API：`http://127.0.0.1:8790`
- OpenAPI 文档：`http://127.0.0.1:8790/docs`
- 状态页：`http://127.0.0.1:8787/status`（如果 `ENABLE_STATUS_SERVER=true`）

所有 `/api/v1/*` 请求带：

```http
Authorization: Bearer change-me
```

`API_TOKEN` 留空时不校验，默认只绑定 `127.0.0.1`，不要直接暴露公网。

---

## 1. 授权一个群

管理员授权后，才会保存该群最近 100 条消息：

```bash
curl -X POST http://127.0.0.1:8790/api/v1/groups/g1/authorize \
  -H 'Authorization: Bearer change-me' \
  -H 'Content-Type: application/json' \
  -d '{"actor_id":"admin-1","role":"owner","enabled":true}'
```

响应：

```json
{"ok":true,"group_id":"g1","history_enabled":true,"message_count":0}
```

也可以直接发一条管理员消息：

```json
{"group_id":"g1","user_id":"admin-1","nickname":"群主","role":"owner","content":"/serein 授权"}
```

未授权时，只有 `is_at=true` 的消息会得到回复，且不会写库。

---

## 2. 发送一条群消息

```bash
curl -X POST http://127.0.0.1:8790/api/v1/messages \
  -H 'Authorization: Bearer change-me' \
  -H 'Content-Type: application/json' \
  -d '{
    "group_id": "g1",
    "user_id": "u-1001",
    "nickname": "团子",
    "content": "小朵，周末去哪家猫咖比较好呀？",
    "is_at": true
  }'
```

响应：

```json
{
  "ok": true,
  "group_id": "g1",
  "reply": "街角那家吧，猫多、周末人也不算多，下午三点去猫刚睡醒最亲人喵。",
  "trigger": "mention",
  "used_history": false,
  "timed_out": false,
  "message_id": "api-...",
  "session_id": "api:g1:7f3a..."
}
```

字段：

| 字段 | 说明 |
|---|---|
| `reply` | 要发到群里的文本；没有触发回复时为 `null` |
| `trigger` | `mention` / `topic` / `admin` / `none` |
| `used_history` | 是否复用了历史答案；默认直接生成，通常为 false |
| `timed_out` | 等待模型超时（此时 `reply=null`） |

### 话题接话

同一条接口，`is_at=false`：

```json
{"group_id":"g1","user_id":"u-1002","nickname":"阿岚","content":"有人去过那家新开的猫咖吗？","is_at":false}
```

如果命中兴趣词/最近话题、且不在冷却期，会返回 `trigger=topic` 和回复；否则 `reply=null`。

### 管理员命令

和 QQ 群完全一样：

```json
{"group_id":"g1","user_id":"admin-1","nickname":"群主","role":"owner","content":"/serein 状态"}
```

支持：`授权`、`收回`、`清除`、`状态`、`话题开/关`、`闭嘴`、`说话`。
API 模式不支持 `/serein 主动开`（随机冒泡未移植）。

---

## 3. 给“第三方模型提供商”表单使用（OpenAI 兼容）

API 服务同时暴露了两个 OpenAI Chat Completions 兼容端点，方便 DSH、Cherry Studio、Open WebUI、LobeChat 等只支持 OpenAI 协议的工具把本地 Qwen（llama.cpp）当成模型提供商：

| 端点 | 用途 |
|---|---|
| `GET /v1/models` | 模型列表 |
| `POST /v1/chat/completions` | OpenAI Chat Completions |
| `GET /api/v1/models` | 同上，兼容以 `/api/v1/` 为 base 的客户端 |
| `POST /api/v1/chat/completions` | 同上 |

截图里的表单可以这样填：

| 字段 | 值 |
|---|---|
| Provider ID | `serein` |
| 显示名称 | `SEREIN` |
| API 地址 | `http://127.0.0.1:8790/v1` |
| API 协议 | `OpenAI Chat Completions` |
| API 密钥 | `.env` 的 `API_TOKEN`；为空则留空 |
| 模型 ID | `serein-qwen`（或 `qwen`） |

如果表单的 API 地址已经写成：

```text
http://127.0.0.1:8790/api/v1/
```

也可以直接用，程序同时注册了 `/api/v1/chat/completions` 和 `/api/v1/models`。

点击「获取可用模型」后应该能看到：

```text
serein-qwen
qwen
```

如果仍显示“模型目录为空”，直接手动填写 `serein-qwen`（表单也提示“目录外 ID 仍可直接发送”）。

### 流式

`stream=true` 会返回标准 SSE：

```text
data: {"object":"chat.completion.chunk",...}
data: [DONE]
```

当前模型后端是一次性生成完整文本后再按 SSE 分块发送，不是逐 token 流式。

### 注意：这是“模型接口”，不是群聊接口

- 这个表单只把本地模型当成通用 LLM 使用，**不会自动带上猫娘人设、群历史、@ 判断、话题接话**。
- 要使用群聊能力，仍然调用 `POST /api/v1/messages`。
- 如果表单要求非空 API Key，而 `.env` 里 `API_TOKEN` 为空，可以随便填一个占位值，程序不会校验；如果设置了 `API_TOKEN`，必须填同一个值。

### 直接测试

```bash
curl http://127.0.0.1:8790/v1/models

curl -X POST http://127.0.0.1:8790/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model":"serein-qwen",
    "messages":[{"role":"user","content":"你好"}],
    "max_tokens":50
  }'
```

---

## 4. 查询 Session

```bash
# 某群最近 session
curl http://127.0.0.1:8790/api/v1/groups/g1/sessions   -H 'Authorization: Bearer change-me'

# 所有 session
curl http://127.0.0.1:8790/api/v1/sessions   -H 'Authorization: Bearer change-me'

# session 详情 + 消息
curl http://127.0.0.1:8790/api/v1/sessions/api:g1:7f3a...   -H 'Authorization: Bearer change-me'
```

默认 30 分钟无活动自动开启新 session，见 [SESSIONS.md](SESSIONS.md)。

## 5. 查询群状态

```bash
curl http://127.0.0.1:8790/api/v1/groups/g1 \
  -H 'Authorization: Bearer change-me'
```

## 6. 查询最近消息

```bash
curl 'http://127.0.0.1:8790/api/v1/groups/g1/messages?limit=100' \
  -H 'Authorization: Bearer change-me'
```

返回最多 100 条（受 `HISTORY_LIMIT` 限制）。

## 7. 清除记录

```bash
curl -X DELETE 'http://127.0.0.1:8790/api/v1/groups/g1/history?actor_id=admin-1' \
  -H 'Authorization: Bearer change-me'
```

## 8. 直接调用模型（调试 / 自定义接入）

```bash
curl -X POST http://127.0.0.1:8790/api/v1/model/chat \
  -H 'Authorization: Bearer change-me' \
  -H 'Content-Type: application/json' \
  -d '{
    "messages":[{"role":"system","content":"你是猫娘小朵"},{"role":"user","content":"在吗"}],
    "max_tokens":100
  }'
```

这个接口直接走当前配置的模型后端（llama.cpp / OpenAI-compatible / custom），不写群历史。

---

## 健康检查

```bash
curl http://127.0.0.1:8790/healthz
```

```json
{
  "ok": true,
  "mode": "api",
  "adapter": {"adapter":"api","connected":true,"calls":10,"replies":7},
  "backend": "llama.cpp",
  "maintenance": {"active": false}
}
```

---

## 维护窗口

默认 08:55–09:30、14:55–15:30、20:55–21:30 进入维护：托管模式下停止 llama-server、API 返回 503。窗口结束自动恢复。见 [DEPLOY_MAC.md](DEPLOY_MAC.md)。

---

## 最小 Python 客户端

```python
import httpx

client = httpx.Client(
    base_url="http://127.0.0.1:8790",
    headers={"Authorization": "Bearer change-me"},
)
client.post("/api/v1/groups/g1/authorize", json={"actor_id": "admin", "role": "owner"})
r = client.post("/api/v1/messages", json={
    "group_id": "g1",
    "user_id": "u1",
    "nickname": "团子",
    "content": "小朵在吗？",
    "is_at": True,
})
print(r.json()["reply"])
```

---

## 安全注意

- `role` 是客户端上报的；API 模式信任持有 `API_TOKEN` 的调用方。不要把管理端点暴露给不可信客户端。
- 默认只监听 `127.0.0.1`；改 `API_HOST=0.0.0.0` 前先设置强 `API_TOKEN` 和防火墙。
- 群消息仍只保留最近 100 条 / 7 天；未授权群不落盘。
- API 模式不启动随机冒泡，不会主动发消息。
