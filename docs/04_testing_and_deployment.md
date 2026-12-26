# 第 4 篇：pytest 测试体系、Docker 容器化与 Linux systemd 生产部署详解

本篇对照 JUnit 5 / Mockito 与运维实践，逐一拆解 `tests/` 自动化测试设计、Docker 编排文件、`systemd` 服务单元以及 SQLite 在线热备与监控脚本。

---

## 一、`pytest` 测试体系（`tests/`）

### 1. 测试隔离的核心机制（[tests/conftest.py](../tests/conftest.py)）
在 Spring Boot 里我们常用 `@SpringBootTest` + `@MockBean` + H2 内存库；在 `pytest` 中，`conftest.py` 相当于全局共享的 `@BeforeEach` / TestContext：

| Fixture / 工具 | Java JUnit / Spring 等价物 | 在本项目中的作用 |
| :--- | :--- | :--- |
| `@pytest.fixture` `tmp_path` | JUnit 5 `@TempDir Path` | 为每个测试函数自动分配独立临时目录，测试结束自动清理 |
| `db_session` | 测试用 `EntityManager` + 独立 H2 库 | 每个测试新建独立 SQLite 文件库并建表，绝对不污染开发库 `data/poetry_agent.db` |
| `test_settings` | `@TestPropertySource` | 传 `_env_file=None` 屏蔽真实 `.env`，关闭 `feishu_bot_enabled` 与 `scheduler_enabled` |
| `app.dependency_overrides[...]` | Spring `@MockBean` / `@Primary` | 在 [test_agent.py](../tests/test_agent.py)、[test_delivery.py](../tests/test_delivery.py) 中把 `get_db`、`get_settings`、`get_chat_service`、`get_delivery_service` 替换为 Stub/Fake 实现 |
| `monkeypatch.setattr(...)` | Mockito `mockStatic` / 反射替换 | 临时替换 `check_database_health` 或 `httpx.get` 模拟数据库断连和 HTTP 故障 |
| `FakeLLMClient` / `ScriptedSDKClient` | Mockito `when(...).thenReturn(...)` | 按脚本返回预设模型回答、Tool Call 或 `Timeout` 异常，离线 1 秒跑完所有逻辑校验 |

### 2. 7 个测试文件各自覆盖什么？
- [test_health.py](../tests/test_health.py)：配置校验、日志敏感密钥脱敏、SQLite WAL/外键 PRAGMA、`/api/v1/health` 正常/异常响应、统一 JSON 异常处理。
- [test_poem.py](../tests/test_poem.py)：7 张表创建、全本 `data/poems.json` 批量导入、重复跳过、`--update` 更新、缺字段事务回滚、管理接口 Bearer 鉴权。
- [test_learning.py](../tests/test_learning.py)：多用户进度隔离、预览不改主线顺序、切换诗词不改顺序、`delivery_record` / `processed_event` 唯一约束。
- [test_agent.py](../tests/test_agent.py)：混合路由、DeepSeek 超时映射、5 轮多轮上下文、Tool Calling 循环、历史窗口截断、`/chat/*` 接口。
- [test_feishu.py](../tests/test_feishu.py)：消息切分与 `@` 清理、`event_id` 原子去重、自动建用户、长消息分段、非文本消息提示。
- [test_delivery.py](../tests/test_delivery.py) & [test_scheduler.py](../tests/test_scheduler.py)：Rich 8 模块卡片、同日幂等、失败保留顺序且达上限停试、超时 `UNCERTAIN` 防重发、停机单首补偿、`flock` 单实例锁。
- [test_review_and_quiz.py](../tests/test_review_and_quiz.py)：4 种背诵模式出题判分、`MEANING` 离线兜底、`quiz_session` 跨进程重启接续、`1/3/7/15` 天及答错缩短间隔、`/learning/*` 接口。
- [test_deploy.py](../tests/test_deploy.py)：WAL 在线热备/完整性校验/清理/恢复、`.env` 权限审计、`systemd` 与 `Docker` 配置文件一致性。

---

## 二、Docker 容器化部署逐行解析

### 1. [Dockerfile](../Dockerfile) 核心设计
```dockerfile
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Singapore
```
- `PYTHONDONTWRITEBYTECODE=1`：禁止生成 `.pyc` 缓存文件减小容器体积。
- `PYTHONUNBUFFERED=1`：禁止 Python 缓冲 `stdout`/`stderr`，保证 `docker compose logs` 实时输出日志。
- `ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/`：默认使用阿里云 PyPI 镜像加速国内服务器构建（如需换回官方源，可传 `--build-arg PIP_INDEX_URL=https://pypi.org/simple`）。
- `COPY data/poems.json ./seed/poems.json`：**关键设计**！因为 `docker-compose.yml` 会把宿主机 `./data` 挂载到容器 `/app/data`。如果容器把 `poems.json` 放在 `/app/data` 下，当宿主机 `./data` 是空目录时，挂载会直接遮盖掉镜像里的 `/app/data`。放到 `/app/seed/poems.json` 后，宿主机空目录挂载也能正常导入全本 320 首诗。
- `HEALTHCHECK`：每 30 秒调用 `scripts/health_check.py` 检测服务与 SQLite 状态，容器异常时 `docker compose ps` 会显示 `unhealthy`。

