# WOC Executor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现独立的 `woc-executor`：接收发送任务，串行驱动微信实例完成“搜索 → 验证标题 → 发送文本/≤1MB 图片 → 复核”，失败转人工，绝不重复发送。

**Architecture:** Python 3.12 / FastAPI / SQLite WAL / RapidOCR / httpx。executor 不持有 docker.sock，通过 Plan 1 的 Agent token 调用面板原语；每实例一条串行队列 + 租约；固定 1360×768；文本与 ≤1MB 剪贴板图片。

**Tech Stack:** Python 3.12、FastAPI、uvicorn、pydantic、sqlite3（WAL）、httpx、RapidOCR（验证过）、pytest。

**Spec:** 本对话 2026-12-12 P0.5 修订方案 + Plan 1（`docs/superpowers/plans/2026-12-12-woc-agent-primitives.md`）。

## Global Constraints

- 任务幂等键唯一；SENDING 前写 `send_attempted=1`；SENDING 后失败/崩溃一律 `manual`，不重试。
- 每实例严格串行；租约 60s、15s 心跳；崩溃恢复：未发送 → pending，已发送 → manual。
- 搜索只认 `联系人` / `功能` 分区，精确匹配；拒绝 `搜索网络结果`；标题 OCR ≥0.95 且规范化相等。
- 不允许按 Escape/Alt+F4/Ctrl+Q；模态守卫发现“退出登录”只能点“取消”并转人工。
- viewer > 0 时暂停；固定分辨率 1360×768；执行中分辨率变化 → 中止发送。
- 只支持 text 与 ≤1MB image（png/jpeg）；文件选择器不做。
- 回调 HMAC + 重试 + DLQ + 拉模式兜底。
- 不提交、不推送，除非用户明确要求。

---

### Task 1: Executor 骨架、SQLite 任务表、租约

**Files:**
- Create: `executor/requirements.txt`
- Create: `executor/app/__init__.py`
- Create: `executor/app/config.py`
- Create: `executor/app/db.py`
- Create: `executor/app/schemas.py`
- Create: `executor/app/store.py`
- Create: `executor/app/api.py`
- Create: `executor/app/main.py`
- Create: `executor/tests/conftest.py`
- Create: `executor/tests/test_store.py`
- Create: `executor/tests/test_api.py`

**Interfaces:**
- `TaskStore.create_task(req) -> Task`（幂等冲突抛 `DuplicateTask`，含已有 id）
- `TaskStore.get_task(id) -> Task | None`
- `TaskStore.list_tasks(state=None, account=None, limit=50) -> list[Task]`
- `TaskStore.cancel_task(id) -> Task`（仅 pending；否则 `Conflict`）
- `TaskStore.lease_next(worker_id, lease_seconds=60, now=None) -> Task | None`（原子）
- `TaskStore.heartbeat(task_id, worker_id, lease_seconds=60) -> bool`
- `TaskStore.mark_sending(task_id, worker_id) -> bool`（写前日志）
- `TaskStore.transition(task_id, worker_id, state, last_step, fail_reason=None) -> bool`
- `TaskStore.expire_leases(now=None) -> int`（未发送回 pending，已发送转 manual）

**Schema（核心）:**

```sql
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  idempotency_key TEXT NOT NULL,
  account TEXT NOT NULL,
  contact TEXT NOT NULL,
  contact_norm TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('text','image')),
  payload TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('pending','running','sent','failed','manual','cancelled')),
  dry_run INTEGER NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0,
  lease_until INTEGER,
  worker_id TEXT,
  last_step TEXT,
  fail_reason TEXT,
  send_attempted INTEGER NOT NULL DEFAULT 0,
  callback_url TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  UNIQUE(account, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state, created_at);
CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL,
  step TEXT NOT NULL,
  level TEXT NOT NULL CHECK(level IN ('info','warn','error')),
  detail TEXT,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON task_events(task_id, created_at);
```

- [ ] **Step 1: Write failing store tests**

`test_store.py` 覆盖：创建/读取/重复幂等键、取消仅 pending、租约两连接只发一次、心跳续租、租约过期未发送回 pending、已发送转 manual、mark_sending 写前日志。

