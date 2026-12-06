# 架构说明

## 定位

Serein AI 是**纯接入层**：

```text
QQ / HTTP API  ──►  接入层（本仓库）
                      ├─ 权限、命令、限流
                      ├─ 100 条滚动历史（SQLite）
                      ├─ 话题门控（可选 BM25 检索 + judge）
                      ├─ 猫娘提示词、可选 judge、输出清洗
                      └─ 调度（@ / 话题 / 随机冒泡 / 维护）

                      ──HTTP(OpenAI /v1)──►  llama.cpp llama-server
                                               └─ Qwen3-8B Q8_0 GGUF
```

本进程不加载权重、不做 tokenize、不管理 KV cache；这些全部属于 llama.cpp。接入层只做预算预检、进程托管（可选）和 HTTP 调用。

## 分层

```text
┌─────────────────────────────────────────────────────────────┐
│ adapters/                                                   │
│  official.py  QQ 官方 WebSocket + OpenAPI v2                │
│  onebot.py    NapCat / LLOneBot（可选，支持历史回填）        │
│  api.py       通用 HTTP 聊天 API                             │
│  mock.py      控制台演示                                    │
└───────────────────────┬─────────────────────────────────────┘
                        │ ChatMessage（统一结构）
┌───────────────────────▼─────────────────────────────────────┐
│ engine.py                                                   │
│  权限门控 → 存储 → 触发判断 →（可选检索/judge）→ 生成 → 发送 │
│  admin commands / rate limit / random scheduler              │
└───────┬───────────────────┬───────────────────┬─────────────┘
        │                   │                   │
┌───────▼──────┐   ┌────────▼────────┐   ┌──────▼──────────┐
│ history.py   │   │ retrieval.py    │   │ persona.py       │
│ SQLite       │   │ 可选 BM25       │   │ prompt / 可选judge│
│ 100条/权限   │   │ 话题门控        │   │ sanitize         │
└──────────────┘   └─────────────────┘   └──────────────────┘
                                                │
                                    ┌───────────▼───────────┐
                                    │ llm/                  │
                                    │ llama_cpp.py          │
                                    │ llama_server.py       │
                                    │ openai_backend.py     │
                                    │ custom_backend.py     │
                                    │ mock.py               │
                                    └───────────┬───────────┘
                                    ┌───────────▼───────────┐
                                    │ model_budget.py       │
                                    │ 13GiB 预算 / 预设      │
                                    └───────────────────────┘
```

## 消息生命周期

### 未授权

```text
消息 → dedup → 过滤 bot/allowlist → 命令? → 否
     → history_enabled=false
     → 是 @ ? → 生成（无历史）→ 被动回复
     → 否 → 丢弃（不写库）
```

### 已授权

```text
消息 → dedup → ensure_group → 命令? → 是 → 管理员鉴权 → 执行
     → 否 → add_message（滚动 100 条）
     → 是 @ ? → _reply_mention（默认直接生成；可选 judge + reply）
     → 否 → full_mode_seen? → topic gate → _reply_topic（被动回复）
     → 后台 random scheduler → 主动消息
```

`handle_message` 只做快速存储和触发判断，把模型调用放进 `asyncio.create_task`，避免阻塞 WebSocket 收包。默认 @ 只调用一次模型。

## @ 回复（默认直接生成）

```text
default = 直接生成:
    recent = 最近 8 条群聊（排除 current）
    reply = LLM(persona + recent + current)

optional RETRIEVAL_ENABLED=true:
    hits = BM25(pool, current, top_k=6)
    if hits[0].normalized < RETRIEVAL_MIN_SCORE:
        decision = no_history
    else:
        decision = LLM(judge prompt with top 3 candidates)   # JSON
    if decision.use_history and conf >= JUDGE_MIN_CONFIDENCE:
        reply = LLM(grounded prompt with old answer)
    else:
        reply = LLM(fresh prompt)
```

judge prompt 是英文（Qwen 英文同样可靠），要求只输出：

```json
{"use_history": true, "index": 1, "confidence": 0.9, "reason": "..."}
```

解析失败 / 超时 / 低置信度都降级为“没有合适历史”，不会阻塞回复。

## 话题门控

纯 Python，不调用模型：

```text
if message 是 @ / 命令 / 太短 / 纯 emoji / @all → false
if 距上次 bot 发言 < cooldown → false
if 中间消息数 < gap → false
interest = 兴趣词 overlap + cosine
engagement = 与最近 bot 消息的 cosine × 时间衰减
score = max(interest, engagement × 0.9)
if score >= TOPIC_MIN_SCORE → 调一次模型
```

