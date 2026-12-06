# Mac 部署指南（Apple Silicon / llama.cpp + Qwen3-14B）

目标：一台长期开机的 Mac mini / MacBook，QQ 机器人在群里常驻；模型由
llama.cpp 运行，接入层最多给模型 **13GiB** 统一内存预算。

---

## 1. 选型建议

| Mac 内存 | 推荐档位 | 上下文 | 说明 |
|---|---|---|---|
| 16GB | `qwen3-8b-q8`（默认） | 16384 | 约 9.8GiB，速度更快、内存余量更大 |
| 16GB / 追求质量 | `qwen3-14b-q4km` 或 `q5km` | 16384 | 约 10.2–11.6GiB，质量更高、更慢 |
| 24GB+ | `qwen3.8-27b-iq3s` | 16384 | 想上 27B 时可选；3-bit、更慢 |
| 8GB | `qwen3-4b-q4km` | 8192 | 13GiB 预算不现实；把 `MODEL_MEMORY_LIMIT_GB` 降到 5–6 |

默认预算是**绝对值** 13GiB，不再按总内存百分比。8GB 机器请不要硬套 13GiB。

---

## 2. 安装

```bash
brew install llama.cpp
cd /Users/you/serein_ai
bash scripts/install_macos.sh
```

脚本会：

1. 创建 `.venv`；
2. 安装 `.[server]`（不包含推理引擎）；
3. 检查 `llama-server`；
4. 复制 `.env`；
5. 下载 Qwen3-8B Q8_0（约 8.1GiB）；
6. 运行 `doctor`。

如果暂时不下载模型：

```bash
SKIP_MODEL=1 bash scripts/install_macos.sh
make model
```

Python 版本建议 3.12；系统 Python 太新导致依赖没有 wheel 时：

```bash
brew install python@3.12
PYTHON_BIN=/opt/homebrew/bin/python3.12 bash scripts/install_macos.sh
```

---

## 3. 配置

```bash
cp .env.example .env
$EDITOR .env
```

最少填写：

```dotenv
QQ_APP_ID=...
QQ_APP_SECRET=...
QQ_ADAPTER=official
```

确认模型与预算：

```dotenv
MODEL_PRESET=qwen3-8b-q8
MODEL_MEMORY_LIMIT_GB=13
LLM_CONTEXT_TOKENS=16384
LLM_MAX_CONCURRENCY=1
LLAMA_AUTOSTART=true
```

自检：

```bash
make doctor
```

输出示例：

```text
memory_bytes       17179869184 (16.0GiB)
adapter            official
backend            llama
preset             qwen3-8b-q8  (Qwen3-8B Q8_0)
context            16384
memory cap         13.0GiB
预算                model=8.1GiB kv=0.9GiB overhead=768.0MiB total=9.8GiB limit=13.0GiB
headroom            3.2GiB
```

`total ≤ limit` 才会启动；否则按提示降上下文/换档位。

---

## 4. 前台启动

```bash
make run
```

第一次启动会：

1. 检查/下载 GGUF；
2. 预算预检；
3. 启动 llama-server（约 30–90s 加载 10GiB 模型）；
4. 预热（llama.cpp 自己完成）；
5. 连接 QQ WebSocket；
6. 启动 `127.0.0.1:8787` 状态服务。

看到：

```text
llama-server 已就绪 (http://127.0.0.1:8080, pid=...)
QQ 机器人已就绪: 小朵 (xxxx)
启动完成，等待群消息…
```

即可去群里授权。

---

## 5. 后台常驻（launchd）

```bash
bash scripts/install_launchd.sh
```

- plist：`~/Library/LaunchAgents/com.serein.ai.plist`
- `KeepAlive=true`：崩溃自动重启（同时会拉起托管的 llama-server）
- `run_mac.sh` 默认 `caffeinate -dimsu`：防止 Mac mini 睡眠
- 日志：`data/serein.out.log` / `data/serein.err.log`
- 模型日志：`data/llama-server.log`

查看/停止：

```bash
launchctl print gui/$(id -u)/com.serein.ai | head -40
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.serein.ai.plist
```


---

## 5.5 定时关闭（09:00 / 15:00 / 21:00）

> 默认 `LLAMA_AUTOSTART=true` 时，程序会在维护窗口停止托管的 `llama-server`，
> 真正释放约 12GiB；窗口结束再自动拉起。若改成外部模式，模型不会被卸载。

默认：

- 08:55–09:30
- 14:55–15:30
- 20:55–21:30

到点后程序会暂停引擎、断开 QQ、**停止托管的 llama-server**，释放约 12GiB；
窗口结束自动重启并重连。

