# Poetry Agent

个人 AI 唐诗学习智能体：通过飞书自建应用机器人每日推送《唐诗三百首》，并提供 AI 讲解、连续问答、背诵测试与学习记录管理。

> 当前进度：**阶段一（项目骨架和基础环境）**，详细规划见 [PROJECT_PLAN.md](./PROJECT_PLAN.md)。

## 目录结构（阶段一）

```text
poetry-agent/
├── app/
│   ├── main.py              # FastAPI 应用入口与生命周期
│   ├── core/                # 配置、常量、日志脱敏、统一异常处理
│   ├── api/                 # API 路由与健康检查接口
│   └── database/            # SQLAlchemy 2.x 基类、连接与初始化脚本
├── data/                    # 本地 SQLite 数据目录（阶段二起放 poems.json）
├── logs/                    # 运行日志目录
├── tests/                   # pytest 自动化测试
├── AGENTS.md                # 项目开发规范
├── PROJECT_PLAN.md          # 完整实施方案
├── .env.example             # 环境变量模板
├── requirements.txt         # Python 依赖
└── pyproject.toml           # 项目与 pytest 配置
```

## 环境准备与启动

### 1. 创建 Python 3.11 虚拟环境并安装依赖

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. 配置环境变量

```bash
cp .env.example .env
```

按需修改 `.env`（阶段一默认使用本地 SQLite `sqlite:///./data/poetry_agent.db` 和时区 `Asia/Singapore`）。

### 3. 初始化数据库

```bash
python -m app.database.init_db
```

### 4. 启动服务

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

或：

```bash
python -m app.main
```

### 5. 验证接口

- 健康检查：`GET http://127.0.0.1:8000/api/v1/health`
- Swagger 文档：`http://127.0.0.1:8000/docs`

### 6. 运行测试

```bash
pytest
```
