# Poetry Agent

个人 AI 唐诗学习智能体：通过飞书自建应用机器人每天 08:00（默认 `Asia/Singapore`）推送清·蘅塘退士通行本《唐诗三百首》（全本 320 首），并提供 AI 讲解、连续问答、四种背诵测试、学习统计与间隔复习。

> 当前进度：**阶段一至阶段九完整能力及自定义学习计划均已就绪**，完整实施方案见 [PROJECT_PLAN.md](./PROJECT_PLAN.md)，**面向 Java 开发者的源码与架构逐行精讲见 [docs/README.md](./docs/README.md)**。

---

## 目录结构

```text
poetry-agent/
├── app/
│   ├── main.py              # FastAPI 入口、飞书长连接与 APScheduler 生命周期
│   ├── core/                # 配置、常量、日志脱敏、统一异常处理
│   ├── api/                 # health / poems / learning / chat / admin 接口
│   ├── models/              # 11 张 SQLAlchemy ORM 表（含 quiz_session / weekly_report_record / review_state / user_study_plan）
│   ├── schemas/             # Pydantic 请求与响应校验结构
│   ├── repositories/        # 数据访问层（按 user_id 隔离、事件与推送幂等）
│   ├── services/            # 诗词、学习统计、对话、推送、背诵复习、周报与 TTS 服务
│   ├── agent/               # 单 Agent（PoetryAgent）、混合意图路由、上下文与多篇目工具
│   ├── integrations/        # DeepSeek（Chat + TTS）与飞书 SDK 客户端（文本/卡片/语音）/长连接
│   ├── scheduler/           # APScheduler 单实例文件锁调度与启动补偿
│   └── database/            # SQLite（WAL + 外键）连接与建表脚本
├── data/
│   └── poems.json           # 《唐诗三百首》通行本完整 320 首源数据
├── scripts/
│   ├── import_poems.py      # 批量导入/更新诗词数据
│   ├── export_poems_review.py # 按序号/可信度导出知识库 Markdown 抽检清单
│   ├── test_feishu.py       # 飞书主动发消息测试
│   ├── backup_db.py         # SQLite 在线热备（sqlite3.backup）与校验/恢复
│   └── health_check.py      # 健康检查与 .env 权限安全审计
├── deploy/
│   ├── docker/entrypoint.sh # 容器启动入口（自动建表、导诗、单进程启动）
│   ├── systemd/             # Linux systemd 服务与定时热备单元
│   └── logrotate/           # 日志轮转配置
├── Dockerfile
├── docker-compose.yml
├── .dockerignore
├── tests/                   # pytest 自动化测试套件
├── AGENTS.md
├── PROJECT_PLAN.md
├── .env.example
├── requirements.txt
└── pyproject.toml
```

---

## 本地运行（Mac 开发测试）

```bash
# 1. 创建 Python 3.11 虚拟环境并安装依赖
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. 配置环境变量并收口权限
cp .env.example .env
chmod 600 .env
# 编辑 .env 填入 DEEPSEEK_API_KEY、DEEPSEEK_MODEL、FEISHU_APP_ID、FEISHU_APP_SECRET、ADMIN_API_TOKEN

# 3. 初始化数据库并导入 320 首《唐诗三百首》
python -m app.database.init_db
python scripts/import_poems.py

# 4. 启动服务（必须单 worker，避免定时任务与长连接重复启动）
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1

# 5. 运行全套测试
pytest
```

---

## 飞书常用命令

- **日常学习与问答**：
  - `今日学习`：查看当天主线学习诗词完整资料
  - `解释第二句` / `这里的“疑”是什么意思？` / `介绍作者` / `赏析这首诗`：围绕当前诗词连续问答
  - `切换到《诗名》`：切换当前对话学习诗词（不影响主线推送顺序）
  - `李白专题` / `边塞诗专题` / `对比《静夜思》和《望月怀远》`：基于知识库多篇目联合检索与对比
  - `朗读这首诗` / `男声朗读` / `女声朗读` / `朗读《诗名》`：生成普通话朗读语音（`opus` 语音气泡）
- **背诵测试与复习**：
  - `考考我`（或 `考考我 填空/接龙/默写/诗意`）、`今日背诵`：四种背诵测试与 SM-2 动态复习安排
  - `提示一下`、`换一题`、`退出测试`：答题中获取防剧透线索、换题或退出
  - `复习列表`：查看待复习与已到期诗词（含动态复习状态）