### 2. [deploy/docker/entrypoint.sh](../deploy/docker/entrypoint.sh) 启动脚本
```bash
#!/usr/bin/env bash
set -euo pipefail
```
- `set -euo pipefail`：任何命令失败（`-e`）、未定义变量（`-u`）或管道中间报错（`-o pipefail`）立刻中止，避免带病启动。
- **启动顺序**：先 `python -m app.database.init_db` 建表 → 再 `python scripts/import_poems.py` 增量导诗 → 最后 `exec uvicorn ... --workers 1`。
- **`exec` 的意义**：用 `uvicorn` 替换掉当前的 bash 进程成为容器 **PID 1**。只有这样，执行 `docker compose stop` 时系统发出的 `SIGTERM` 信号才能直接送达 Python/FastAPI 的 `lifespan finally` 块，触发 APScheduler 与飞书长连接优雅停机！

### 3. [docker-compose.yml](../docker-compose.yml) 与 [.dockerignore](../.dockerignore)
- `ports: ["127.0.0.1:8000:8000"]`：只监听宿主机本地回环，防止把 `/docs`、`/api/v1/admin/*` 暴露到公网（飞书长连接主动往外连，无需入站公网端口）。
- `volumes`：把 `data/`（SQLite 库与调度锁）、`logs/`、`backups/` 持久化在宿主机，重建容器零数据丢失。
- `logging`: `json-file` 限制单日志最大 `10m` 最多 `5` 份，防止长期运行写满服务器磁盘。
- `.dockerignore`：排除 `.env`、`.venv/`、`data/*.db*`、`logs/*.log`、`tests/`，既加快构建速度，又防止本地密钥和数据库打进镜像。

---

## 三、Linux `systemd` 原生部署与运维脚本解析

### 1. [deploy/systemd/poetry-agent.service](../deploy/systemd/poetry-agent.service)
- `Type=simple` + `Restart=always` + `RestartSec=5`：服务异常退出 5 秒后自动拉起。
- `WantedBy=multi-user.target`：配置 `systemctl enable` 后服务器重启自动拉起。
- `EnvironmentFile=/opt/poetry-agent/.env`：由 systemd 注入环境变量给进程，无需应用依赖 shell 加载 `.env`。
- **安全加固**：`User=poetry`（非 root 专用低权限用户）、`NoNewPrivileges=true`（禁止提权）、`PrivateTmp=true`（独立临时目录）、`ProtectSystem=strict` + `ReadWritePaths=...`（除 `data/`、`logs/`、`backups/` 外文件系统全只读）。

### 2. 定时备份与日志轮转
- [poetry-agent-backup.timer](../deploy/systemd/poetry-agent-backup.timer) + [poetry-agent-backup.service](../deploy/systemd/poetry-agent-backup.service)：每天 `03:00` 触发一次 `oneshot` 备份任务；`Persistent=true` 表示如果 03:00 恰好关机，开机后会补跑一次备份。
- [deploy/logrotate/poetry-agent](../deploy/logrotate/poetry-agent)：使用 `copytruncate` 模式每天轮转日志（适合 Python 进程持续持有文件句柄的场景，无需重启应用即可安全归档旧日志）。

### 3. WAL 安全在线热备（[scripts/backup_db.py](../scripts/backup_db.py)）
- **为什么不能直接用 `cp data/poetry_agent.db backups/` 备份？**
  在 WAL 模式下，最新提交的数据可能还在 `poetry_agent.db-wal` 临时日志里，还没刷回主 `.db` 文件。直接 `cp` 单个 `.db` 文件在并发写入时极易损坏或丢失最近几分钟的数据！
- **本项目方案**：使用 SQLite 官方 C-API 封装 `src_conn.backup(dst_conn)`，在不停服、不断开飞书和定时任务的情况下，原子地把主库与 WAL 日志一致快照写入备份文件，紧接着跑 `PRAGMA integrity_check` 校验返回 `"ok"`，并按 `--keep-count 14` 自动清理过期旧备份。

### 4. 健康检查与权限审计（[scripts/health_check.py](../scripts/health_check.py)）
- `check_http_health`：请求 `/api/v1/health` 校验服务状态与 SQLite 连通性。
- `check_env_permissions`：通过位掩码 `stat.S_IMODE(st_mode) & (stat.S_IRWXG | stat.S_IRWXO)` 检查 `.env` 是否对同组（group）或其他用户（others）开放了任何读写执行权限（必须为 `0o600` 或更严），防止同机其他账号偷看 DeepSeek / 飞书密钥。
