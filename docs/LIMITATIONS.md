# 已知边界与设计取舍

这份文档比 README 更直白。部署前请确认你能接受这些限制。

---

## 1. 官方接口没有“拉取群历史”

QQ 官方机器人提供的是**实时事件推送**：

- `GROUP_AT_MESSAGE_CREATE`：@ 机器人；
- `GROUP_MESSAGE_CREATE`：群主打开「获取群内全部消息」后的全量消息。

没有 `get_group_msg_history` 这类官方 API。因此：

- 小朵的“最近 100 条”是**授权后滚动收集**的；
- 授权前/机器人离线期间的消息无法补；
- 需要“授权后立刻有 100 条”时，只能用 OneBot 模式（非官方协议）。

这不是实现偷懒，是平台边界。

---

## 2. 主动消息依赖平台开关和用户设置

随机冒泡需要：

1. 群主在手机 QQ 打开机器人的「主动发消息」；
2. 群成员没有在客户端关闭“接收主动消息”；
3. 平台额度未用完。

任一不满足，发送会失败。程序会把该群 `active_enabled` 置 0 并停止随机冒泡，
但**无法自动帮你打开平台开关**。

官方文档：主动消息额度约 1000 条/群/天，单关系维度 20 条/分钟（不同认证类型有差异）。
本程序默认每小时最多 12 条回复、45–120 分钟一次随机，远低于额度。

---

## 3. Qwen3-14B 不是“万能猫娘”

默认模型是 Qwen3-8B 的 Q8_0 量化，中文能力远好于旧的 4B 模型，但它仍然是
通用对话模型：

- 猫娘人设靠 system prompt + 最近群聊上下文维持，不是权重里的“猫娘”；
- 复杂问题、实时信息、专业领域仍可能幻觉；
- 14B 的指令跟随更好，但不等于不会跑题；
- 群聊里可能复读、过度接话，需要用冷却/门控/字数限制约束。

我们做了这些缓解：

1. 中文 system prompt + 明确的“默认简体中文”；
2. `LLM_THINKING=false` + `--reasoning off` + `--reasoning-budget 0`，强制关闭思考；
3. 回复清洗 + 长度限制 + 失败兜底；
4. 话题门控让大多数消息不触发模型；
5. 随机冒泡只挑安全旧消息。

如果你需要更强的知识/工具调用，应该接更大的模型或 RAG，而不是把群聊 14B 当客服。

---

## 4. 没有微调

当前实现是：

```text
Qwen3-8B（Q8_0 GGUF，llama.cpp）
  + 猫娘 system prompt
  + 最近群聊上下文
  + 触发/限流/权限
```

不是 LoRA/全参微调。原因：

- 群聊人设用提示词 + 最近上下文已经够用；
- 13GiB 预算要留给推理，不适合同时训练；
- 14B LoRA 需要云端 GPU，和 Mac 常驻推理是两件事。

真要做 LoRA，建议云端 GPU 训练 → 合并/量化成 GGUF → 用 `MODEL_PRESET=custom`
接回来。不要在本机边推理边训练。

---

## 5. 100 条不是“无限记忆”

- 每群最多 100 条，超过丢弃最旧；
- TTL 默认 7 天；
- 不做跨群用户画像；
- 不做长期事实抽取/向量库；
- 不做图片 OCR、语音转写（只记 `[图片]`/`[语音]` 占位符）。

这是隐私和内存的折中。需要更长记忆，应该另加向量库和摘要，而不是把 100 条
无限放大（prompt 会超 16K，KV 也会涨）。

---

## 6. 延迟

16GB M5 MacBook Air，Qwen3-8B Q8_0，16K ctx：

- 打招呼/道谢：约 2–4s（跳过 judge，短 prompt）；
- 普通 @：默认直接生成，约 12–16s；打开检索后 judge + 生成约 20–28s；
- 话题/随机：一次生成，约 12–20s；
- 首次请求包含 prompt 预填充，更慢；
- 生成约 10–12 tok/s。