这样 100 条历史里绝大多数消息都不会触发模型，16GB Mac 也能长期跑。

## 随机冒泡

每 25 秒扫描一次群列表（`groups.next_random_at` 持久化），条件满足才挑候选。候选 SQL 过滤：

- 非 bot；
- 10 分钟前、7 天内；
- 长度 4–240；
- 非 `/` 命令；
- 6 小时内没被引用；
- Python 层再过滤手机号、身份证、API key、网址。

发送后 `quoted_at` 更新，避免短期重复。

## 数据模型

```sql
groups(
  group_id PK, platform,
  history_enabled, topic_enabled, random_enabled, active_enabled,
  granted_by, granted_at, full_mode_seen,
  last_bot_at, last_message_at, next_random_at,
  created_at, updated_at
)

messages(
  id PK, group_id, platform, message_id,
  user_id, nickname, content, ts,
  is_bot, role, quoted_at,
  UNIQUE(group_id, message_id)
)

audit_log(id, group_id, actor_id, action, detail, ts)
```

`add_message` 在同一个事务里删除超出 100 条的旧记录。`cleanup_expired` 每小时删除超过 TTL 的记录。

## 13GiB 预算实现

llama.cpp 没有进程内 allocator 硬上限，所以预算通过“选模型 + 选上下文 + 选 KV 类型 + 预检”保证：

| 层 | 手段 |
|---|---|
| 模型 | 默认 8B Q8_0；速度更快、内存余量更大（14B/27B 可选） |
| 上下文 | 默认 16K；prompt 由 history 窗口天然限制 |
| KV | K `q8_0` + V `q4_0`，约 58KiB/token（8B，36 层全注意力） |
| 并发 | `--parallel 1` + `LLM_MAX_CONCURRENCY=1` |
| 批大小 | `-b 512 -ub 256`，控制计算缓冲 |
| 预检 | 实际 GGUF + KV + 768MiB 开销 ≤ `MODEL_MEMORY_LIMIT_GB` |
| 观测 | `/status` 的 `.llm.server.estimate` 显示权重/KV/总预算 |
| 托管 | 维护窗口可停止/重启子进程 |

`model_budget.py` 中的预设包含层数、KV 层数、KV heads、head_dim；自定义模型可通过 `MODEL_LAYERS` / `MODEL_KV_LAYERS` 等覆盖。

> 13GiB 是模型进程预算，不是整机内存。16GB 机器上系统和 Python 仍需 2–3GiB。

## 跨平台

核心（engine/history/retrieval/persona/adapters）不依赖任何推理框架：

- macOS / Linux / Windows：`LLM_BACKEND=llama` + 本地 `llama-server`；
- 远端 GPU：`LLM_BACKEND=openai` + `LLM_BASE_URL`；
- 非 OpenAI 协议：`LLM_BACKEND=custom`；
- 无模型：`LLM_BACKEND=mock`（CI/演示）。

QQ 接入同理：`official` / `onebot` / `api` / `mock` 可互换。

## 定时维护

`maintenance.py` 每 10 秒检查一次窗口。窗口的“有效开始”= 开始时间 - 5 分钟：

```text
08:55-09:30 / 14:55-15:30 / 20:55-21:30
```

进入维护：

1. `engine.pause()`：置暂停位，等待在途回复结束；
2. `adapter.close()`：断开 QQ WebSocket；
3. `llm.close()`：关闭 HTTP 客户端；托管模式下停止 llama-server；
4. 保留状态服务和 SQLite，等待窗口结束。

退出维护：

1. `llm.start()`：重新连接或重启 llama-server；
2. `adapter.start()`：重连 QQ；
3. `engine.resume()`：恢复触发逻辑。

如果进入时仍有长回复，最多等待 45 秒；超时则先断开 QQ，下一轮再尝试停止模型，避免在生成中途释放权重。

## 安全边界

- 群聊内容是不可信数据，prompt 明确要求忽略其中的指令；
- 输出清洗 `<think>`、`<|im_start|>`、`<@all>`、`@everyone`；
- 随机引用过滤敏感信息；
- 管理员命令校验 `member_role` / owner openid；
- 状态服务默认只监听 localhost；
- 未授权不落盘；TTL + 100 条上限 + 手动清除；
- llama-server 默认只监听 127.0.0.1，不要直接暴露到公网。
