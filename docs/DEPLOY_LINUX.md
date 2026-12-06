# Linux / Windows / Docker 部署

Serein AI 是纯接入层，不依赖平台特定的推理框架。模型由 llama.cpp 提供，
可以跑在：

1. 同一台机器的 `llama-server`；
2. 局域网/远端 GPU 的 llama.cpp、vLLM、LM Studio、Ollama OpenAI bridge；
3. 任何 OpenAI-compatible 服务。

---

## Linux

### 1. 安装 llama.cpp

```bash
# 方案 A：发行版包（如果有）
sudo apt install llama.cpp

# 方案 B：源码构建（CPU / CUDA / Vulkan 按需打开）
git clone https://github.com/ggml-org/llama.cpp
cmake -S llama.cpp -B llama.cpp/build -DCMAKE_BUILD_TYPE=Release
cmake --build llama.cpp/build -j
export PATH="$PWD/llama.cpp/build/bin:$PATH"
```

### 2. 安装接入层

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[server]'
cp .env.example .env
```

编辑 `.env`：

```dotenv
QQ_ADAPTER=official
LLM_BACKEND=llama
LLAMA_AUTOSTART=true
LLM_BASE_URL=http://127.0.0.1:8080/v1
MODEL_PRESET=qwen3-8b-q8
```

然后：

```bash
.venv/bin/python -m serein_ai doctor
.venv/bin/python -m serein_ai run
```

systemd：

```bash
sudo bash scripts/install_systemd.sh
journalctl -u serein -f
```

如果没有 GPU，14B 会非常慢；Linux CPU 建议用 `qwen3-4b-q4km` 或更小的模型，
或把 `LLM_BASE_URL` 指向 GPU 机器。

---

## Windows

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[server]"
copy .env.example .env
# 安装 llama.cpp（winget / Releases），把 llama-server.exe 放到 PATH，
# 或设置 LLAMA_SERVER_BIN=C:\path\to\llama-server.exe
.\scripts\run_windows.ps1
```

开机自启：任务计划程序 → “登录时运行” → 程序填：

```text
powershell.exe -ExecutionPolicy Bypass -File C:\path\to\serein_ai\scripts\run_windows.ps1
```

---

## Docker（仅接入层）

```bash
docker build -t serein-ai .
docker run -d --name serein --env-file .env \
  -p 8787:8787 -p 8790:8790 \
  -v "$PWD/data:/app/data" serein-ai
```

注意：

- 容器里没有 GPU/llama.cpp，`LLAMA_AUTOSTART` 在镜像里默认 `false`；
- `LLM_BASE_URL` 不能写 `127.0.0.1`（那是容器自己），要写宿主机/远端地址，
  例如 `http://host.docker.internal:8080/v1`；
- `LLM_BACKEND` 可用 `llama`（仍然走 llama.cpp 的 OpenAI 接口）或 `openai`；
- 状态服务默认监听 `127.0.0.1`，容器外访问需 `STATUS_HOST=0.0.0.0`；
- QQ 官方 WebSocket 只需出站网络。

---

## 远端 GPU

```dotenv
LLM_BACKEND=openai
LLAMA_AUTOSTART=false
LLM_BASE_URL=http://192.168.1.20:8080/v1
LLM_OPENAI_MODEL=qwen3-14b
```

此时 13GiB 预算由 GPU 机器负责；本程序只发送 OpenAI chat completions。

如果远端是 vLLM，Qwen3 的 thinking 开关可能不同；保持 `LLM_THINKING=false`，
并确认 vLLM 的模型版本支持 `chat_template_kwargs`。

---

## llama.cpp 启动参数

推荐与 Mac 一致：

```bash
llama-server -m /models/Qwen3-8B-Q8_0.gguf \
  --host 0.0.0.0 --port 8080 \
  -c 16384 -ngl 999 \
  -b 512 -ub 256 --parallel 1 \
  --cache-type-k q8_0 --cache-type-v q4_0 --jinja
```

Linux + NVIDIA 用 `-ngl 999` 把层放 GPU；显存不够时降层数或换 Q4。
更多细节见 [LLAMA_CPP.md](LLAMA_CPP.md)。
