# Poetry Agent 源码与架构精讲（Java 开发者专属学习指南）

> **定位**：帮助熟悉 Java / Spring Boot 技术栈的开发者，结合本项目实战代码，系统掌握 **Python 3.11 + FastAPI + Pydantic v2 + SQLAlchemy 2.x + SQLite(WAL) + 原生 AI Agent + 飞书长连接 + APScheduler + pytest + Docker/systemd** 的全部关键知识点与工程细节。

---

## 一、学习导航

| 章节 | 文件 | 核心内容 |
| :--- | :--- | :--- |
| 第 1 篇 | [01_python_syntax_and_core.md](./01_python_syntax_and_core.md) | Python 3.11 核心语法（对照 Java）、FastAPI 路由与 DI 机制、Pydantic 配置、日志脱敏、统一异常、Bearer 鉴权 |
| 第 2 篇 | [02_database_and_business_layers.md](./02_database_and_business_layers.md) | SQLAlchemy 2.x ORM、SQLite WAL/外键并发机制、8 张表关系、Repository/Service 事务边界、批量导入脚本 |
| 第 3 篇 | [03_ai_agent_feishu_and_scheduler.md](./03_ai_agent_feishu_and_scheduler.md) | 不用框架的手写单 Agent（混合路由 + 上下文 + Function Calling）、飞书长连接线程/事件循环隔离、APScheduler 文件锁与补偿 |
| 第 4 篇 | [04_testing_and_deployment.md](./04_testing_and_deployment.md) | pytest 测试体系（fixture/monkeypatch/dependency_overrides）、Dockerfile 挂载巧思、Compose、systemd 与 WAL 在线热备 |

---

## 二、Java 技术栈 ↔ 本项目 Python 技术栈全景对照

如果你写过 Spring Boot 后端，下面这张表能让你 3 分钟建立完整心智模型：

| 领域 | Java / Spring Boot 生态 | 本项目（Python 3.11） | 项目对应文件 |
| :--- | :--- | :--- | :--- |
| **包管理与隔离** | Maven (`pom.xml`) / Gradle + 本地 `.m2` 仓库 | `pip` / `uv` + `requirements.txt` + 项目内 `.venv/` 虚拟环境 | [requirements.txt](../requirements.txt)、[pyproject.toml](../pyproject.toml) |
| **Web 框架与容器** | Spring Web MVC + 内嵌 Tomcat | **FastAPI**（Starlette ASGI 框架）+ **Uvicorn** | [app/main.py](../app/main.py)、[app/api/](../app/api/) |
| **路由与接口声明** | `@RestController` + `@GetMapping` / `@PostMapping` | `APIRouter` + `@router.get(...)` / `@router.post(...)` | [app/api/router.py](../app/api/router.py) |
| **请求体/DTO 校验** | Jackson + `@Valid` + JSR-380 (`@NotBlank`, `@Min`) | **Pydantic v2**（`BaseModel` + `Field` + `@field_validator`） | [app/schemas/](../app/schemas/) |
| **配置管理** | `application.yml` + `@ConfigurationProperties` | `pydantic-settings`（`BaseSettings` 读取 `.env`） | [app/core/config.py](../app/core/config.py) |
| **依赖注入（IoC）** | Spring IoC `@Autowired` / 构造器注入 | FastAPI `Depends(...)` + 构造函数默认参数 | [app/api/deps.py](../app/api/deps.py) |
| **全局异常处理** | `@RestControllerAdvice` + `@ExceptionHandler` | `@app.exception_handler(...)` | [app/core/exceptions.py](../app/core/exceptions.py) |
| **日志框架** | SLF4J + Logback + Masking Layout | 标准库 `logging` + `RotatingFileHandler` + `SensitiveDataFilter` | [app/core/logger.py](../app/core/logger.py) |
| **ORM 与实体映射** | Spring Data JPA / Hibernate (`@Entity`) | **SQLAlchemy 2.x**（`DeclarativeBase` + `Mapped[T]`） | [app/models/](../app/models/) |
| **连接池与事务** | HikariCP + `@Transactional` | `Engine` + `sessionmaker` + 显式 `db.commit()` / `db.rollback()` | [app/database/connection.py](../app/database/connection.py) |
| **枚举与值对象** | `enum` / Java 17 `record` | `frozenset` 常量 / `@dataclass(slots=True)` | [app/core/constants.py](../app/core/constants.py) |
| **定时任务** | Spring `@Scheduled` / Quartz（单机锁） | **APScheduler** `BackgroundScheduler` + `fcntl.flock` 文件锁 | [app/scheduler/scheduler.py](../app/scheduler/scheduler.py) |
| **HTTP 客户端** | `RestTemplate` / `WebClient` / OkHttp | `httpx` / `openai` SDK / `lark-oapi` SDK | [app/integrations/](../app/integrations/) |
| **单元测试** | JUnit 5 + Mockito + `@MockBean` | **pytest** + `monkeypatch` + `app.dependency_overrides` | [tests/](../tests/) |

