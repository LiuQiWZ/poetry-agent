# 第 1 篇：Python 核心语法、FastAPI 与项目基础设施详解

本篇对照 Java 语法与 Spring Boot 机制，逐模块拆解 `app/core/`、`app/main.py` 与 `app/api/` 的核心代码。

---

## 一、在项目里高频出现的 Python 3.11 语法（对照 Java）

### 1. 类型注解与联合类型 `X | None`（对比 `Optional<T>`）
Python 是动态语言，但现代工程代码（尤其是 FastAPI / Pydantic / SQLAlchemy 2.x）重度使用类型注解（Type Hints）：

```python
# app/repositories/poem_repository.py
def get_by_id(self, db: Session, poem_id: int) -> Poem | None:
    return db.get(Poem, poem_id)
```
- `db: Session`：参数类型注解（对应 Java 方法参数类型）。
- `-> Poem | None`：返回值可以是 `Poem` 或 `None`（Python 3.10+ 联合类型写法，等同于旧版 `Optional[Poem]`，类似 Java `Poem` 可能为 `null`）。
- **注意**：Python 运行时**不会像 Java 编译器那样强制拦截类型错误**，但 FastAPI 和 Pydantic 会在运行时读取这些注解自动做 HTTP 请求参数解析与校验！

### 2. 强制关键字参数 `*`（Keyword-Only Arguments）
在很多函数参数列表里你会看到一个单独的 `*`：
```python
# app/services/poem_service.py
def list_poems(
    self,
    db: Session,
    *,
    skip: int = 0,
    limit: int = 50,
    category: str | None = None,
) -> PoemListResponse:
```
- `*` 后面的所有参数（`skip`、`limit`、`category`）**调用时必须写出参数名**（例如 `list_poems(db, skip=0, limit=10)`），不能按位置乱传 `list_poems(db, 0, 10)`。
- 在 Java 里没有完全等价语法（通常靠 Builder 模式解决多可选参数混淆），这是 Python 防止参数传错顺序的常用好习惯。

### 3. `@dataclass(slots=True)`（对比 Java 17 `record`）
在服务内部传递 DTO 时（不需要 Pydantic JSON 序列化校验），本项目使用了标准库 `dataclass`：
```python
# app/integrations/feishu/client.py
@dataclass(slots=True)
class FeishuSendResult:
    success: bool
    message_id: str | None = None
    error_message: str | None = None
    is_timeout: bool = False
```
- `@dataclass` 自动生成 `__init__`、`__repr__`、`__eq__`（像 Lombok `@Data` 或 Java `record`）。
- `slots=True`（Python 3.10+）禁止对象动态新增任意属性，能显著减少内存占用并加快属性读取。

### 4. `@classmethod` 与 `@staticmethod`
```python
# app/core/config.py
@field_validator("app_timezone")
@classmethod
def validate_timezone(cls, value: str) -> str: ...
```
- `@staticmethod`：跟 Java `static` 方法一样，不接收类或实例，只是挂在类命名空间下的工具函数。
- `@classmethod`：第一个参数是类本身 `cls`（而非实例 `self`），常用于**工厂方法**（如 `PoemDetail.from_orm_poem(poem)`）和 Pydantic 校验器。

### 5. 上下文管理器 `with` / `async with`（对比 `try-with-resources`）
```python
with SessionLocal() as db:
    ...
```
- 等价于 Java 的 `try (var db = ...) { ... }`。离开 `with` 缩进块（哪怕抛出异常）会自动调用资源的 `__exit__()` 释放连接或文件句柄。

### 6. 生成器 `yield`（FastAPI 请求级依赖的秘密）
看 [app/database/connection.py](../app/database/connection.py)：
```python
def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```
- 当接口声明 `db: Session = Depends(get_db)` 时：
  1. 请求进来前，FastAPI 执行到 `yield db`，把 `db` 注入接口函数；
  2. 接口函数执行完毕（或抛异常）后，FastAPI 恢复执行 `finally: db.close()` 关闭会话。
- 这相当于把 Spring Filter/Interceptor 的“前置打开 + 后置关闭”写进了一个函数里。

### 7. 装饰器 `@decorator`（对比 Java 注解 `@Annotation` + AOP）
```python
@router.get("/health", summary="Service and database health check")
def health_check(...): ...
```
- 在 Java 里注解只是元数据，需要 Spring 扫描反射代理才生效；
- 在 Python 里 `@decorator` 是**语法糖**，等价于 `health_check = router.get(...)(health_check)`，模块被 `import` 时立刻把路由函数注册进路由器对象。

---

## 二、配置管理与环境变量（`app/core/config.py`）

对应 Spring Boot 的 `@ConfigurationProperties` + `application.yml`：

