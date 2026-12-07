# Serein AI / 小朵

[![CI](https://github.com/RainYangty/serein_ai/actions/workflows/ci.yml/badge.svg)](https://github.com/RainYangty/serein_ai/actions/workflows/ci.yml)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)

项目地址：<https://github.com/RainYangty/serein_ai>

一个可以直接部署到 QQ 群里的聊天机器人接入层：QQ 官方机器人 / OneBot 负责收消息，SQLite 负责群记忆，**llama.cpp** 负责推理。模型不在这个进程里跑。

当前默认是**纯聊天模式**：机器人把收到的群消息存进 SQLite，只在被 @ 时带最近上下文回复；不做关键词触发、检索、judge 或旧答案复用。

## 特性

- **QQ 官方机器人**：群 @ 消息、全量群消息、主动消息。
- **OneBot v11**：NapCat / LLOneBot / go-cqhttp，可选历史回填。
- **纯聊天**：所有收到的消息入库，@ 时带最近 20 条上下文（含时间）回复。
- **引用消息**：QQ 官方事件带 `message_type=103` / `ref_msg_idx` 时，会读取被引用的正文并放进提示词。
- **随机复述**：随机时间把群友说过的话/表情包原样发出来，不加前缀。
- **表情包**：收到图片/表情包后下载到 `data/media/`，和文字一起参与随机复述；默认保留 7 天。
- **轮盘赌**：`@Serein 轮盘赌` 开局、`@Serein 开枪` 扣扳机；中弹者尝试禁言 60 秒。
- **管理员命令**：`/serein` 前缀；纯聊天模式保留状态、清除、闭嘴、说话、帮助。
- **新对话**：`@Serein /new` 切到新会话，旧消息仍保留在数据库。
- **被骂反击**：@ 机器人骂“笨/傻/蠢”等，随机回一句并尝试禁言 60 秒；群主/管理员不可禁言。
- **只读网页**：`http://127.0.0.1:8787/` 查看群列表、最近消息、表情包和运行状态。
- **定时维护**：维护窗口内保持 QQ 在线、卸载模型；@ 只回固定句，窗口结束自动恢复。
- **速度日志**：每次生成输出 prompt/生成 tok/s；不输出 thinking。
- **可替换模型**：llama.cpp、任意 OpenAI-compatible 服务、自定义 JSON API、离线 mock。

## 架构

```text
QQ / OneBot
   │
   ▼
Serein adapters ──► SQLite（消息 / 会话 / 表情包 / 预算与权限）
   │
   ▼
ChatEngine（纯聊天 / 复述 / 轮盘赌 / 管理员命令）
   │
   ▼
llama.cpp llama-server（OpenAI-compatible）
```

Serein 只做接入和编排，不包含模型推理代码。模型可以跑在本机，也可以跑在局域网另一台机器上。

## 环境要求

- Python 3.10+
- `llama.cpp` 的 `llama-server`（macOS：`brew install llama.cpp`；Linux：自行编译或下载 release）
- 16GB 内存起步；默认 Qwen3-8B Q8_0 + 16K 上下文约 9.8GiB
- QQ 官方机器人需要 AppID / AppSecret，并由群主在手机 QQ 里打开「获取群内全部消息」和「主动发消息」

## 快速开始

```bash
git clone https://github.com/RainYangty/serein_ai.git
cd serein_ai

python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[server]'

cp .env.example .env
# 编辑 .env：至少填写 QQ_APP_ID / QQ_APP_SECRET

make doctor     # 检查模型、预算、配置
make model      # 首次下载默认 Qwen3-8B Q8_0（约 8.1GiB）
make run
```

`make run` 会自动拉起托管的 `llama-server`；如果已经有外部 server：

```dotenv
LLAMA_AUTOSTART=false
LLM_BASE_URL=http://127.0.0.1:8080/v1
```

## QQ 官方机器人配置

在 [QQ 开放平台](https://bot.q.qq.com/) 创建机器人，然后把凭据写进 `.env`：

```dotenv
QQ_ADAPTER=official
QQ_APP_ID=你的AppID
QQ_APP_SECRET=你的AppSecret
QQ_SANDBOX=false
QQ_INTENTS=33554432
```

群主需要在手机 QQ 的机器人设置里打开：

- **获取群内全部消息**：否则机器人只能收到 @ 消息，非 @ 群聊不会进入上下文；
- **主动发消息**：否则随机复述和轮盘赌的主动消息会失败。

纯聊天模式不需要在群里发 `/serein 授权`；收到的消息会直接入库。

> `.env` 已在 `.gitignore` 中，**不要提交真实 AppSecret**。如果泄露，立刻在开放平台重置。

## 纯聊天行为

```text
群友消息 ──► SQLite
              │
@Serein ──────► 最近 20 条上下文 + 当前消息 ──► 模型 ──► 回复
非 @ 消息 ────► 只入库，不回复
```

- 默认 `PURE_CHAT=true`；
- 上下文带每条消息的 `MM-DD HH:MM` 和当前时间；
- 不做关键词、话题门控、随机冒泡、BM25 检索、judge 或旧答案复用；
- 回复长度默认 160 tokens，猫娘人设见 [config/persona_zh.txt](config/persona_zh.txt)；
- 需要更长的上下文：调 `PURE_CHAT_HISTORY`，但会增加预填充时间。

### 新对话

```text
@Serein /new
```

只有 @ 机器人时才会生效；会新开一个 session，旧消息和表情包仍保留。群主/管理员可用。

## 随机复述与表情包

机器人按 `REPLAY_MIN_MINUTES`–`REPLAY_MAX_MINUTES` 随机挑时间，从本群历史里选一条**原样**发出来，不加任何前缀。

- 文字：非 bot、非命令、非网址、无敏感信息、4–240 字；
- 表情包：收到后下载到 `data/media/`，通过 QQ 富媒体 `msg_type=7` 重新上传发送；
- 类型概率按**已存数量**计算：文字 17 条 + 图片 1 张 → 图片约 `1/18`，不是固定 50%；
- 同一内容 6 小时冷却；图片保留 7 天（`MEDIA_TTL_DAYS`），到期删除文件和数据库记录；
- 安静时段默认 `01:00–08:00`。

相关配置：

```dotenv
REPLAY_ENABLED=true
REPLAY_MIN_MINUTES=45
REPLAY_MAX_MINUTES=120
REPLAY_MIN_HISTORY=12
REPLAY_MIN_AGE_MINUTES=10
REPLAY_QUIET_START=01:00
REPLAY_QUIET_END=08:00
MEDIA_TTL_DAYS=7
```

> QQ 官方群聊只支持图片附件形式的图片/表情包；`<faceType=...>`、`<mface...>` 这类原生表情标记不是图片，会被忽略。机器人可以用 unicode emoji（😺🐟✨），但不能发送 QQ 原生大表情。

## 轮盘赌

```text
@Serein 轮盘赌    # 开局：随机把一颗子弹放进 1–6 号弹槽
@Serein 开枪      # 当前说话人扣一次扳机
```

- 第 1–5 枪的条件概率是 `1/6, 1/5, 1/4, 1/3, 1/2`，第 6 枪必中；
- 安全台词里的 `( n / 6 )` 表示**已经开了几枪**，不是概率；
- 命中时 1/5 概率触发卡壳：
  ```text
  呀？卡壳了？
  没人躲得过审判
  ```
  然后禁言 60 秒；其余情况发“英雄们的故事……”并禁言；
- 需要机器人有群管理员权限；群主/管理员本身无法被禁言；
- `/serein 轮盘赌`、`/serein 开枪` 也保留；
- 游戏状态只在内存里，重启重置。

## 管理员命令

前缀 `/serein`，也支持全角 `／serein`。命令只允许群主/管理员或 `QQ_OWNER_OPENIDS` 中的账号。

| 命令 | 作用 |
|---|---|
| `/serein 状态` | 记录数、上下文、模型、显存、连接状态 |
| `/serein 清除` | 删除本群消息记录、表情包和会话 |
| `/serein 闭嘴 30` | 安静 30 分钟，只保留 @ 回复 |
| `/serein 说话` | 解除安静 |
| `/serein 帮助` | 命令列表 |
| `/new` | 开新对话（必须 @ 机器人） |

完整模式（`PURE_CHAT=false`）下才会启用授权、随机冒泡、话题接话等旧功能。

## 网页内容

被 @ 的消息里带公网 URL 时，机器人会抓取网页正文，作为上下文交给模型：

```text
@Serein 看看 https://example.com/article 说了什么
```

- 只抓取 `http/https` 公网地址，拒绝 localhost、内网 IP、file:// 等；
- 只取 `text/html` / `text/plain`，最多约 1MB，正文截断到 6000 字；
- 不执行 JavaScript，纯前端渲染页面可能抓不到；
- 抓取超时默认 10 秒。

```dotenv
WEB_FETCH_ENABLED=true
WEB_FETCH_MAX_CHARS=6000
WEB_FETCH_TIMEOUT_SECONDS=10
```

## 网页查看

服务启动后打开：

```text
http://127.0.0.1:8787/
```

可以只读查看群列表、最近 100 条消息、表情包缩略图，以及适配器/模型/连接/显存状态。

默认只监听 `127.0.0.1`。局域网访问时设置：

```dotenv
STATUS_HOST=0.0.0.0
STATUS_TOKEN=一个足够长的随机字符串
```

设置 token 后，网页会提示输入，API 需要 `Authorization: Bearer <STATUS_TOKEN>`。不要把带群聊记录的端口直接暴露到公网。

## 模型与预算

默认：

```dotenv
MODEL_PRESET=qwen3-8b-q8
LLM_CONTEXT_TOKENS=16384
MODEL_MEMORY_LIMIT_GB=13
```

| 预设 | 模型 | 文件大小 | 建议上下文 |
|---|---|---:|---:|
| `qwen3-8b-q8` | Qwen3-8B Q8_0 | ≈8.1GiB | 16384 |
| `qwen3-14b-q4km` | Qwen3-14B Q4_K_M | ≈8.4GiB | 16384 |
| `qwen3-14b-q5km` | Qwen3-14B Q5_K_M | ≈9.8GiB | 16384 |
| `qwen3-14b-q6k` | Qwen3-14B Q6_K | ≈11.3GiB | 8192 |
| `qwen3-4b-q4km` | Qwen3-4B Q4_K_M | 轻量 | 16384 |

`make doctor` 会用权重 + KV cache + 运行开销做预算估算；超过 `MODEL_MEMORY_LIMIT_GB` 会拒绝启动。

## 定时维护

默认窗口：

```text
09:00–09:30
15:00–15:30
21:00–21:30
```

提前 5 分钟进入。维护期间：

- **不断开 QQ**（`MAINTENANCE_DISCONNECT_QQ=false`）；
- 停止托管的 `llama-server`，释放显存；
- 普通 @ 对话只回：
  ```text
  我累了，半小时后再找我吧
  ```
  不调用模型；
- 管理员命令、轮盘赌等不依赖模型的玩法仍可用；
- 窗口结束自动重新加载模型。

```dotenv
MAINTENANCE_ENABLED=true
MAINTENANCE_WINDOWS=09:00-09:30,15:00-15:30,21:00-21:30
MAINTENANCE_LEAD_MINUTES=5
MAINTENANCE_UNLOAD_MODEL=true
MAINTENANCE_DISCONNECT_QQ=false
```

## 配置

完整模板见 [.env.example](.env.example)，常用项：

```dotenv
DATA_DIR=./data
QQ_ADAPTER=official
LLM_BACKEND=llama
MODEL_PRESET=qwen3-8b-q8
LLM_CONTEXT_TOKENS=16384
LLAMA_AUTOSTART=true
PURE_CHAT=true
PURE_CHAT_HISTORY=20
REPLAY_ENABLED=true
MEDIA_TTL_DAYS=7
ADMIN_PREFIX=/serein
```

其他后端：

```dotenv
# 任意 OpenAI-compatible 服务
LLM_BACKEND=openai
LLAMA_AUTOSTART=false
LLM_BASE_URL=http://127.0.0.1:8080/v1
LLM_OPENAI_MODEL=qwen3-8b
```

## 测试与自检

```bash
make test
make lint
make doctor
```

测试全部使用 mock 模型和临时数据库，不需要下载模型或连接 QQ。

## 部署

- macOS：[docs/DEPLOY_MAC.md](docs/DEPLOY_MAC.md)；launchd 模板在 `deploy/launchd/`。
- Linux：[docs/DEPLOY_LINUX.md](docs/DEPLOY_LINUX.md)；systemd 模板在 `deploy/systemd/`。
- Docker：`docker build -t serein-ai .`，运行时挂载 `.env` 和 `data/`。
- 远程模型：[docs/LLAMA_CPP.md](docs/LLAMA_CPP.md)、[docs/QWEN4_DISTRIBUTED.md](docs/QWEN4_DISTRIBUTED.md)。

## 项目结构

```text
src/serein_ai/
  adapters/       QQ 官方 / OneBot / API / mock
  llm/            llama.cpp / OpenAI / custom / mock 后端
  engine.py       消息路由、纯聊天、复述、轮盘赌、命令
  history.py      SQLite、session、媒体记录
  media.py        表情包下载与安全过滤
  persona.py      提示词与人设
  config.py       配置与预算
  api_server.py   OpenAI-compatible / 通用 HTTP API
config/           人设
docs/             部署、API、模型、架构文档
tests/            pytest
```

## 已知边界

- QQ 官方接口没有“拉取群历史”API；全量消息只能从机器人开始接收后滚动收集。
- 官方群聊不支持发送 QQ 原生表情；支持图片/表情包附件和 unicode emoji。
- 官方富媒体上传单次上限 5MB；超过的图片会跳过。
- 主动消息、禁言都需要平台/群管理员权限。
- 不支持 QQ 单聊（C2C）事件；当前以群聊为主。
- `llama.cpp` RPC 跨机推理仍是实验性的，1GbE 下不一定比单机快。

更多：[docs/LIMITATIONS.md](docs/LIMITATIONS.md)。

## 安全

- 不要提交 `.env`、`data/`、`models/`。
- API 模式暴露到局域网/公网时必须设置 `API_TOKEN`。
- 生产环境用独立的系统用户运行，限制 `QQ_ALLOWED_GROUP_IDS`。
- 发现安全问题请不要公开 issue，见 [SECURITY.md](SECURITY.md)。

## 许可与致谢

代码使用 **GNU Affero General Public License v3.0 or later（AGPL-3.0-or-later）**，见 [LICENSE](LICENSE)。如果你修改本项目后把它作为网络服务提供给用户，需要向这些用户提供对应源码。模型权重不包含在本仓库中；默认 Qwen3-8B 及可选 Qwen 模型为 Apache-2.0，llama.cpp 为 MIT，详见 [NOTICE](NOTICE)。

贡献指南见 [CONTRIBUTING.md](CONTRIBUTING.md)。
