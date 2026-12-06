"""Optional local health/status HTTP server and read-only web dashboard."""

from __future__ import annotations

import asyncio
import hmac
from pathlib import Path
from typing import Any

from .config import Settings
from .utils import get_logger

log = get_logger("status")


DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Serein AI · 群聊查看</title>
<style>
  :root { color-scheme: dark; --bg:#10131a; --panel:#181d27; --line:#2a3140; --text:#e6e9ef; --muted:#8b93a7; --accent:#7aa2ff; }
  * { box-sizing: border-box; }
  body { margin:0; font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; background:var(--bg); color:var(--text); }
  header { display:flex; align-items:center; gap:14px; padding:14px 20px; border-bottom:1px solid var(--line); background:#141923; position:sticky; top:0; z-index:2; }
  header h1 { font-size:17px; margin:0; letter-spacing:.3px; }
  #summary { color:var(--muted); font-size:12px; flex:1; }
  button { border:1px solid var(--line); background:#222a38; color:var(--text); border-radius:7px; padding:7px 11px; cursor:pointer; }
  button:hover { border-color:var(--accent); }
  main { display:grid; grid-template-columns:280px minmax(0,1fr); min-height:calc(100vh - 58px); }
  aside { border-right:1px solid var(--line); padding:12px; overflow:auto; }
  .group { padding:10px; border:1px solid transparent; border-radius:8px; cursor:pointer; margin-bottom:5px; }
  .group:hover { background:var(--panel); }
  .group.active { background:#1d2739; border-color:#355086; }
  .group .name { font-weight:600; font-size:13px; }
  .group .meta { color:var(--muted); font-size:11px; margin-top:2px; }
  section { padding:18px 22px; min-width:0; }
  h2 { font-size:16px; margin:0 0 12px; }
  h3 { font-size:13px; color:var(--muted); margin:22px 0 8px; font-weight:600; }
  #messages { display:flex; flex-direction:column; gap:9px; max-width:980px; }
  .msg { padding:9px 11px; border:1px solid var(--line); border-radius:8px; background:var(--panel); }
  .msg .who { color:var(--accent); font-size:12px; margin-bottom:2px; }
  .msg .time { color:var(--muted); font-size:11px; margin-left:8px; }
  .msg .body { white-space:pre-wrap; overflow-wrap:anywhere; }
  .msg.bot { border-color:#2f3c52; }
  #media { display:flex; flex-wrap:wrap; gap:9px; }
  #media img { width:96px; height:96px; object-fit:cover; border-radius:8px; border:1px solid var(--line); background:#0b0e14; }
  #empty { color:var(--muted); padding:24px 0; }
  @media (max-width:760px) { main { grid-template-columns:1fr; } aside { border-right:0; border-bottom:1px solid var(--line); max-height:35vh; } section { padding:14px; } }
</style>
</head>
<body>
<header>
  <h1>Serein AI · 群聊查看</h1>
  <span id="summary">加载中…</span>
  <button id="refresh">刷新</button>
</header>
<main>
  <aside><div id="groups"><div id="empty">加载群列表…</div></div></aside>
  <section>
    <h2 id="title">选择一个群</h2>
    <div id="messages"><div id="empty">左侧选择一个群查看最近消息。</div></div>
    <h3>本群表情包</h3>
    <div id="media"></div>
  </section>
</main>
<script>
const TOKEN_KEY = "serein-status-token";
let currentGroup = null;
let currentTitle = "";

function getToken() { return localStorage.getItem(TOKEN_KEY) || ""; }
function setToken(value) { localStorage.setItem(TOKEN_KEY, value || ""); }

async function api(path, retry = true) {
  const headers = {};
  const token = getToken();
  if (token) headers.Authorization = "Bearer " + token;
  const response = await fetch(path, { headers });
  if (response.status === 401 && retry) {
    const value = prompt("这个页面需要 STATUS_TOKEN：");
    if (value) { setToken(value.trim()); return api(path, false); }
  }
  if (!response.ok) throw new Error("HTTP " + response.status);
  return response.json();
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function timeText(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false });
}
function mediaUrl(id) {
  const token = getToken();
  return "/media/" + encodeURIComponent(id) + (token ? "?token=" + encodeURIComponent(token) : "");
}

async function loadOverview() {
  try {
    const data = await api("/api/overview");
    const config = data.config || {};
    const adapter = data.adapter || {};
    const llm = data.llm || {};
    document.getElementById("summary").textContent =
      "适配器 " + (adapter.adapter || config.adapter || "-") +
      " · 模型 " + (llm.model || config.model || "-") +
      " · " + (adapter.connected === false ? "离线" : "在线");
    const groups = data.groups || [];
    const box = document.getElementById("groups");
    if (!groups.length) {
      box.innerHTML = '<div id="empty">还没有群记录。</div>';
      return;
    }
    box.innerHTML = groups.map((g) => `
      <div class="group ${currentGroup === g.group_id ? "active" : ""}" data-id="${esc(g.group_id)}">
        <div class="name">${esc(g.group_id.slice(-8))}</div>
        <div class="meta">${esc(g.platform)} · ${g.message_count || 0} 条 · ${g.last_message_at ? timeText(g.last_message_at) : "暂无消息"}</div>
      </div>`).join("");
    box.querySelectorAll(".group").forEach((el) => {
      el.addEventListener("click", () => loadGroup(el.dataset.id));
    });
  } catch (err) {
    document.getElementById("summary").textContent = "加载失败：" + err.message;
  }
}

async function loadGroup(groupId) {
  currentGroup = groupId;
  currentTitle = groupId.slice(-8);
  document.getElementById("title").textContent = "群 " + currentTitle;
  document.querySelectorAll(".group").forEach((el) => el.classList.toggle("active", el.dataset.id === groupId));
  const messages = document.getElementById("messages");
  messages.innerHTML = '<div id="empty">加载中…</div>';
  try {
    const data = await api("/api/groups/" + encodeURIComponent(groupId) + "/messages?limit=100");
    const items = data.messages || [];
    if (!items.length) {
      messages.innerHTML = '<div id="empty">这个群还没有消息。</div>';
    } else {
      messages.innerHTML = items.map((m) => `
        <div class="msg ${m.is_bot ? "bot" : ""}">
          <div><span class="who">${esc(m.nickname || "群友")}${m.is_bot ? "（机器人）" : ""}</span><span class="time">${timeText(m.ts)}</span></div>
          <div class="body">${esc(m.content)}</div>
        </div>`).join("");
      messages.scrollTop = messages.scrollHeight;
    }
    await loadMedia(groupId);
  } catch (err) {
    messages.innerHTML = '<div id="empty">加载失败：' + esc(err.message) + '</div>';
  }
}

async function loadMedia(groupId) {
  const box = document.getElementById("media");
  box.innerHTML = "";
  try {
    const data = await api("/api/groups/" + encodeURIComponent(groupId) + "/media?limit=60");
    const items = data.media || [];
    box.innerHTML = items.map((m) => `<a href="${mediaUrl(m.id)}" target="_blank" rel="noreferrer"><img src="${mediaUrl(m.id)}" alt="${esc(m.kind)}" loading="lazy"></a>`).join("");
  } catch (err) {
    box.innerHTML = '<span id="empty">表情包加载失败</span>';
  }
}

document.getElementById("refresh").addEventListener("click", () => {
  loadOverview();
  if (currentGroup) loadGroup(currentGroup);
});
loadOverview();
setInterval(loadOverview, 5000);
</script>
</body>
</html>
"""


def create_status_app(engine, settings: Settings):
    from fastapi import Depends, FastAPI, Header, HTTPException, Query
    from fastapi.responses import FileResponse, HTMLResponse

    app = FastAPI(title="Serein AI", version="0.3.0", docs_url=None, redoc_url=None)
    store = getattr(engine, "store", None)

    def require_token(
        authorization: str | None = Header(default=None),
        token: str | None = Query(default=None),
    ) -> None:
        expected = settings.status_token
        if not expected:
            return
        supplied = token or ""
        if authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        if not supplied or not hmac.compare_digest(supplied, expected):
            raise HTTPException(status_code=401, detail="invalid status token")

    @app.get("/", response_class=HTMLResponse)
    async def dashboard() -> str:
        return DASHBOARD_HTML

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        adapter = engine.adapter.stats()
        status = engine.status()
        llm = engine.llm.stats()
        server = llm.get("server") or {}
        return {
            "ok": True,
            "adapter": adapter.get("adapter"),
            "connected": adapter.get("connected", True),
            "backend": llm.get("backend"),
            "model": llm.get("model"),
            "server_running": server.get("running"),
            "maintenance": status.get("maintenance", {}),
        }

    @app.get("/status")
    async def status() -> dict[str, Any]:
        data = engine.status()
        data["config"] = settings.summary()
        return data

    @app.get("/metrics")
    async def metrics() -> dict[str, Any]:
        return {
            "stats": engine.stats,
            "llm": engine.llm.stats(),
            "adapter": engine.adapter.stats(),
        }

    @app.get("/api/overview", dependencies=[Depends(require_token)])
    async def overview() -> dict[str, Any]:
        data = engine.status()
        groups: list[dict[str, Any]] = []
        if store is not None:
            for group in await store.list_groups():
                groups.append(
                    {
                        "group_id": group.group_id,
                        "platform": group.platform,
                        "message_count": group.message_count,
                        "last_message_at": group.last_message_at,
                        "history_enabled": group.history_enabled,
                    }
                )
        return {
            "status": data,
            "config": settings.summary(),
            "adapter": engine.adapter.stats(),
            "llm": engine.llm.stats(),
            "groups": groups,
        }

    @app.get("/api/groups/{group_id}/messages", dependencies=[Depends(require_token)])
    async def group_messages(
        group_id: str, limit: int = Query(default=100, ge=1, le=200)
    ) -> dict[str, Any]:
        if store is None:
            return {"messages": []}
        rows = await store.recent_messages(group_id, limit=limit)
        return {
            "messages": [
                {
                    "id": row.id,
                    "message_id": row.message_id,
                    "nickname": row.nickname,
                    "content": row.content,
                    "ts": row.timestamp,
                    "is_bot": row.is_bot,
                    "role": row.role,
                }
                for row in rows
            ]
        }

    @app.get("/api/groups/{group_id}/media", dependencies=[Depends(require_token)])
    async def group_media(
        group_id: str, limit: int = Query(default=60, ge=1, le=200)
    ) -> dict[str, Any]:
        if store is None:
            return {"media": []}
        rows = await store.list_media(group_id, limit=limit)
        return {
            "media": [
                {
                    "id": row.id,
                    "nickname": row.nickname,
                    "kind": row.kind,
                    "content_type": row.content_type,
                    "ts": row.timestamp,
                }
                for row in rows
            ]
        }

    @app.get("/media/{media_id}", dependencies=[Depends(require_token)])
    async def media_file(media_id: int):
        if store is None:
            raise HTTPException(status_code=404, detail="media not found")
        row = await store.get_media(media_id)
        if row is None:
            raise HTTPException(status_code=404, detail="media not found")
        root = (Path(settings.data_dir).expanduser() / "media").resolve()
        path = Path(row.path).expanduser().resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise HTTPException(status_code=404, detail="media file missing")
        return FileResponse(path, media_type=row.content_type or None)

    return app


class StatusServer:
    def __init__(self, engine, settings: Settings) -> None:
        self.engine = engine
        self.settings = settings
        self._server: Any = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        try:
            import uvicorn
        except Exception:
            log.warning("未安装 uvicorn/fastapi，跳过状态服务")
            return
        app = create_status_app(self.engine, self.settings)
        config = uvicorn.Config(
            app,
            host=self.settings.status_host,
            port=self.settings.status_port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve(), name="status-server")
        log.info(
            "状态服务 / 网页查看: http://%s:%d/",
            self.settings.status_host,
            self.settings.status_port,
        )

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
