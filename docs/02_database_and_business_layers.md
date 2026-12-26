# 第 2 篇：SQLAlchemy 2.x 数据库设计、事务与业务分层详解

本篇对照 Java JPA / Hibernate 与 Spring Service 事务模型，解析 `app/database/`、`app/models/`、`app/repositories/`、`app/services/` 以及 `scripts/import_poems.py`。

---

## 一、SQLAlchemy 2.x 连接与 SQLite 并发调优（`app/database/`）

### 1. 基类与通用时间戳 Mixin（[app/database/base.py](../app/database/base.py)）
- **`NAMING_CONVENTION`**：显式定义索引、唯一约束、外键约束命名模板（对应 JPA 里显式给 `@UniqueConstraint(name=...)` 命名），防止以后做表结构迁移时找不到约束名称。
- **`Base(DeclarativeBase)`**：所有 ORM 模型的父类。
- **`TimestampMixin`**：Python 支持多继承，让 `Poem` 和 `User` 继承 `class Poem(TimestampMixin, Base)` 即可复用 `created_at` 与 `updated_at`（类似 JPA `@MappedSuperclass` + `@EntityListeners(AuditingEntityListener.class)`）。
- **`utc_now()`**：统一返回带 UTC 时区的 `datetime.now(timezone.utc)`，所有数据库时间统一按 UTC 存，业务日期（`study_date`、`scheduled_date`、`review_date`）按用户配置时区（`ZoneInfo(user.timezone)`）换算。

### 2. SQLite 必须开启的 3 个 PRAGMA（[app/database/connection.py](../app/database/connection.py)）
SQLite 在默认模式下有两大工程坑：**默认关闭外键**、**默认回滚日志在多线程写时极易报 `database is locked`**。因此在 `create_db_engine` 中通过事件监听器 `@event.listens_for(engine, "connect")` 对每个新物理连接执行：
1. `PRAGMA foreign_keys=ON;`：强制外键约束与 `ON DELETE CASCADE / SET NULL` 生效。
2. `PRAGMA busy_timeout=5000;`：遇到写锁争抢时最多等待 5 秒再报错，而不是瞬间失败。
3. `PRAGMA journal_mode=WAL;`（仅文件库，跳过 `:memory:`）：开启 Write-Ahead Logging 模式，实现**读写并发不互斥**（FastAPI 读接口与 APScheduler / 飞书线程写入互不卡死）。

### 3. `SessionLocal` 参数含义（对比 Hibernate `Session`）
```python
SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)
```
- `check_same_thread=False`：允许 FastAPI 线程池中的不同线程复用连接（SQLAlchemy 连接池会保证同一时间只有一个线程占用某个连接）。
- `expire_on_commit=False`：在 `db.commit()` 提交后**不自动把 ORM 对象属性置为过期**，这样提交事务后还能直接读取 `user.id` / `poem.title` 序列化为 Pydantic 响应，不会触发额外 SQL 查询或报 `DetachedInstanceError`（相当于避免了 Hibernate 著名的 `LazyInitializationException`）。

### 4. 表结构自动初始化（[app/database/init_db.py](../app/database/init_db.py)）
```python
import app.models  # noqa: F401
Base.metadata.create_all(bind=db_engine)
```
- **关键细节**：Python 是按 `import` 顺序动态执行类定义的。如果不 `import app.models`，`Base.metadata` 里就没有这 8 张表，`create_all` 就什么也不会建！
- `create_all` 是幂等的：只会创建尚不存在的表（例如阶段六新增 `quiz_session` 表时，能直接在现有库补建新表，不影响已有 `poem` / `user` 数据）。

---

## 二、8 张核心表关系与一致性设计（`app/models/`）

```mermaid
erDiagram
    poem ||--o{ learning_record : "poem_id"
    poem ||--o{ delivery_record : "poem_id"
    poem ||--o{ review_record : "poem_id"
    poem ||--o{ quiz_session : "poem_id"
    poem |o--o{ conversation : "poem_id (SET NULL)"
    poem |o--o{ user : "current_poem_id (SET NULL)"

    user ||--o{ learning_record : "user_id (CASCADE)"
    user ||--o{ conversation : "user_id (CASCADE)"
    user ||--o{ delivery_record : "user_id (CASCADE)"
    user ||--o{ review_record : "user_id (CASCADE)"
    user ||--o{ quiz_session : "user_id (CASCADE)"
```

各表核心职责与约束（SQLAlchemy 2.x 使用 `Mapped[T] = mapped_column(...)` 强类型声明，对应 JPA `@Column`）：