---

## 三、运行时进程与请求流架构

Python 与 Java 在运行模型上有一个非常关键的差异需要注意：**CPython 有 GIL（全局解释器锁）**，因此生产中 Python Web 服务通常会开多个进程（`--workers 4`）来吃满多核 CPU；但本项目**强制使用单进程 `--workers 1`**，原因如下：

1. **WebSocket 长连接**（`FeishuLongConnectionRunner`）和 **APScheduler**（`DailyPushScheduler`）都嵌入在同一个 FastAPI `lifespan` 生命周期中。
2. 如果开启多 Worker 进程，就会同时存在多个调度器实例和多个飞书连接，造成每日重复推诗。
3. 本项目主要耗时都在**网络 I/O**（等 DeepSeek API 和飞书 HTTP API 返回），多线程/异步 I/O 在调用网络等待期间会自动释放 GIL，所以单进程 + 后台线程池（`ThreadPoolExecutor`）就能轻松应付个人及中小规模并发。

```mermaid
flowchart TB
    subgraph Process["单个 Python 进程（uvicorn --workers 1）"]
        Main["FastAPI + Uvicorn 主线程<br/>HTTP API (/api/v1/*)"]
        FeishuWS["守护线程: FeishuLongConnectionRunner<br/>lark.ws.Client (独立 asyncio loop)"]
        Pool["线程池: ThreadPoolExecutor(max_workers=4)<br/>异步执行 Agent 与 DeepSeek 调用"]
        Sched["后台线程: DailyPushScheduler<br/>APScheduler 每分钟扫描到期用户"]
        Agent["PoetryAgent (混合路由 + 上下文 + Tools)"]
        Svc["Services (Poem / Learning / Chat / Delivery / Review)"]
        Repo["Repositories (按 user_id 隔离 + 幂等抢占)"]
        DB[("SQLite (WAL + 外键)<br/>data/poetry_agent.db")]

        Main --> Svc
        FeishuWS -->|"1. 同步 event_id 去重<br/>2. 立即投递任务"| Pool
        Pool --> Agent
        Sched --> Svc
        Agent --> Svc
        Svc --> Repo
        Repo --> DB
    end

    FeishuUser["飞书用户"] <-->|"WebSocket 长连接 / 开放平台 API"| FeishuWS
    FeishuUser <--|"主动发送卡片/消息"| Svc
    Agent <-->|"OpenAI 兼容 HTTPS"| DeepSeek["DeepSeek API"]
```

---

## 四、推荐阅读源码的顺序

1. **入口与基础设施**：[app/main.py](../app/main.py) → [app/core/config.py](../app/core/config.py) → [app/core/exceptions.py](../app/core/exceptions.py) → [app/core/logger.py](../app/core/logger.py)
2. **数据层与基础接口**：[app/database/base.py](../app/database/base.py) → [app/database/connection.py](../app/database/connection.py) → [app/models/](../app/models/) → [app/repositories/](../app/repositories/) → [app/api/poem.py](../app/api/poem.py)
3. **Agent 与大模型**：[app/integrations/llm/deepseek.py](../app/integrations/llm/deepseek.py) → [app/agent/intent_router.py](../app/agent/intent_router.py) → [app/agent/context_manager.py](../app/agent/context_manager.py) → [app/agent/tools.py](../app/agent/tools.py) → [app/agent/poetry_agent.py](../app/agent/poetry_agent.py)
4. **飞书与定时推送**：[app/integrations/feishu/event_handler.py](../app/integrations/feishu/event_handler.py) → [app/integrations/feishu/client.py](../app/integrations/feishu/client.py) → [app/services/delivery_service.py](../app/services/delivery_service.py) → [app/scheduler/scheduler.py](../app/scheduler/scheduler.py)
5. **背诵与复习**：[app/services/review_service.py](../app/services/review_service.py) → [app/services/learning_service.py](../app/services/learning_service.py)
6. **测试与运维**：[tests/conftest.py](../tests/conftest.py) → [Dockerfile](../Dockerfile) → [deploy/docker/entrypoint.sh](../deploy/docker/entrypoint.sh) → [scripts/backup_db.py](../scripts/backup_db.py)
