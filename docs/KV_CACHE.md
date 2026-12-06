# KV Cache 量化与上下文预算

## 结论

Serein AI 不实现 KV cache，全部由 llama.cpp 管理。默认使用：

```text
--cache-type-k q8_0   # K 约 1.06 字节/元素
--cache-type-v q4_0   # V 约 0.56 字节/元素
--flash-attn / -fa
```

配置：

```dotenv
LLAMA_CACHE_TYPE_K=q8_0
LLAMA_CACHE_TYPE_V=q4_0
LLAMA_FLASH_ATTN=true
```

llama.cpp 支持 K/V 分离量化，这解决了旧版进程内推理只能同宽量化的问题。

---

## 为什么默认 K8 / V4

Qwen3-8B 的 KV cache 每 token：

```text
36 层 × 8 KV heads × 128 head_dim × (K字节 + V字节)
= 36,864 × (1.0625 + 0.5625) ≈ 59,904 B ≈ 58KiB
```

- 16K ctx ≈ 0.91GiB；
- 如果 K/V 都用 f16：约 2.25GiB，仍然在 13GiB 内但余量更小。

K 用 q8_0 质量损失很小，V 用 q4_0 更省；这是 13GiB 内跑 8B + 16K 的关键。

---

## 上下文压缩

当前项目分三层：

1. **历史层**：SQLite 只保留最近 `HISTORY_LIMIT=100` 条；
2. **Prompt 层**：普通回复只带最近 8 条、单条截断到 90 字；judge 只看 3 条候选（160 字）；打招呼走单独的短 prompt；
3. **KV 层**：llama.cpp 的 K8/V4 量化 + `cache_prompt` 前缀复用。

没有做“旧消息摘要替换”。摘要需要额外模型调用，且会改变历史事实；如果要做，
建议在 `sessions` 表加 `summary` 字段并定期生成。

---

## 超限时

启动前 `model_budget.py` 会估算：

```text
GGUF + ctx × 58KiB + 768MiB ≤ 13GiB
```

超限时：

- `make doctor` 打印建议 ctx；
- `make run` 拒绝启动并提示降低 `LLM_CONTEXT_TOKENS` 或换 `qwen3.8-27b-iq3xxs`。

运行中如果 prompt 仍然超长，llama-server 会返回 400，客户端会转成中文错误：

```text
prompt 超出 llama-server 上下文（16384 tokens）...
```

这时降低 `HISTORY_LIMIT` 或提高 `LLM_CONTEXT_TOKENS`（同时确认预算）。

---

## 监控

```bash
curl -s http://127.0.0.1:8787/status | jq '.llm.server'
```

关键字段：

```json
{
  "managed": true,
  "running": true,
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

注意这是**启动前估算**，不是实时 GPU 占用。实际峰值建议用 macOS 活动监视器 /
`nvidia-smi` 观察一次；如果接近上限，降低上下文或换 Q4。