- **进度、计划与推送设置**：
  - `我的进度`、`我的学习计划`、`学习周报`：查看打卡天数、剩余预计天数与本周报告
  - `跳过这首`（标记当前诗已掌握并推进一步）、`跳过 N 首`、`跳到第 N 首`、`从《诗名》开始`、`再来一首`：主动推进主线学习进度
  - `设置每天推送 N 首`（支持 `1～5` 首）、`设置推送时间 HH:MM`、`设置时区 <IANA时区>`、`暂停推送`、`恢复推送`、`下一首`（仅预览不推进）、`帮助` / `菜单`

---

## 生产部署教程（Linux 服务器）

> ⚠️ **重要提醒**：**Docker 部署** 与 **systemd 部署** 只需二选一，**千万不要同时运行两套**，也不可以在本机 Mac 和云服务器同时用同一套飞书机器人配置挂着服务（否则两个进程会抢长连接或导致重复推送）。

### 第 0 步：把项目放到服务器并配置 `.env`（两种方式通用）

登录你的 Linux 服务器，创建目录 `/opt/poetry-agent` 并上传/克隆项目代码：

```bash
sudo mkdir -p /opt/poetry-agent
sudo chown -R $USER:$USER /opt/poetry-agent
cd /opt/poetry-agent
# 把本机代码上传或 git clone 到 /opt/poetry-agent
```

准备生产环境变量文件 `.env`：

```bash
cp .env.example .env
chmod 600 .env
nano .env   # 或 vim .env
```

按下面清单逐项确认（不要留空）：

```dotenv
APP_NAME=poetry-agent
APP_ENV=prod
APP_DEBUG=false
APP_TIMEZONE=Asia/Singapore

DATABASE_URL=sqlite:///./data/poetry_agent.db
ADMIN_API_TOKEN=换成你自己设定的强随机密码

DEEPSEEK_API_KEY=你的DeepSeek密钥
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat   # 或你账户实际使用的模型名

FEISHU_APP_ID=你的cli_开头AppID
FEISHU_APP_SECRET=你的AppSecret

DAILY_PUSH_TIME=08:00
DAILY_PUSH_ENABLED=true
```

---

### 方式 A：Docker Compose 部署（推荐，最省心）

前提：服务器已安装 Docker 和 Docker Compose（`docker compose version` 有输出）。

#### 1. 确认持久化数据目录（重点看清已有文件）
- 仓库源码中**已经自带** `data/poems.json`（320 首《唐诗三百首》源数据）和 `logs/`，**保留即可，不要删除**；运行时生成的 `poetry_agent.db`、日志与备份文件不在 Git 中。
- 下面 `mkdir -p` 命令只会补建缺失的目录（主要是 `backups/`），**不会覆盖或清空已有的 `data/poems.json`**：
  - **全新部署**：直接运行下面命令后进入第 2 步，容器启动会自动在 `data/` 下建库并导入 320 首诗。
  - **迁移本机进度**：把本地 Mac 上停服后的 `data/poetry_agent.db` 上传放到服务器 `data/` 目录即可。

```bash
cd /opt/poetry-agent
mkdir -p data logs backups
```

#### 2. 构建并后台启动容器

```bash
docker compose up -d --build
```

#### 3. 查看日志确认启动成功

```bash
docker compose logs -f --tail=100
```

看到以下 3 组关键日志就说明全部就绪（按 `Ctrl + C` 退出日志查看，容器会在后台继续运行）：
1. `Database initialized successfully (sqlite)` 与 `Import succeeded: total=320 ...`（第 2 次重启会自动跳过已导入的 320 首）
2. `DailyPushScheduler started (timezone=Asia/Singapore, daily_push_enabled=True)`
3. `[Lark] ... connected to wss://msg-frontier.feishu.cn/ws/v2...`

#### 4. 验证健康检查与测试推诗

```bash
# 1) 健康检查（应返回 status: ok）
curl -s http://127.0.0.1:8000/api/v1/health

# 2) 容器健康状态检查（30s 后应显示 healthy）
docker compose ps

# 3) 离线安全与权限检查（在宿主机检查 .env 权限是否为 0600）
ls -l .env   # 应显示 -rw-------

# 4) 可选：测试发一张卡片到你的飞书（把 TOKEN 和 open_id 换成你自己的）
curl -X POST http://127.0.0.1:8000/api/v1/admin/push/test \
  -H "Authorization: Bearer 你的ADMIN_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"feishu_open_id": "你的open_id", "sequence_no": 1}'
```