群聊场景可以接受，但不是“秒回”。要更快：

- 换 `qwen3-8b-q8` 或 `qwen3-4b-q4km`；
- 降低 `LLM_CONTEXT_TOKENS`；
- 保持 `RETRIEVAL_ENABLED=false`（默认）；如开启检索，减少 `RETRIEVAL_TOP_K`；
- 降低 `LLM_MAX_TOKENS`（默认 160，可降到 120）；
- 用 M5 Pro/Max 或远端 GPU。

---

## 7. 13GiB 是模型进程预算，不是整机上限

`MODEL_MEMORY_LIMIT_GB=13` 约束的是：

```text
GGUF 权重 + KV cache + llama.cpp 计算缓冲
```

**不是** macOS 全局内存上限。16GB 机器上：

- 默认 8B Q8 + 16K：约 9.8GiB；
- macOS、Python、SQLite、QQ 连接仍占 2–3GiB；
- 如果同时开浏览器/IDE/别的模型，系统会紧张。

所以：

- 系统吃紧 → 降 `LLM_CONTEXT_TOKENS`；追求质量 → `qwen3-14b-q4km`/`q5km`；
- 8GB 机器 → `qwen3-4b-q4km`，并把 `MODEL_MEMORY_LIMIT_GB` 降到 5–6；
- `llama.cpp` 没有进程内 allocator 硬上限，13GiB 靠“选模型/上下文/KV/批大小”
  保证，`doctor` 预检 + 活动监视器实测。

---

## 8. 官方 API 的错误码/字段会变

平台在 2025–2026 之间改过多次域名、事件、主动消息策略。本实现按 2026-12 文档写：

- API base `https://api.bot.qq.com`；
- token `POST /app/getAppAccessToken`；
- WebSocket `/gateway`；
- 群消息 `GROUP_AT_MESSAGE_CREATE` / `GROUP_MESSAGE_CREATE`；
- 发送 `POST /v2/groups/{group_openid}/messages`。

如果平台再变，可能需要改 `adapters/official.py`。日志里的 `QQ API 4xx/xxx`
是排查入口。

---

## 9. OneBot 模式

OneBot（NapCat / LLOneBot）能：

- 读取完整群历史（`get_group_msg_history`）；
- 不受官方主动消息开关限制；
- 在 Linux/Windows 上跑。

但它是**非官方协议**，可能违反 QQ 用户协议、导致账号风控/封禁。请只用你有权
自动化的账号，并自行承担风险。不要把 OneBot 和官方机器人混在同一个 QQ 号上。

---

## 10. 模型服务生命周期

- **托管模式**（`LLAMA_AUTOSTART=true`）：本进程启动/停止 llama-server；崩溃时
  llama-server 可能残留，需要 `pkill llama-server` 或重启；
- **外部模式**（`LLAMA_AUTOSTART=false`）：模型由 systemd/launchd/手动命令管理；
  本程序维护窗口不会停模型；
- 两种模式下都只允许一个进程占用同一个 `LLM_BASE_URL` 端口。

---

## 11. 安全与合规

- 群聊内容可能包含隐私；授权前不落盘，授权后也只有 100 条/7 天。
- 随机冒泡会引用旧消息，虽然过滤了手机号、身份证、API key，但不能保证 100% 不漏；
  敏感群建议关闭随机。
- 不要让状态服务/llama-server 暴露公网；默认 localhost。
- 不要用机器人骚扰、刷屏、引战、冒充人类或绕过平台限制。
- 模型输出可能幻觉；涉及医疗、法律、金融、安全的内容不要当真。

---

## 12. 哪些需求本版本不做

- 图片理解、语音识别；
- 多机器人协作、跨群同步；
- Web 管理后台（只有只读 `/status`）；
- 自动通过好友/入群审核；
- 模型热切换（改 `.env` 后重启）；
- 多进程/多卡推理（请直接接 vLLM/llama.cpp 的多卡服务）。

这些都可以在现有接入层上扩展，但不是当前 0.2.0 的范围。
