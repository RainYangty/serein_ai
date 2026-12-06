# 接入自定义模型 API

项目支持四种模型后端：

| `LLM_BACKEND` | 用途 |
|---|---|
| `llama` | llama.cpp `llama-server`（默认，带托管/13GiB 预算预检） |
| `openai` | 任意 OpenAI-compatible：LM Studio / vLLM / Ollama / 远端 llama.cpp |
| `custom` | 任意 HTTP JSON 接口，自定义路径和响应字段 |
| `mock` | 离线演示 |

自定义后端也适用于“我的模型服务不是 OpenAI 格式”的情况。

---

## 1. 接口约定

`LLM_BACKEND=custom` 时，程序会向 `CUSTOM_LLM_URL` 发送：

```json
{
  "model": "custom",
  "messages": [
    {"role": "system", "content": "..."},
    {"role": "user", "content": "..."}
  ],
  "max_tokens": 200,
  "temperature": 0.85,
  "top_p": 0.92,
  "stream": false
}
```

`CUSTOM_LLM_EXTRA_BODY` 里的字段会合并进请求体，例如：

```dotenv
CUSTOM_LLM_EXTRA_BODY={"user_id":"serein","enable_thinking":false}
```

鉴权头：

```dotenv
CUSTOM_LLM_AUTH_HEADER=Authorization
CUSTOM_LLM_AUTH_PREFIX=Bearer
CUSTOM_LLM_API_KEY=your-key
```

留空 `CUSTOM_LLM_API_KEY` 则不发送鉴权头。

---

## 2. 配置示例

```dotenv
LLM_BACKEND=custom
CUSTOM_LLM_URL=http://127.0.0.1:8000/v1/chat
CUSTOM_LLM_MODEL=my-catgirl-4b
CUSTOM_LLM_API_KEY=sk-xxx
CUSTOM_LLM_RESPONSE_PATH=data.answer
CUSTOM_LLM_EXTRA_BODY={"user_id":"serein"}
```

如果模型服务返回：

```json
{"data":{"answer":"喵，你好呀。"}}
```

设置：

```dotenv
CUSTOM_LLM_RESPONSE_PATH=data.answer
```

如果返回标准 OpenAI 格式：

```json
{"choices":[{"message":{"content":"喵，你好呀。"}}]}
```

设置：

```dotenv
CUSTOM_LLM_RESPONSE_PATH=choices.0.message.content
```

`CUSTOM_LLM_RESPONSE_PATH` 支持点号和数组下标。

### 常见响应路径

| 返回结构 | 路径 |
|---|---|
| `{"choices":[{"message":{"content":"..."}}]}` | `choices.0.message.content` |
| `{"choices":[{"text":"..."}]}` | `choices.0.text` |
| `{"response":"..."}` | `response` |
| `{"output":"..."}` | `output` |
| `{"data":{"answer":"..."}}` | `data.answer` |
| 纯文本 | 留空或任意路径，程序会回退到纯文本 |

如果路径取不到，程序会自动尝试上述常见字段；仍失败会报错并记录响应前 300 字符。

---

## 3. 测试

先启动 API 模式：

```bash
make run
```

直接调用模型接口：

```bash
curl -X POST http://127.0.0.1:8790/api/v1/model/chat \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"你好"}],"max_tokens":50}'
```

如果这里能返回文本，群聊的 @、话题、历史判断都会走同一个后端。

---

## 4. 用 OpenAI-compatible 服务

如果服务已经是标准 OpenAI 格式，不需要 `custom`，直接：

```dotenv
LLM_BACKEND=openai
LLM_BASE_URL=http://127.0.0.1:8080/v1
LLM_OPENAI_MODEL=qwen3.8-27b
LLM_API_KEY=local
```

程序会调用 `POST /chat/completions`，并兼容 `chat_template_kwargs` 被拒绝的服务器。

---

## 5. 注意

- 不支持流式；每次请求等待完整文本。
- 系统提示词/中文人设仍由本项目发送，模型服务不需要内置猫娘。
- 如果模型服务要求不同的请求体（例如 `prompt` 而不是 `messages`），目前需要加一层适配器；可以在此后端上扩展。
- 不要把 `CUSTOM_LLM_API_KEY` 提交到 Git。
