# 第 3 篇：AI Agent、飞书长连接与 APScheduler 定时推送原理详解

本篇解析项目最核心的三大业务引擎：**手写单 Agent 编排**、**飞书 WebSocket 长连接并发模型**、**APScheduler 单实例推送与间隔复习**。

---

## 一、为什么不用 LangChain，手写单 Agent 怎么工作？

许多初学者一做 AI 应用就引入 LangChain / LangGraph，但面对确定性较高的单 Agent 业务流，手写原生 Python 只有 400 多行代码，**逻辑透明、断点好调、可控性强**。

### 1. 统一 LLM 接口与 DeepSeek 适配（`app/integrations/llm/`）
- [base.py](../app/integrations/llm/base.py)：定义抽象基类 `BaseLLMClient(ABC)`（对应 Java `interface LLMClient`）与统一消息 DTO（`LLMMessage`、`LLMToolCall`、`LLMResponse`），以及 `LLMClientError`、`LLMTimeoutError` 异常。
- [deepseek.py](../app/integrations/llm/deepseek.py)：基于官方 `openai` SDK（DeepSeek API 完全兼容 OpenAI Chat Completions 协议），设置超时 `timeout` 和 `max_retries=1`，捕获 `APITimeoutError` / `APIStatusError` 并对错误字符串中的 `api_key` 做脱敏替换，确保业务层完全不绑定 DeepSeek（以后想换通义千问或 OpenAI 只需再写一个实现类）。

### 2. 双层混合意图路由（[app/agent/intent_router.py](../app/agent/intent_router.py)）
`IntentRouter.route(message)` 把用户输入分为两类，兼顾**确定性、速度与省钱**：
1. **确定性指令（`handler_type="deterministic"`，不走大模型，0 Token）**：
   - `今日学习`、`切换到《诗名》`、`下一首`、`我的进度`、`复习列表`、`暂停推送`、`恢复推送`、`考考我`、`今日背诵`、`退出测试`。
   - **好处**：100% 稳定返回知识库原文和数据库真实统计，不会因为大模型抽风漏字或改写原诗。
2. **自然语言教学与多轮追问（`handler_type="llm"`，走 DeepSeek）**：
   - 如“解释第二句。”、“这里的‘疑’是什么意思？”、“为什么诗人这样写？”、“介绍作者相关经历。”。

### 3. 三层记忆上下文管理（[app/agent/context_manager.py](../app/agent/context_manager.py)）
每次调用模型前，`ContextManager.load_context` 按 `user_id` 隔离组装三层上下文：
1. **当前学习上下文**：`resolve_current_poem` 读取 `user.current_poem_id`（新用户未设时自动绑定到 `next_sequence_no` 对应诗词，但不推进 `next_sequence_no`），由 [prompt.py](../app/agent/prompt.py) 格式化为“按句编号原文 + 译文 + 注释 + 带可信度背景 + 赏析”注入 `system` 提示词。
2. **短期对话上下文**：从 `conversation` 表按 `(user_id, current_poem_id)` 截取最近 `conversation_history_limit`（默认 16 条）并从最新往前累加做 `MAX_HISTORY_CHARS = 6000` 字符预算截断，防止上下文超长爆 Token。**切换诗词后只读该诗相关历史**，避免上一首诗的对话干扰当前诗。
3. **长期学习记忆**：汇总 `learning_record` 的已学首数、已完成数、已背诵数作为背景信息。

### 4. OpenAI Function Calling 工具循环（[app/agent/tools.py](../app/agent/tools.py) & [poetry_agent.py](../app/agent/poetry_agent.py)）
`ToolExecutor` 将 10 个按 `user` 隔离的业务工具绑定给模型（`TOOL_DEFINITIONS`）：
- `PoetryAgent._run_llm_loop` 执行有上限的工具调用循环（`MAX_TOOL_ROUNDS = 3`）：
  1. 携带 `[system, *history, user_message]` 和 `tools=TOOL_DEFINITIONS` 请求 DeepSeek；
  2. 如果模型返回 `response.tool_calls`（例如先调用 `get_background()` 查证背景），代码在本地执行 `ToolExecutor.execute(name, args)`，把 JSON 结果作为 `role="tool"` 消息追加回 `messages` 再请求模型；
  3. 当模型不再要求调工具时，返回最终自然语言回答；
  4. 若超时或接口异常，捕获 `LLMTimeoutError` / `LLMClientError` 返回友好降级提示，并照常记录对话轮次，不让接口崩溃。

---

## 二、四种背诵测试持久化与间隔复习（[app/services/review_service.py](../app/services/review_service.py)）

1. **为什么需要 `quiz_session` 表？**
   - 背诵测试是**跨两轮消息的有状态交互**（第 1 轮出题 → 等待用户回答 → 第 2 轮判分）。如果只放在内存字典里，Docker 重启或服务器重启后用户正在答的那道题就会丢失。
   - 因此每道题生成时立刻写入 `quiz_session(status="ACTIVE")`，同一用户同时只允许一条 `ACTIVE` 会话（开启新题或 `切换到《诗名》` 时自动 `CANCELLED` 旧会话）。
2. **四种模式出题与判分**：
   - `FILL_BLANK`（诗句填空）、`RELAY`（上下句接龙）、`FULL_DICTATION`（全文默写）：先由 `normalize_poetry_text` 去除中英文标点与空白做**确定性文本比对**，准确计算得分并精确指出哪一句默写漏错（不依赖大模型瞎判）。
   - `MEANING`（诗意理解问答）：优先用 DeepSeek 基于知识库出题与语义评分，离线/超时时自动降级到基于知识库 `annotations` 的关键字兜底评分。