| 表名 | 模型文件 | 关键唯一约束与设计点 |
| :--- | :--- | :--- |
| `poem` | [poem.py](../app/models/poem.py) | `sequence_no` 唯一索引；`annotations` 用 `JSON` 类型存数组；`background_confidence` 区分史实/常见说法/尚无定论 |
| `user` | [user.py](../app/models/user.py) | `feishu_open_id` 唯一索引；区分 `current_poem_id`（当前对话焦点）与 `next_sequence_no`（每日推送主线序号） |
| `learning_record` | [learning.py](../app/models/learning.py) | `UniqueConstraint("user_id", "poem_id")` 防重复；保存 `study_status`、`memorized`、`mastery_level(0~5)`、`question_count` |
| `conversation` | [conversation.py](../app/models/conversation.py) | 按 `user_id` 隔离，绑定 `poem_id` 支持切换诗词上下文隔离 |
| `delivery_record` | [delivery.py](../app/models/delivery.py) | `UniqueConstraint("user_id", "scheduled_date")` 保证同一用户一天最多一条正式推送记录 |
| `review_record` | [review.py](../app/models/review.py) | 保存间隔复习计划日期 `review_date`、`review_status(PENDING/COMPLETED)` 与 `score` |
| `processed_event` | [processed_event.py](../app/models/processed_event.py) | `event_id` 唯一索引，作为飞书事件并发抢占去重表 |
| `quiz_session` | [quiz_session.py](../app/models/quiz_session.py) | 持久化当前进行中的背诵题目与标准答案，服务重启不丢失答题状态 |

---

## 三、Repository 层与 Service 层事务边界

### 1. 为什么 Repository 只 `flush()` 而不 `commit()`？
查看 [app/repositories/poem_repository.py](../app/repositories/poem_repository.py) 和 [user_repository.py](../app/repositories/user_repository.py)：
- Repository 方法只调用 `db.add(...)` + `db.flush()`（把 SQL 发到 SQLite 事务缓冲区，拿到自增 `id`，但**不提交事务**）。
- 由 Service 层（或 `PoetryAgent`）在完成多个关联表更新后统一 `db.commit()`；任何一步异常则统一 `db.rollback()`。
- **对比 Java**：这相当于 Spring 中 DAO 方法只执行 `EntityManager.persist/flush`，而由 `@Service` 上的 `@Transactional` 统一控制提交和回滚边界。

### 2. SQLAlchemy 2.x 查询写法（对比 JPA Criteria / JPQL）
```python
stmt = (
    select(ReviewRecord, Poem)
    .join(Poem, Poem.id == ReviewRecord.poem_id)
    .where(
        ReviewRecord.user_id == user_id,
        ReviewRecord.review_status == "PENDING",
    )
    .order_by(ReviewRecord.review_date.asc(), ReviewRecord.id.asc())
)
rows = db.execute(stmt).all()
```
- SQLAlchemy 2.x 统一使用 `select(...)` + `db.scalar(stmt)`（取单个）/ `db.scalars(stmt).all()`（取列表）/ `db.execute(stmt).all()`（多表元组）。

---

## 四、诗词知识库校验与批量导入（`PoemService` & `import_poems.py`）

看 [app/services/poem_service.py](../app/services/poem_service.py) 与 [scripts/import_poems.py](../scripts/import_poems.py)：

1. **导入前全量校验（Fail-Fast）**：
   - `_validate_import_items` 先用 Pydantic 模型 `PoemImportItem.model_validate(raw)` 检查每首诗的必填字段（`sequence_no >= 1`、`content` 非空行列表、`category`、`background` 等），并检查同一批次内部是否有重复 `sequence_no`。只要有任意一条不合法，**整批拒绝，数据库零脏数据**。
2. **双模式幂等导入**：
   - **默认模式（`update_existing=False`）**：遇到数据库已存在的 `sequence_no` 直接跳过（`skipped += 1`），保证日常容器重启自动导诗安全幂等。
   - **更新模式（`--update`）**：保留原 `poem.id` 不变（不破坏 `learning_record` / `review_record` 外键），更新译文、注释、背景、赏析等字段；若检测到 `content` 原文变化会打告警日志。
3. **主线进度与对话焦点的严格隔离**：
   - `preview_next_poem_for_user`（对应命令 `下一首`）只读 `user.next_sequence_no`，不改动数据库；
   - `switch_current_poem`（对应命令 `切换到《诗名》`）只改 `user.current_poem_id`，**绝不改动 `next_sequence_no`**；
   - 仅当每日推送成功或显式推进时，才把 `next_sequence_no` 加 1。
