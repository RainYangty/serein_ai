# QQ 官方机器人接入指南

本文按 2026-12 的 QQ 开放平台文档整理。平台界面可能更新，以官方文档为准。

官方文档：

- [启动接入 / 获取凭证](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/api-use.html)
- [群消息（全量模式）](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_message_create.html)
- [群@机器人消息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_at_message_create.html)
- [消息收发概述 / 主动消息与被动消息](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html)

---

## 1. 创建机器人

1. 打开 [QQ 开放平台](https://q.qq.com/)，登录并创建机器人应用。
2. 在「开发设置」拿到 **AppID** 和 **AppSecret**。
3. 在「沙箱配置」里把机器人加入一个测试群；正式上线需要按平台要求提交审核。
4. 把机器人拉进目标 QQ 群（需要群主操作）。

`.env`：

```dotenv
QQ_ADAPTER=official
QQ_APP_ID=你的AppID
QQ_APP_SECRET=你的AppSecret
QQ_API_BASE=https://api.bot.qq.com
QQ_SANDBOX=false
```

> 旧的 `api.sgroup.qq.com` / `bots.qq.com` 域名仍可能可用；程序默认先用 `api.bot.qq.com`，token 获取失败会自动回退到 `bots.qq.com`。如账号仍在旧沙箱，设置 `QQ_SANDBOX=true` 或直接覆盖 `QQ_API_BASE`。

---

## 2. 打开两个关键开关（群主操作）

这是“管理员放权”的平台层，必须由**群主在手机 QQ** 里完成：

1. 群设置 → 机器人 → 找到小朵 → 权限设置；
2. 打开 **「获取群内全部消息」/「接收所有消息」**；
3. 打开 **「主动发消息」**。

打开后：

- 群里**未 @ 机器人**的消息也会以 `GROUP_MESSAGE_CREATE` 事件推送；
- 机器人可以发送无 `msg_id` 的主动消息（随机冒泡）。

如果没有打开：

- 只能收到 `GROUP_AT_MESSAGE_CREATE`（@ 消息）；
- 话题接话/随机冒泡不会工作；
- `QQ_REQUIRE_FULL_MODE=true`（默认）会直接跳过这两类触发，避免空转。

机器人启动后，可以在群里发：

```text
@小朵 /serein 状态
```

确认「全量消息: 已收到」。刚启动时如果群里还没有人发过未 @ 的消息，可能显示“未收到”，等一条普通群消息后再看。

---

## 3. 应用层授权

平台开关打开还不够。小朵默认**不保存任何群消息**。群主/管理员在群里发：

```text
@小朵 /serein 授权
```

或直接：

```text
/serein 授权
```

权限来源：

- 官方事件里的 `author.member_role`，值为 `owner` / `admin`；
- 或 `QQ_OWNER_OPENIDS` 里的 `member_openid`（机器人 owner）。

授权后：

- 本群开始滚动记录最近 100 条（默认）；
- 管理员可以 `/serein 收回` 停止记录，`/serein 清除` 删除；
- 普通群友不能授权。

> 官方平台没有“拉取历史消息”接口，所以授权前的 100 条无法回填。授权后收到一条记一条；如果群很活跃，几分钟就能填满。需要立即回填，请用 [OneBot 模式](LIMITATIONS.md#onebot-模式)。

---

## 4. 事件与权限

程序监听 `GROUP_AND_C2C_EVENT`（`1 << 25 = 33554432`），处理：

| 事件 | 用途 |
|---|---|
| `GROUP_AT_MESSAGE_CREATE` | 有人 @ 小朵 |
| `GROUP_MESSAGE_CREATE` | 全量群消息（群主打开开关后） |
| `GROUP_ADD_ROBOT` | 机器人入群，初始化群记录 |
| `GROUP_DEL_ROBOT` | 机器人退群，关闭该群历史/随机 |
| `GROUP_MSG_REJECT` | 群管理员关闭主动消息，停止随机冒泡 |
| `GROUP_MSG_RECEIVE` | 群管理员重新允许主动消息 |

消息里的 `author.member_role` 用于管理员鉴权；`mentions[].is_you` 用于判断是否 @ 了机器人。

---

## 5. 被动回复、主动消息与额度

官方规则（以文档为准）：

- 被动回复：带 `msg_id`，有效期 **60 分钟**；每条消息可回复 **5 次**（机器人管理员是该群群主/管理员时 **50 次**）。
- 同一个 `msg_id + msg_seq` 重复发送会失败；程序会为同一消息递增 `msg_seq`。
- 主动消息：无 `msg_id`；需要群主打开「主动发消息」，用户也可以在客户端关闭接收。
- 群聊主动消息参考额度：约 **1000 条/群/天**，单关系维度 20 条/分钟（不同认证类型略有差异）。

本程序的策略：

- @：被动回复，不消耗主动额度；
- 话题：默认也走被动回复（带触发消息 `msg_id`）；
- 随机冒泡：主动消息；
- 每小时最多 12 条回复（`REPLY_HOURLY_CAP`），随机 45–120 分钟一次，远低于平台额度；
- 被动回复失败时自动尝试主动消息（如果群允许），并记录错误。

---

## 6. 常见错误

| 现象 | 原因 / 处理 |
|---|---|
| 启动报“缺少 QQ_APP_ID / QQ_APP_SECRET” | `.env` 没填或没在项目根目录 |
| WebSocket 连不上 / 401 | AppID/Secret 错、机器人未上线、沙箱环境不对 |
| 只能收到 @，收不到普通消息 | 群主没打开「获取群内全部消息」 |
| 随机冒泡发送失败“主动消息失败, 无权限” | 群主没打开「主动发消息」，或用户关闭了接收 |
| `GROUP_MESSAGE_CREATE` 没有 `author.member_role` | 平台版本差异；可在 `QQ_OWNER_OPENIDS` 配 owner，或让群主用 @ 命令 |
| 回复很慢 | 普通 @ 直接生成约 15–20s；打招呼约 2–4s。可换 `qwen3-8b-q8`/`qwen3-4b-q4km`、降低 `LLM_MAX_TOKENS`，或保持 `RETRIEVAL_ENABLED=false` |
| `/serein 授权` 没反应 | 发送者不是群主/管理员，或 `QQ_TRUST_GROUP_ADMINS=false` 且不在 owner 列表 |
| 状态服务打不开 | 默认只绑定 `127.0.0.1:8787`；Mac mini 本机访问，或改 `STATUS_HOST=0.0.0.0`（注意安全） |

查看日志：

```bash
tail -f data/serein.out.log data/serein.err.log
```

查看状态：

```bash
curl -s http://127.0.0.1:8787/status | jq
```

---

## 7. 最小权限与隐私建议

- 只给必要的群授权；`QQ_ALLOWED_GROUP_IDS` 可以写死允许的群。
- 定期 `/serein 清除`，或把 `HISTORY_TTL_DAYS` 调小。
- 不要把 `.env`、`data/serein.db` 提交到 Git。
- 不要把状态服务暴露公网；默认只监听 localhost。
- 机器人输出仍可能幻觉；不要让它处理密码、身份证、银行卡等敏感信息。