3. **可配置间隔复习（`schedule_next_review`）**：
   - 默认间隔 `1 → 3 → 7 → 15` 天（从 `settings.review_intervals_days` 读取）。
   - 每次答对，推进到下一阶复习间隔；**只要答错**，立刻缩短为 `settings.review_wrong_interval_days`（默认 `1` 天），并把同诗旧的 `PENDING` 记录结单，确保每首诗同一时间只有一条待复习任务。

---

## 三、飞书长连接并发架构与踩坑避雷（`app/integrations/feishu/`）

### 1. 为什么选长连接而不是 HTTP Webhook？
- Webhook 模式要求服务器有公网 IP/域名、HTTPS 证书并自行处理验签和挑战验证；
- 飞书官方 SDK 长连接模式（`lark.ws.Client`）由后端主动向外发起 WebSocket 连向 `wss://msg-frontier.feishu.cn/ws/v2`，**个人电脑或内网/不开 8000 端口的云服务器都能跑**。

### 2. `lark-oapi` 与 `uvicorn` 的隐蔽事件循环冲突（重要源码细节）
看 [app/integrations/feishu/event_handler.py](../app/integrations/feishu/event_handler.py) 中的 `_run_ws_loop`：
```python
thread_loop = asyncio.new_event_loop()
asyncio.set_event_loop(thread_loop)
lark_ws_client_module.loop = thread_loop
```
- **真实踩坑原理**：`lark_oapi.ws.client` 模块在被 `import` 时会执行全局 `loop = asyncio.get_event_loop()`。如果它恰好抓到了 Uvicorn 主线程正在运行的事件循环，放到后台线程里调用 `ws_client.start()` 时就会报 `RuntimeError: This event loop is already running`！
- **解法**：`FeishuLongConnectionRunner` 在独立守护线程启动时，新建一个专属的 `thread_loop`，并显式覆盖 `lark_ws_client_module.loop = thread_loop`，彻底与主线程隔离。停机时通过 `_stopping` 标志和 `call_soon_threadsafe(thread_loop.stop)` 优雅关闭。

### 3. 同步原子去重 + 线程池异步执行（防阻塞心跳与重投）
飞书服务器如果几秒内没收到事件回调返回，就会认为超时并**重复投递同一个事件**；而调用一次 DeepSeek 往往需要 2～10 秒。因此 `FeishuEventHandler.on_message_receive` 采用标准“快收慢处”模型：
1. **同步抢占去重**：收到消息后，立即同步调用 `ProcessedEventRepository.try_acquire(db, event_id)` 向 `processed_event` 表插入 `status="PROCESSING"`（靠数据库唯一索引兜底，并发重投会触发 `IntegrityError` 并被安全跳过）。
2. **立即释放长连接线程**：把耗时的 `PoetryAgent.handle_message` 和 `FeishuClient.send_text` 提交给 `ThreadPoolExecutor(max_workers=4)` 后台执行，`on_message_receive` 立刻返回。
3. **统一出站与分段降级**：[client.py](../app/integrations/feishu/client.py) 封装 `send_message` / `send_text` / `send_card` 供对话回复与每日推送共用；超长文本按行切分（默认每段 ≤3000 字），且检测到网络超时 `is_timeout=True` 时**禁止降级重发**，防止重复消息。

---

## 四、APScheduler 定时推送、幂等与停机补偿（`app/scheduler/` & `DeliveryService`）

1. **为什么使用“每分钟扫描”而不是只注册一个 `08:00` Cron？**
   - 看 [app/scheduler/scheduler.py](../app/scheduler/scheduler.py)：注册了 `CronTrigger(second=0)` 每分钟整秒扫描一次 `push_enabled=True` 的用户。
   - 在 [app/services/delivery_service.py](../app/services/delivery_service.py) 中，把当前 UTC 时间转换到每个用户自己的 `ZoneInfo(user.timezone)`，再判断是否到达 `user.push_time`。这样不同用户可以有不同时区与推送时间，修改时间也**无需重启或重建调度器 Job**。
2. **单实例文件锁（防多进程重推）**：
   - `DailyPushScheduler._acquire_instance_lock` 对 `data/.scheduler.lock` 加非阻塞独占锁 `fcntl.flock(..., LOCK_EX | LOCK_NB)`。即便有人误启动了两个进程，第二个进程抢锁失败会自动放弃启动调度器。
3. **三段式状态机保证“绝不漏推、绝不重推”**：
   - **发送前**：先查 `(user_id, scheduled_date)` 是否已 `SUCCESS` 或 `UNCERTAIN`；若未发送，先创建 `DeliveryRecord(status="PENDING")` 并 **`db.commit()`**。
   - **发送后**：
     - 成功 → 更新 `SUCCESS`，建 `LearningRecord(PUSHED)`，推进 `user.next_sequence_no + 1`；
     - 普通失败 → 更新 `FAILED`、`retry_count + 1`（达上限 3 次停止自动重试），**不推进序号**；
     - 网络超时（`is_timeout`）→ 标记 `UNCERTAIN`，**不推进序号且不自动重发**，等待管理员核实或显式 `force=True` 处理。
4. **停机补偿边界**：
   - 服务启动时调度 `execute_startup_recovery_job`，如果服务器停机跨越多天，恢复当天只补偿用户当前 `next_sequence_no` 顺位的**一首诗**（`scheduled_date` 记为当天），不会连发多首刷屏。
