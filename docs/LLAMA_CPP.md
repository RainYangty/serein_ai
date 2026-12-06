# llama.cpp 接入与 13GiB 预算

Serein AI 默认把推理交给 [llama.cpp](https://github.com/ggml-org/llama.cpp) 的
`llama-server`。本程序只负责：

- 选择模型档位；
- 在启动前估算权重 + KV + 开销是否 ≤ 13GiB；
- 可选地启动/停止 `llama-server`；
- 通过 OpenAI-compatible `/v1/chat/completions` 发请求。

---

## 1. 安装 llama.cpp

macOS 推荐：

```bash
brew install llama.cpp
llama-server --version
```

也可以：

```bash
curl -LsSf https://llama.app/install.sh | sh
```

或者从 [Releases](https://github.com/ggml-org/llama.cpp/releases) 下载 arm64 包，
把 `.env` 的 `LLAMA_SERVER_BIN` 指向 `llama-server` 可执行文件。

Linux：

```bash
# 发行版包 / 预编译包均可；或从源码构建
git clone https://github.com/ggml-org/llama.cpp
cmake -S llama.cpp -B llama.cpp/build -DCMAKE_BUILD_TYPE=Release -DGGML_METAL=OFF
cmake --build llama.cpp/build -j
```

Apple Silicon 构建时打开 Metal：

```bash
cmake -S llama.cpp -B llama.cpp/build -DCMAKE_BUILD_TYPE=Release -DGGML_METAL=ON
```

---

## 2. 模型

默认：

```text
repo: Qwen/Qwen3-14B-GGUF
file: Qwen3-8B-Q8_0.gguf
size: ~8.1GiB
ctx: 16384
```

8B 是 36 层全注意力（8 KV heads × 128 head_dim），16K 上下文 KV 约 0.9GiB。
如果想要 27B，可用 `MODEL_PRESET=qwen3.8-27b-iq3s`：11.2GiB + 16K 仍是
12.4GiB 左右，但 3-bit、更慢。

下载：

```bash
make model
# 或
.venv/bin/python -m serein_ai download-model
# 或指定预设
.venv/bin/python -m serein_ai download-model --preset qwen3-14b-q4km
```

文件默认放在 `models/`，可用 `LLM_MODEL_PATH` 覆盖。程序也接受“目录里只有一个
GGUF”的路径。

> `hf_hub_download` 从 Hugging Face 下载；国内网络可设置 `HF_ENDPOINT`
> 镜像，或手动下载后放到 `models/`。

---

## 3. 启动方式

### 3.1 托管模式（默认）

```dotenv
LLAMA_AUTOSTART=true
LLM_BASE_URL=http://127.0.0.1:8080/v1
```

`make run` 时：

1. 检查 `/health`；已有服务就直接用；
2. 没有就下载缺失的 GGUF（`LLAMA_AUTO_DOWNLOAD=true`）；
3. 计算预算，超限拒绝启动；
4. 启动 `llama-server`；
5. 轮询 `/health`，就绪后连接 QQ/API。

实际命令（可用 `make doctor` 查看同样的参数）：

```bash
llama-server \
  -m models/Qwen3-8B-Q8_0.gguf \
  --host 127.0.0.1 --port 8080 \
  -c 16384 -ngl 999 \
  -b 512 -ub 256 --parallel 1 \
  --cache-type-k q8_0 --cache-type-v q4_0 \
  --jinja
```

### 3.2 外部模式

让 systemd / launchd / 手动命令拥有模型进程：

```dotenv
LLAMA_AUTOSTART=false
LLM_BASE_URL=http://127.0.0.1:8080/v1
```

```bash
make llama
# 等价于 .venv/bin/python -m serein_ai llama-server
```

外部模式下维护窗口只会断开 HTTP 客户端，不会停止模型；日志会提示这一点。
需要定时卸载模型（尤其 27B）时，保持 `LLAMA_AUTOSTART=true`（默认），或给外部
llama-server 配置 systemd timer/launchd 自行停止。

### 3.3 远端/其它 OpenAI 服务

```dotenv
LLM_BACKEND=openai
LLAMA_AUTOSTART=false
LLM_BASE_URL=http://192.168.1.20:8080/v1
LLM_OPENAI_MODEL=qwen3-14b
```

`openai` 后端不做 llama-server 健康检查，也不做 13GiB 预算预检（预算由那台机器负责）。

---

## 4. 13GiB 预算怎么算

```text
total = GGUF 文件大小
      + ctx × per_token_kv
      + MODEL_OVERHEAD_MB（默认 768MiB）

per_token_kv = kv_layers × kv_heads × head_dim × (bytes(K) + bytes(V))
```

默认 Qwen3-8B：36 层 × 8 KV heads × 128 head_dim：

```text
per_token ≈ 36 × 8 × 128 × (1.0625 + 0.5625) ≈ 59,904 B ≈ 58KiB
16K ctx ≈ 0.91GiB
total ≈ 8.1 + 0.91 + 0.75 ≈ 9.8GiB ≤ 13GiB
```

`make doctor` 会输出：

```text
model=8.1GiB kv=0.9GiB overhead=768.0MiB total=9.8GiB limit=13.0GiB
headroom=3.2GiB
```

如果超限，程序会给出建议：

```text
建议把 LLM_CONTEXT_TOKENS 降到 13312，或换用更小的量化/预设。
```

可用 `LLM_CONTEXT_TOKENS`、`MODEL_PRESET`、`LLAMA_CACHE_TYPE_K/V` 调整。
注意：估算不含 macOS 文件缓存，也不包含 Python 进程；整机仍需 2–3GiB 余量。

---

## 5. Qwen 对话模板与关闭思考

`llama-server` 必须带 `--jinja` 才会使用 GGUF 内的 Jinja chat template。
Serein AI 在群聊里默认、并且建议始终关闭 thinking：

```dotenv
LLM_THINKING=false
LLAMA_REASONING=off
LLAMA_REASONING_BUDGET=0
LLAMA_REASONING_PRESERVE=false
```

四层保证：

1. 启动参数带 `--reasoning off`，由 llama.cpp 在服务端关闭思考；
2. 启动参数带 `--reasoning-budget 0` + `--no-reasoning-preserve`，即使模板默认思考也会立即结束，且不在多轮历史里保留思考；
3. 每个请求带 `{"chat_template_kwargs": {"enable_thinking": false}}`，
   且调用方传 `thinking=true` 也会被强制改成 false；
4. 如果服务端拒绝该字段，客户端**不会**降级重试（那可能会重新打开思考），
   而是直接报错，提示升级 llama.cpp。

另外 `reasoning_content` 永远不会被当作群回复发送；即使服务端只返回
`reasoning_content`，引擎也会走“没有生成内容”的兜底，而不是把思考发到群里。

如果使用很老的 llama.cpp，可以设 `LLAMA_REASONING=none`、`LLAMA_REASONING_BUDGET=-1` 省略服务端参数，
但仍应保留 `LLM_THINKING=false` 与 `--jinja`。

---

## 6. 调优

| 目标 | 做法 |
|---|---|
| 更快 | `MODEL_PRESET=qwen3-8b-q8` 或 `qwen3-4b-q4km`；降 `LLM_CONTEXT_TOKENS` |
| 更高质量 | `qwen3-14b-q4km` / Q5_K_M，或 `qwen3.8-27b-iq3s` |
| 更长上下文 | `qwen3-14b-q4km` + 32K |
| 更省内存 | 降 ctx、降 batch、保持 KV q8/q4 |
| 首 token 更慢 | 正常；16K prompt 预填充需要时间，`cache_prompt` 会复用前缀 |
| 机器很卡 | 关掉 `RANDOM_ENABLED`、`TOPIC_ENABLED`，只保留 @ |

`llama-server` 参数：

```dotenv
LLAMA_GPU_LAYERS=999
LLAMA_BATCH_SIZE=512
LLAMA_UBATCH_SIZE=256
LLAMA_PARALLEL=1
LLAMA_FLASH_ATTN=auto
LLAMA_EXTRA_ARGS=
```

- `-ngl 999`：尽可能多放 Metal/CUDA；
- `-b/-ub`：越大预填充越快，计算缓冲也越大；16GB 机器建议 512/256；
- `-fa`：量化 V cache 通常需要 flash attention；默认 `auto` 不传 flag，避免新旧版本参数差异；
- `--parallel 1`：群聊单并发足够，避免 KV 翻倍。

---

## 7. 排查

| 现象 | 处理 |
|---|---|
| `找不到 llama-server` | `brew install llama.cpp`，或设置 `LLAMA_SERVER_BIN` |
| 启动超时 | 看 `data/llama-server.log`；首次加载 10GiB 模型可能需要 30–90s |
| `failed to allocate` / 系统卡死 | 降 `LLM_CONTEXT_TOKENS`、换 Q4、检查是否还有别的模型进程 |
| `quantized V cache requires flash attention` | 保持 `LLAMA_FLASH_ATTN=auto` |
| 端口占用 | 改 `LLM_BASE_URL` 端口，或停止旧的 llama-server |
| 回复很慢 | 正常：8B Q8 约 10–12 tok/s；普通 @ 约 12–16s；DSH 第一次约 20–25s，后续命中缓存 |
| 中文混英文/思考泄漏 | 确认 `LLM_THINKING=false`、`LLAMA_REASONING=off`、`LLAMA_REASONING_BUDGET=0`、`--jinja`；升级 llama.cpp |
| 状态页看不到预算 | 只有 `LLM_BACKEND=llama` 才有 `.llm.server.estimate` |

健康检查：

```bash
curl -s http://127.0.0.1:8080/health
curl -s http://127.0.0.1:8080/props | jq '{model_path,n_ctx,total_slots}'
curl -s http://127.0.0.1:8787/status | jq '.llm.server'
```

---

## 8. 外部托管示例

systemd（Linux）：

```ini
[Unit]
Description=llama-server Qwen3-14B
After=network.target

[Service]
User=serein
WorkingDirectory=/opt/serein_ai
ExecStart=/usr/local/bin/llama-server -m /opt/models/Qwen3-8B-Q8_0.gguf \
  --host 127.0.0.1 --port 8080 -c 16384 -ngl 999 \
  -b 512 -ub 256 --parallel 1 \
  --cache-type-k q8_0 --cache-type-v q4_0 --jinja
Restart=always

[Install]
WantedBy=multi-user.target
```

然后 `.env`：

```dotenv
LLAMA_AUTOSTART=false
LLM_BASE_URL=http://127.0.0.1:8080/v1
```

launchd 同理；`scripts/serve_llama.sh` 可以前台运行同一套预算参数。