```dotenv
MAINTENANCE_ENABLED=true
MAINTENANCE_WINDOWS=09:00-09:30,15:00-15:30,21:00-21:30
MAINTENANCE_LEAD_MINUTES=5
MAINTENANCE_POLL_SECONDS=10
MAINTENANCE_UNLOAD_MODEL=true
MAINTENANCE_DISCONNECT_QQ=true
```

外部模式（`LLAMA_AUTOSTART=false`）下不会停止模型进程，只断开 HTTP 客户端；
日志会提示。

查看：

```bash
curl -s http://127.0.0.1:8787/status | jq '{maintenance, server: .llm.server}'
```

测生成速度：

```bash
make speed
curl -s http://127.0.0.1:8787/status | jq '.llm | {last_prompt_tps, last_generation_tps, last_latency_ms}'
```

维护中 `server.running` 应为 `false`；也可以用 `pgrep -fl llama-server` 确认进程已退出。

---

## 6. 监控 13GiB 预算

```bash
curl -s http://127.0.0.1:8787/status | jq '.llm.server'
```

示例：

```json
{
  "managed": true,
  "running": true,
  "pid": 12345,
  "context_tokens": 16384,
  "cache_type_k": "q8_0",
  "cache_type_v": "q4_0",
  "estimate": {
    "model_bytes": 8697308774,
    "kv_bytes": 981467136,
    "overhead_bytes": 805306368,
    "total_bytes": 10484082278,
    "limit_bytes": 13958643712,
    "headroom_bytes": 3474561434
  }
}
```

- `model_bytes`：GGUF 实际大小；
- `kv_bytes`：按 ctx + KV 层数估算；
- `total_bytes`：预算口径；
- `limit_bytes`：`MODEL_MEMORY_LIMIT_GB`；
- `headroom_bytes`：余量。

这是启动前估算，不是实时 GPU 占用。建议第一次运行后用活动监视器看
`llama-server` 的常驻/峰值；若接近 13GiB，降 `LLM_CONTEXT_TOKENS` 或换 Q4。

---

## 7. 性能调优

实测口径：M5 16GB，Qwen3-8B Q8_0，16K ctx，Metal。

| 指标 | 保守值 |
|---|---|
| 加载 | 30–90s |
| 生成 | 约 10–12 tok/s |
| 打招呼/道谢 | 约 1–3s（短 prompt） |
| 普通 @（直接生成） | 约 12–16s |
| 话题一次生成 | 约 12–20s |

| 目标 | 做法 |
|---|---|
| 更快 | `MODEL_PRESET=qwen3-8b-q8` 或 `qwen3-4b-q4km` |
| 更高质量 | 可选 `qwen3.8-27b-iq3s`；14B 内可试 Q6_K |
| 更长上下文 | `qwen3-14b-q4km` + 24K/32K，或降质量换 8B 32K |
| 少接话 | 提高 `TOPIC_MIN_SCORE` / `TOPIC_MIN_GAP_MESSAGES` |
| 少冒泡 | 提高 `RANDOM_MIN_MINUTES`，或 `RANDOM_ENABLED=false` |
| 回复更短 | 降 `LLM_MAX_TOKENS=120`、`REPLY_MAX_CHARS=120` |
| 更快 | 保持 `LLM_MAX_TOKENS=160`；打招呼已走短 prompt |
| 省电 | 只保留 @：`TOPIC_ENABLED=false`、`RANDOM_ENABLED=false` |

---

## 8. 升级 / 回滚

```bash
git pull
make install
make doctor
# 重启 launchd
launchctl kickstart -k gui/$(id -u)/com.serein.ai
```

模型目录独立于代码；回滚代码不会删除 `models/` 和 `data/`。升级前建议备份
`data/serein.db`。

---

## 9. 故障排查

| 问题 | 处理 |
|---|---|
| `找不到 llama-server` | `brew install llama.cpp`，或设置 `LLAMA_SERVER_BIN` |
| `模型预算超过上限` | 降 `LLM_CONTEXT_TOKENS`，或 `MODEL_PRESET=qwen3-8b-q8` |
| 启动超时 | 看 `data/llama-server.log`；首次加载 10GiB 需要时间 |
| `无法连接 llama-server` | 外部模式先 `make llama`；托管模式看日志/端口 |
| `quantized V cache requires flash attention` | 设 `LLAMA_FLASH_ATTN=on` |
| 端口 8080 被占用 | 改 `LLM_BASE_URL` 端口，或停止旧服务 |
| 回复太慢 | 换 8B/4B，降上下文；这是 14B 的正常速度 |
| 状态页端口占用 | 改 `STATUS_PORT` |
| WebSocket 频繁重连 | 检查网络、AppID/Secret、机器人是否被下架 |
| 回复重复/刷屏 | 确认只跑了一个进程；检查 `REPLY_HOURLY_CAP` |

只允许一个进程连接同一个 QQ 机器人。launchd 安装后不要再手动 `make run`。
