# Poetry Agent

个人 AI 唐诗学习智能体：通过飞书自建应用机器人每天 08:00（默认 `Asia/Singapore`）推送清·蘅塘退士通行本《唐诗三百首》，并提供 AI 讲解、连续问答、四种背诵测试、学习统计与间隔复习。

> 当前进度：**阶段一至阶段七完整 MVP 已就绪**，完整实施方案见 [PROJECT_PLAN.md](./PROJECT_PLAN.md)。

## 目录结构

```text
poetry-agent/
├── app/
│   ├── main.py              # FastAPI 入口、飞书长连接与 APScheduler 生命周期
│   ├── core/                # 配置、常量、日志脱敏、统一异常处理
│   ├── api/                 # health / poems / learning / chat / admin 接口
│   ├── models/              # 8 张 SQLAlchemy ORM 表（含 quiz_session）
│   ├── schemas/             # Pydantic 请求与响应校验结构
│   ├── repositories/        # 数据访问层（按 user_id 隔离、事件与推送幂等）
│   ├── services/            # 诗词、学习统计、对话、推送、背诵与复习服务
│   ├── agent/               # 单 Agent（PoetryAgent）、混合意图路由、上下文与工具
│   ├── integrations/        # DeepSeek（OpenAI 兼容）与飞书 SDK 客户端/长连接
│   ├── scheduler/           # APScheduler 单实例文件锁调度与启动补偿
│   └── database/            # SQLite（WAL + 外键）连接与建表脚本
├── data/
│   └── poems.json           # 《唐诗三百首》通行本完整 320 首源数据
├── scripts/
│   ├── import_poems.py      # 批量导入/更新诗词数据
│   ├── test_feishu.py       # 飞书主动发消息测试
│   ├── backup_db.py         # SQLite 在线热备（sqlite3.backup）与校验/恢复
│   └── health_check.py      # 健康检查与 .env 权限安全审计
├── deploy/
│   ├── systemd/             # poetry-agent 服务与定时热备单元
│   └── logrotate/           # 日志轮转配置
├── tests/                   # pytest 自动化测试套件
├── AGENTS.md
├── PROJECT_PLAN.md
├── .env.example
├── requirements.txt
└── pyproject.toml
```

## 本地运行（Mac）

```bash
# 1. 创建 Python 3.11 虚拟环境并安装依赖
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. 配置环境变量并收口权限
cp .env.example .env
chmod 600 .env

# 3. 初始化数据库并导入 320 首《唐诗三百首》
python -m app.database.init_db
python scripts/import_poems.py

# 4. 启动服务（务必单 worker 运行，避免定时任务与长连接重复启动）
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1

# 5. 运行全套测试
pytest
```

## 飞书常用命令

- `今日学习`：查看当天主线学习诗词完整资料
- `解释第二句` / `这里的“疑”是什么意思？` / `介绍作者` / `赏析这首诗`：围绕当前诗词连续问答
- `切换到《诗名》`：切换当前对话学习诗词（不影响主线推送顺序）
- `考考我`（或 `考考我 填空/接龙/默写/诗意`）、`今日背诵`、`退出测试`：四种背诵测试与判分
- `我的进度`、`复习列表`、`下一首`、`暂停推送`、`恢复推送`：学习统计与推送管理

## Linux 生产部署（systemd + 在线热备 + 监控）

1. 部署代码至 `/opt/poetry-agent`，创建专用系统用户 `poetry`，准备 Python 3.11 `.venv` 与 `.env`（**生产环境设置 `APP_ENV=prod`、`APP_DEBUG=false` 并执行 `chmod 600 .env`**）。
2. 初始化并导入诗词库：
   ```bash
   /opt/poetry-agent/.venv/bin/python -m app.database.init_db
   /opt/poetry-agent/.venv/bin/python scripts/import_poems.py
   ```
3. 安装并启用 `systemd` 服务与定时热备（保持 `--workers 1` 单调度实例且仅监听 `127.0.0.1`）：
   ```bash
   sudo cp deploy/systemd/poetry-agent.service /etc/systemd/system/
   sudo cp deploy/systemd/poetry-agent-backup.service /etc/systemd/system/
   sudo cp deploy/systemd/poetry-agent-backup.timer /etc/systemd/system/
   sudo cp deploy/logrotate/poetry-agent /etc/logrotate.d/poetry-agent
   sudo systemctl daemon-reload
   sudo systemctl enable --now poetry-agent.service
   sudo systemctl enable --now poetry-agent-backup.timer
   ```
4. 验证备份、健康检查与安全审计：
   ```bash
   /opt/poetry-agent/.venv/bin/python scripts/backup_db.py --output-dir /opt/poetry-agent/backups
   /opt/poetry-agent/.venv/bin/python scripts/health_check.py --check-env-perms
   /opt/poetry-agent/.venv/bin/python scripts/health_check.py --security-audit-only
   ```
