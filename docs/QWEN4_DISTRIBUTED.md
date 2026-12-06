# Qwen4-35B-A3B：笔记本 + Mac 分布式部署

结论：**技术上可以尝试**。但建议先跑“笔记本单机 3-bit”，确认质量和速度；
只有在显存/内存不够、又必须上 Q4 时，再用 Mac 作为 llama.cpp RPC worker。

---

## 1. 模型与文件大小

Qwen4-35B-A3B 是 2026-12 开源的 35B 总参数 / 约 3B 激活的稀疏 MoE，
Apache-2.0。Unsloth 的 GGUF 是**两个分片文件**，两个都要下载。

| 量化 | 两个分片合计 | 说明 |
|---|---:|---|
| `UD-Q4_K_M` | ≈32.8GiB | 质量较好；笔记本 32GB 单机很紧，适合分布式 |
| `UD-Q3_K_XL` | ≈28.8GiB | **推荐先试**；8GB VRAM + 32GB RAM 可尝试 |
| `UD-IQ3_S` | ≈27.8GiB | 略小，质量接近 Q3 |
| `UD-IQ2_M` | ≈24.8GiB | 更省内存，但 2-bit 质量损失明显 |

下载示例：

```bash
huggingface-cli download unsloth/Qwen4-35B-A3B-GGUF \
  --include "UD-Q3_K_XL/*" --local-dir ./models/qwen4
```

文件必须保持 `*-00001-of-00002.gguf` / `*-00002-of-00002.gguf` 的命名和同目录。

> 第二个分片约 10.7GiB，主要是大词表/嵌入相关张量。llama.cpp 默认 mmap，
> 不要用 `--no-mmap`；否则 32GB 笔记本很容易被这个分片吃满。

---

## 2. 推荐路径 A：笔记本单机（先跑这个）

笔记本：32GB RAM + RTX 3070 Laptop 8GB。

```bash
# Windows 用 llama-b13002-bin-win-cuda-12.4-x64.zip 里的 llama-server.exe
# Linux/macOS 用对应 build（必须 b13002 或更新，Qwen4 需要 qwen4exp 支持）
llama-server \
  -m models/qwen4/Qwen4-35B-A3B-UD-Q3_K_XL-00001-of-00002.gguf \
  --host 0.0.0.0 --port 8080 \
  -c 8192 -ngl auto -b 512 -ub 256 --parallel 1 \
  --cache-type-k q8_0 --cache-type-v q4_0 \
  --jinja --reasoning off --reasoning-budget 0
```

- `-ngl auto` 让 llama.cpp 尽量把层放到 3070；放不下的层留在 CPU。
- 如果报显存不足，降 `-c`（8192 → 4096）或换 `UD-IQ3_S`。
- 如果 CPU 内存吃紧，换 `UD-IQ2_M`。
- 先用 `curl http://127.0.0.1:8080/v1/models` 确认服务起来。

Mac 上的 Serein 指向笔记本：

```dotenv
# Mac: serein_ai/.env
LLM_BACKEND=openai
LLAMA_AUTOSTART=false
LLM_BASE_URL=http://<笔记本局域网IP>:8080/v1
LLM_OPENAI_MODEL=qwen4-35b-a3b
LLM_TIMEOUT_SECONDS=300
```

DSH 仍然接 Serein：

```yaml
baseURL: http://127.0.0.1:8790/v1
models:
  - id: serein-qwen
```

这样可以保留 Serein 的请求日志、速度日志、`cache_prompt` 和关闭 thinking。

---

## 3. 可选路径 B：Mac 作为 RPC worker

适用：Q4_K_M 在笔记本单机装不下，需要再借 Mac 的 12GB Metal。
Mac 是 M4 16GB，实测 RPC worker 可用 Metal 工作集约 **12.1GiB**。

### 3.1 两台机器用同一个 llama.cpp 版本

RPC 协议必须完全一致。建议都用 **b13002 或更新**（本机已验证 b13002 支持 `qwen4exp`）。
不要一台 b13002、一台 brew 的旧版本。

### 3.2 Mac 启动 RPC worker

```bash
bash scripts/start_rpc_mac.sh
# 等价于：
# ggml-rpc-server -H 0.0.0.0 -p 50052 -d MTL0
```

Mac 的局域网地址（本机示例）：`192.168.1.2`。
只允许局域网访问 50052；RPC **没有鉴权**，不要暴露到公网。

### 3.3 笔记本启动 coordinator

```bash
llama-server \
  -m models/qwen4/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf \
  --host 0.0.0.0 --port 8080 \
  --rpc 192.168.1.2:50052 \
  -c 8192 -ngl all -ts 2,3 \
  --cache-type-k q8_0 --cache-type-v q4_0 \
  --jinja --reasoning off --reasoning-budget 0
```

- `-ts 2,3` 是本地 GPU : Mac RPC 的层比例，可按显存调整（8GB : 12GB ≈ 2:3）。
- 如果 OOM：降 `-ngl` 层数、降 `-c`、换 Q3/IQ3。
- 如果 RPC 连接失败：检查 Mac 防火墙、50052、两台机器是否能 `nc -vz <mac-ip> 50052`。
- 1GbE 下 RPC 每 token 都有跨机通信；**同量化下单机通常更快**，分布式主要用于“装得下”。

### 3.4 速度预期

- 35B-A3B 每 token 只激活约 3B，但权重仍要读 25–33GiB；
- 笔记本 3070 8GB + DDR 内存，预计个位数 token/s；
- 1GbE RPC 再增加延迟，可能 1–5 tok/s；
- 首次加载/预填充很慢，适合群聊低频回复，不适合高并发。

---

## 4. 为什么不建议一上来就分布式

1. 1GbE 不是 RDMA，RPC 会放大每 token 延迟；
2. 两台机器的 llama.cpp 版本/后端必须严格一致，排错成本高；
3. Q3_K_XL 已经能在 32GB 笔记本上跑，先测单机更简单；
4. 分布式真正的价值是“Q4 装不下时借内存”，不是“加速”。

---

## 5. 需要确认的信息

要在当前环境继续落地，需要笔记本侧：

- Windows 还是 Linux？
- 能否从 Mac `ssh` 到笔记本（IP / 用户）？
- 剩余磁盘是否 ≥ 35GB（两个分片 + 临时文件）？
- NVIDIA 驱动/CUDA 版本（3070 Laptop 建议 CUDA 12.4 build）？
- 想先跑 `Q3_K_XL` 单机，还是直接 `Q4_K_M` 分布式？

Mac 侧已经验证：`ggml-rpc-server` 可启动，`MTL0` 可用约 12.1GiB。