- [ ] **Step 2: Run tests to verify fail**

`cd executor && python -m pytest tests/test_store.py -q` → FAIL (module not found)

- [ ] **Step 3: Implement config/db/store**

- `config.py`：`WOC_EXECUTOR_DB`（默认 `data/executor/tasks.db`）、`WOC_EXECUTOR_TOKEN`、`WOC_WORKER_ID`、租约/重试常量。
- `db.py`：`connect()` 开 WAL、`synchronous=NORMAL`、`busy_timeout=5000`；`init_db()` 建表。
- `store.py`：上述接口；租约用 `BEGIN IMMEDIATE`；`mark_sending` 只允许 running/owner；`expire_leases` 按 `send_attempted` 分流。

- [ ] **Step 4: Run store tests**

Expected: PASS

- [ ] **Step 5: Write failing API tests**

`test_api.py`：无 token 401；`POST /tasks` 202；重复幂等键 409；`GET /tasks/{id}`；`POST /tasks/{id}/cancel` 仅 pending；`GET /tasks?state=`。

- [ ] **Step 6: Implement schemas/api/main**

- Pydantic `TaskCreate`：`account`（10 位 hex）、`contact` 1..64、`kind` text/image、`payload` 校验（text 1..8000 / image base64 ≤1MB + mime）、`idempotencyKey` 1..128、`dryRun`、`callbackUrl`。
- `api.py`：Bearer `WOC_EXECUTOR_TOKEN`；`POST /tasks` 202/409；`GET /tasks/{id}`；`GET /tasks`；`POST /tasks/{id}/cancel`；`GET /health`。
- `main.py`：FastAPI app、启动 `init_db()`。

- [ ] **Step 7: Run all tests + syntax**

`pytest -q` → PASS；`python -m compileall app`。

- [ ] **Step 8: Checkpoint**

不提交；记录测试输出。

---

### Task 2: Panel 客户端 + preflight + OCR + 分区匹配

**Files:** `executor/app/panel.py`、`executor/app/ocr.py`、`executor/app/matcher.py`、tests。

- Panel 客户端：health/window/screen/pointer/paste-text/paste-image/key/resolution；Bearer agent token；超时/重试；`ensure_viewer_zero()`；`pin_resolution(1360,768)`。
- OCR：RapidOCR 封装；标题条/搜索结果两区域；置信度；规范化（全半角、空格、别名）。
- 匹配：解析 `联系人`/`功能` 分区；精确匹配；拒绝 `搜索网络结果`；0/多条 → manual。
- 测试：用已验证的截图 fixture（`data/probe/03-search-target.png` 等）做标题/分区断言；网络调用用 httpx mock。

### Task 3: 文本发送状态机 + 模态守卫 + dry-run

**Files:** `executor/app/runner.py`、`executor/app/modal.py`、tests。

- 状态：`IDLE → OPENING → SEARCHING → PICKING → VERIFIED → SENDING → SENT/MANUAL`。
- 步骤：viewer=0 → pin 1360×768 → Ctrl+F → 清除 → 粘贴联系人 → 等稳定 → OCR 分区 → 点结果 → OCR 标题 → 聚焦输入 → paste-text → 100–300ms → Enter → 截图复核。
- `modal.py`：检测“退出登录/发送收藏/文件对话框”；只点“取消”/点击空白；转 manual。
- 写前：`mark_sending` 后才能按 Enter；dryRun 只到 VERIFIED。
- 测试：mock panel 的调用序列；断言写前顺序、无 Escape、标题不一致不发送、dryRun 不 Enter。

### Task 4: ≤1MB 图片发送

- 校验 mime/大小；`paste-image`；截图区域指纹复核；失败 manual。

### Task 5: 回调 + HMAC + DLQ + 手动解决

- 终态回调；HMAC-SHA256；1m/5m/30m/2h/6h 重试；DLQ；`POST /tasks/{id}/resolve`。

### Task 6: 部署与验收

- `executor/Dockerfile`（python:3.12-slim + OCR 依赖）、compose profile `executor`、volume、healthcheck。
- 验收：P1 dryRun 3 天；P2 文本 50 条；P3 图片 20 条；7 天 soak。
