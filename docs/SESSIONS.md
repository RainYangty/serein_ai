# Session 记录（SQL）

每条消息现在都会关联到一个 session。默认按「群 + 平台」聚合，**30 分钟无活动**就开启新 session。

## 表结构

```sql
sessions(
  session_id TEXT PRIMARY KEY,
  platform TEXT NOT NULL,
  group_id TEXT NOT NULL,
  started_at REAL NOT NULL,
  last_active_at REAL NOT NULL,
  message_count INTEGER DEFAULT 0,
  user_count INTEGER DEFAULT 0,
  title TEXT,
  summary TEXT
)
```

`messages` 增加 `session_id` 列；旧数据库启动时会自动 `ALTER TABLE` 迁移。

## 行为

- 授权群收到第一条消息 → 创建 session；
- 30 分钟内继续消息 → 复用同一 session；
- 超过 30 分钟 → 新建 session；
- `title` 取该 session 第一条非 bot 消息的前 40 字；
- `message_count` / `user_count` 在每次写入时更新；
- `/serein 清除` 或 API `DELETE /history` 会同时删除 messages 和 sessions；
- TTL 清理会删除过期 session。

配置：

```dotenv
SESSION_IDLE_MINUTES=30
HISTORY_LIMIT=100
HISTORY_TTL_DAYS=7
```

## API

```bash
# 某群最近 session
curl http://127.0.0.1:8790/api/v1/groups/g1/sessions \
  -H 'Authorization: Bearer local'

# 所有 session
curl http://127.0.0.1:8790/api/v1/sessions \
  -H 'Authorization: Bearer local'

# 某个 session 的详情和消息
curl http://127.0.0.1:8790/api/v1/sessions/<session_id> \
  -H 'Authorization: Bearer local'
```

`POST /api/v1/messages` 的响应也会带：

```json
{"session_id":"api:g1:7f3a..."}
```

## 直接查 SQL

```bash
sqlite3 data/serein.db \
  "select session_id, group_id, datetime(last_active_at,'unixepoch','localtime'),
          message_count, user_count, title
   from sessions order by last_active_at desc limit 20;"
```

```bash
sqlite3 data/serein.db \
  "select nickname, content, datetime(ts,'unixepoch','localtime')
   from messages where session_id='api:g1:...' order by ts;"
```