1. **`Settings(BaseSettings)`**：
   - `model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)`：自动按字段名从系统环境变量和 `.env` 读取（例如 `deepseek_api_key` 自动匹配 `DEEPSEEK_API_KEY`）。
   - `Field(default=30, ge=1, le=300)`：范围校验（`ge` = Greater or Equal，`le` = Less or Equal），启动就防呆。
   - `@field_validator("app_timezone")`：用 Python 3.9+ 标准库 `zoneinfo.ZoneInfo(value)` 验证时区合法性，避免填错 `Asia/Singapore` 导致凌晨推送报错。
   - `@field_validator("review_intervals_days", mode="before")`：`mode="before"` 表示在类型转换之前先预处理，把 `.env` 里的字符串 `"1,3,7,15"` 拆分成整型元组 `(1, 3, 7, 15)`。
2. **`@lru_cache def get_settings()`**：
   - `functools.lru_cache` 缓存返回值，相当于把 `Settings` 做成了线程安全的**应用级单例 Bean**，全项目无需每次请求重复解析 `.env`。

---

## 三、日志系统与敏感凭据脱敏（`app/core/logger.py`）

1. **`SensitiveDataFilter(logging.Filter)`**：
   - 相当于 Logback 的自定义脱敏 Converter。
   - 每次任何模块调用 `logger.info(...)` / `logger.error(...)` 时，`filter(record)` 会在输出到控制台和文件之前拦截消息与格式化参数 `record.args`：
     - 把配置里所有非空密钥（`admin_api_token`、`deepseek_api_key`、`feishu_app_secret` 等）替换为 `***REDACTED***`；
     - 用正则 `_SECRET_PATTERN` 兜底替换 `Bearer xxx` 和 `sk-xxx` 模式。
2. **`RotatingFileHandler`**：
   - 按大小切分日志（单文件 `5 MB`，保留 `3` 个历史文件），在 Linux 生产环境还会配合 `deploy/logrotate/poetry-agent` 按天轮转。

---

## 四、统一异常处理（`app/core/exceptions.py`）

对应 Spring Boot 的 `@RestControllerAdvice`：

1. **自定义异常继承体系**：
   - `AppException`（基类，携带 `status_code`、`error_code`、`message`、`detail`）
   - `ResourceNotFoundError`（404 `RESOURCE_NOT_FOUND`）
   - `DatabaseError`（503 `DATABASE_ERROR`）
   - `UnauthorizedError`（401 `UNAUTHORIZED`）
2. **`register_exception_handlers(app)`**：
   - 分别捕获 `AppException`、`RequestValidationError`（Pydantic 参数校验失败 422）、`StarletteHTTPException`（如 404 路径不存在）、`SQLAlchemyError`（500，不暴露内部 SQL 语句）以及兜底 `Exception`（500），统一输出格式：
     ```json
     {"success": false, "error": {"code": "...", "message": "...", "detail": ...}}
     ```

---

## 五、应用入口与生命周期（`app/main.py`）

```python
@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    setup_logging(settings)
    init_db()
    feishu_runner = FeishuLongConnectionRunner(settings=settings)
    feishu_runner.start()
    scheduler = DailyPushScheduler(settings=settings)
    scheduler.start(run_recovery=True)
    try:
        yield   # 服务在此期间持续运行、接收请求
    finally:
        scheduler.stop()
        feishu_runner.stop()
        engine.dispose()
```
- **对比 Java**：`yield` 之前对应 Spring `ApplicationRunner` / `@PostConstruct` 启动钩子；`finally` 块对应 `@PreDestroy` / `DisposableBean` 优雅停机钩子。
- **工厂函数 `create_app(custom_settings)`**：把 `FastAPI` 创建包装成工厂函数，使得 `pytest` 可以传入临时配置 `test_settings` 创建完全隔离的测试应用实例，不会污染开发库。

---

## 六、API 路由、用户隔离与鉴权（`app/api/`）

1. **路由挂载层次**：
   - [app/api/router.py](../app/api/router.py) 汇总 `health`、`poem`、`learning`、`chat`、`admin` 五组子路由，在 `app/main.py` 中统一加上前缀 `/api/v1`。
   - **路由匹配顺序坑**：在 [app/api/poem.py](../app/api/poem.py) 中，`/poems/today` 和 `/poems/sequence/{sequence_no}` **必须写在 `/poems/{poem_id}` 之前**，否则 FastAPI 会把 `"today"` 当成 `poem_id: int` 解析并返回 422 错误（Spring MVC 也有精确匹配优先，FastAPI 则是严格按注册顺序匹配）。
2. **共享依赖与用户隔离（[app/api/deps.py](../app/api/deps.py)）**：
   - `resolve_user_open_id`：依次从请求头 `X-User-Open-Id`、Query 参数 `feishu_open_id` 提取用户身份（未传时测试期回退 `test_user_001`），保证接口层按用户隔离。
   - `require_admin_token`：使用 `HTTPBearer(auto_error=False)`（这样 Swagger `/docs` 会自动生成标准的 **Authorize** 锁图标并携带 `Authorization: Bearer ...` 头），校验时使用 **`hmac.compare_digest(provided, configured)`** 做常量时间字符串比对，防止侧信道时序攻击。