#### 5. 配置每日自动热备（宿主机 crontab）

```bash
crontab -e
```

在末尾加入一行（每天凌晨 03:00 调用容器内的 `backup_db.py` 做 WAL 在线热备并保留最近 14 份）：

```cron
0 3 * * * cd /opt/poetry-agent && docker compose exec -T poetry-agent python scripts/backup_db.py --output-dir /app/backups --keep-count 14 >> /opt/poetry-agent/logs/backup.log 2>&1
```

#### Docker 常用运维命令

- **立即手动备份一次**：`docker compose exec -T poetry-agent python scripts/backup_db.py --output-dir /app/backups`
- **更新代码后重启**：`docker compose up -d --build`
- **停止/重启服务**：`docker compose restart` / `docker compose down`
- **从备份恢复数据库**（先停服务再恢复）：
  ```bash
  docker compose down
  # 查看 backups/ 下的文件名，例如 poetry_agent_20261226_030000.db
  docker compose run --rm --entrypoint python poetry-agent scripts/backup_db.py --restore /app/backups/你的备份文件名.db
  docker compose up -d
  ```

---

### 方式 B：Linux 原生 `systemd` 部署（不用 Docker 时使用）

适合 Ubuntu / Debian / CentOS 等系统，需具备 Python 3.11 环境。

#### 1. 创建专用运行用户并授权目录

```bash
sudo useradd -r -s /usr/sbin/nologin poetry || true
sudo chown -R poetry:poetry /opt/poetry-agent
sudo chmod 600 /opt/poetry-agent/.env
```

#### 2. 创建虚拟环境、安装依赖并初始化数据库

```bash
sudo -u poetry bash -c '
  cd /opt/poetry-agent
  python3.11 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
  .venv/bin/python -m app.database.init_db
  .venv/bin/python scripts/import_poems.py
'
```

#### 3. 先手动试跑一次确认无报错

```bash
sudo -u poetry bash -c 'cd /opt/poetry-agent && .venv/bin/python scripts/health_check.py --security-audit-only'
```

#### 4. 安装 `systemd` 服务、定时备份与日志轮转

```bash
cd /opt/poetry-agent
sudo cp deploy/systemd/poetry-agent.service /etc/systemd/system/
sudo cp deploy/systemd/poetry-agent-backup.service /etc/systemd/system/
sudo cp deploy/systemd/poetry-agent-backup.timer /etc/systemd/system/
sudo cp deploy/logrotate/poetry-agent /etc/logrotate.d/poetry-agent

sudo systemctl daemon-reload
sudo systemctl enable --now poetry-agent.service
sudo systemctl enable --now poetry-agent-backup.timer
```

#### 5. 验证服务状态与日志

```bash
sudo systemctl status poetry-agent.service
sudo journalctl -u poetry-agent -f
curl -s http://127.0.0.1:8000/api/v1/health
```

---

## 常见问题（FAQ）

1. **为什么只绑定 `127.0.0.1:8000`，不绑定 `0.0.0.0:8000`？**  
   飞书机器人使用**长连接主动连出**，不需要服务器对公网开放 8000 端口！绑定 `127.0.0.1` 可以防止把 `/docs`、`/api/v1/admin/*` 和个人学习记录暴露到公网。如果需要在自己电脑浏览器看服务器上的 `/docs`，用 SSH 隧道即可：
   ```bash
   ssh -L 8000:127.0.0.1:8000 你的用户名@你的服务器IP
   ```
   然后本机浏览器直接访问 `http://127.0.0.1:8000/docs`。
2. **要把本地 Mac 的学习记录迁到服务器怎么办？**  
   先停掉本地服务，再把本地的 `data/poetry_agent.db`（建议先用 `python scripts/backup_db.py` 备份出一份干净的单文件 `.db`）上传覆盖到服务器的 `/opt/poetry-agent/data/poetry_agent.db` 后再启动服务器服务即可。
3. **为什么必须保持 `--workers 1`？**  
   APScheduler 定时推送和飞书长连接都运行在应用进程生命周期内，多个 worker 会重复拉起调度器或抢占长连接事件。
