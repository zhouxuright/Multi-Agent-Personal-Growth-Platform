"""轻量迁移：`create_all` 只会建新表，不会给已有表加列。

启动时调用一次，缺哪列补哪列，幂等。这样老库不用手工改表，
新库则由 create_all 直接建好，两条路径都不会打架。
"""
from __future__ import annotations

from sqlalchemy import inspect, text

from .database import engine

# (表, 列, DDL 片段)
COLUMNS: list[tuple[str, str, str]] = [
    ("memories", "scope", "VARCHAR(16) NOT NULL DEFAULT 'agent'"),
    ("memories", "last_used_at", "DATETIME NULL"),
    ("memories", "status", "VARCHAR(12) NOT NULL DEFAULT 'active'"),
    ("messages", "feedback", "TINYINT NULL"),
    ("messages", "feedback_note", "VARCHAR(255) NOT NULL DEFAULT ''"),
    ("triggers", "conditions", "JSON NULL"),
    ("triggers", "logic", "VARCHAR(8) NOT NULL DEFAULT 'and'"),
    ("decisions", "review_at", "DATETIME NULL"),
    ("decisions", "reviewed_at", "DATETIME NULL"),
    ("decisions", "verdict", "VARCHAR(12) NOT NULL DEFAULT ''"),
    ("decisions", "verdict_note", "VARCHAR(255) NOT NULL DEFAULT ''"),
    # 记忆 2.0：槽位 + 覆盖链
    ("memories", "slot", "VARCHAR(32) NOT NULL DEFAULT ''"),
    ("memories", "superseded_by", "INT NULL"),
    ("memories", "superseded_at", "DATETIME NULL"),
    # 引用式回答：这条消息引用了哪些依据
    ("messages", "citations", "JSON NULL"),
    # 回答忠实度：编造率是 RAG 唯一真正要盯的指标，必须落库才能对比版本
    ("messages", "faith_score", "FLOAT NULL"),
    ("messages", "faith_detail", "JSON NULL"),
    # 这一轮展示过的追问按钮：下一轮要避开，否则点完一个又还回同一份菜单
    ("messages", "followups", "JSON NULL"),
    # 成本与降级：没有这两样，`engine` 只能说明「用没用模型」，
    # 回答不了「花了多少」「降级几次」
    ("agent_runs", "tokens_in", "INT NOT NULL DEFAULT 0"),
    ("agent_runs", "tokens_out", "INT NOT NULL DEFAULT 0"),
    ("agent_runs", "cost_cny", "FLOAT NOT NULL DEFAULT 0"),
    ("agent_runs", "degraded", "TINYINT(1) NOT NULL DEFAULT 0"),
    ("agent_runs", "degrade_reason", "VARCHAR(120) NOT NULL DEFAULT ''"),
    # 账号体系。老库的 1 号用户没有邮箱密码，所以 email 必须可空，
    # 否则加唯一索引时存量行会互相冲突
    ("users", "email", "VARCHAR(128) NULL"),
    ("users", "password_hash", "VARCHAR(255) NOT NULL DEFAULT ''"),
    ("users", "status", "VARCHAR(16) NOT NULL DEFAULT 'active'"),
    ("users", "last_login", "DATETIME NULL"),
    # ---- 多租户：23 张业务表加 user_id ----
    # DEFAULT 1 让存量行自动归属 1 号用户，不用单独跑 UPDATE 回填。
    # 阶段 3 接过滤后，新数据由 `before_flush` 填真实 uid，默认值只对老数据有意义。
    ("agent_runs", "user_id", "INT NOT NULL DEFAULT 1"),
    ("automations", "user_id", "INT NOT NULL DEFAULT 1"),
    ("conversations", "user_id", "INT NOT NULL DEFAULT 1"),
    ("debates", "user_id", "INT NOT NULL DEFAULT 1"),
    ("decisions", "user_id", "INT NOT NULL DEFAULT 1"),
    ("doc_chunks", "user_id", "INT NOT NULL DEFAULT 1"),
    ("documents", "user_id", "INT NOT NULL DEFAULT 1"),
    ("events", "user_id", "INT NOT NULL DEFAULT 1"),
    ("goals", "user_id", "INT NOT NULL DEFAULT 1"),
    ("habit_logs", "user_id", "INT NOT NULL DEFAULT 1"),
    ("habits", "user_id", "INT NOT NULL DEFAULT 1"),
    ("insights", "user_id", "INT NOT NULL DEFAULT 1"),
    ("interview_gaps", "user_id", "INT NOT NULL DEFAULT 1"),
    ("journals", "user_id", "INT NOT NULL DEFAULT 1"),
    ("memories", "user_id", "INT NOT NULL DEFAULT 1"),
    ("messages", "user_id", "INT NOT NULL DEFAULT 1"),
    ("notifications", "user_id", "INT NOT NULL DEFAULT 1"),
    ("plans", "user_id", "INT NOT NULL DEFAULT 1"),
    ("rag_eval_cases", "user_id", "INT NOT NULL DEFAULT 1"),
    ("reflections", "user_id", "INT NOT NULL DEFAULT 1"),
    ("tasks", "user_id", "INT NOT NULL DEFAULT 1"),
    ("time_blocks", "user_id", "INT NOT NULL DEFAULT 1"),
    ("triggers", "user_id", "INT NOT NULL DEFAULT 1"),
]

# (表, 索引名, DDL)。`create_all` 只对新建的表生效，老库要单独补。
INDEXES: list[tuple[str, str, str]] = [
    ("users", "uq_users_email", "CREATE UNIQUE INDEX uq_users_email ON users (email)"),
    # 每张业务表的 user_id 都建索引：阶段 3 的过滤条件几乎每个查询都带它，
    # 没索引等于每次查询全表扫
    ("agent_runs", "ix_agent_runs_user_id", "CREATE INDEX ix_agent_runs_user_id ON agent_runs (user_id)"),
    ("automations", "ix_automations_user_id", "CREATE INDEX ix_automations_user_id ON automations (user_id)"),
    ("conversations", "ix_conversations_user_id", "CREATE INDEX ix_conversations_user_id ON conversations (user_id)"),
    ("debates", "ix_debates_user_id", "CREATE INDEX ix_debates_user_id ON debates (user_id)"),
    ("decisions", "ix_decisions_user_id", "CREATE INDEX ix_decisions_user_id ON decisions (user_id)"),
    ("doc_chunks", "ix_doc_chunks_user_id", "CREATE INDEX ix_doc_chunks_user_id ON doc_chunks (user_id)"),
    ("documents", "ix_documents_user_id", "CREATE INDEX ix_documents_user_id ON documents (user_id)"),
    ("events", "ix_events_user_id", "CREATE INDEX ix_events_user_id ON events (user_id)"),
    ("goals", "ix_goals_user_id", "CREATE INDEX ix_goals_user_id ON goals (user_id)"),
    ("habit_logs", "ix_habit_logs_user_id", "CREATE INDEX ix_habit_logs_user_id ON habit_logs (user_id)"),
    ("habits", "ix_habits_user_id", "CREATE INDEX ix_habits_user_id ON habits (user_id)"),
    ("insights", "ix_insights_user_id", "CREATE INDEX ix_insights_user_id ON insights (user_id)"),
    ("interview_gaps", "ix_interview_gaps_user_id", "CREATE INDEX ix_interview_gaps_user_id ON interview_gaps (user_id)"),
    ("journals", "ix_journals_user_id", "CREATE INDEX ix_journals_user_id ON journals (user_id)"),
    ("memories", "ix_memories_user_id", "CREATE INDEX ix_memories_user_id ON memories (user_id)"),
    ("messages", "ix_messages_user_id", "CREATE INDEX ix_messages_user_id ON messages (user_id)"),
    ("notifications", "ix_notifications_user_id", "CREATE INDEX ix_notifications_user_id ON notifications (user_id)"),
    ("plans", "ix_plans_user_id", "CREATE INDEX ix_plans_user_id ON plans (user_id)"),
    ("rag_eval_cases", "ix_rag_eval_cases_user_id", "CREATE INDEX ix_rag_eval_cases_user_id ON rag_eval_cases (user_id)"),
    ("reflections", "ix_reflections_user_id", "CREATE INDEX ix_reflections_user_id ON reflections (user_id)"),
    ("tasks", "ix_tasks_user_id", "CREATE INDEX ix_tasks_user_id ON tasks (user_id)"),
    ("time_blocks", "ix_time_blocks_user_id", "CREATE INDEX ix_time_blocks_user_id ON time_blocks (user_id)"),
    ("triggers", "ix_triggers_user_id", "CREATE INDEX ix_triggers_user_id ON triggers (user_id)"),
]


def ensure_columns() -> list[str]:
    """返回本次实际新增的列，便于日志确认。"""
    applied: list[str] = []
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    for table, column, ddl in COLUMNS:
        if table not in tables:
            continue
        existing = {c["name"] for c in inspector.get_columns(table)}
        if column in existing:
            continue
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        applied.append(f"{table}.{column}")

    return applied


def ensure_indexes() -> list[str]:
    """补建索引。新库由 `create_all` 建好，老库靠这里。

    失败一律吞掉：索引已存在（名字不同但约束相同）时 MySQL 会报 1061，
    为一条 DDL 让整个服务起不来不值得——列已经加上了，功能不受影响。
    """
    applied: list[str] = []
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    for table, name, ddl in INDEXES:
        if table not in tables:
            continue
        if name in {i["name"] for i in inspector.get_indexes(table)}:
            continue
        try:
            with engine.begin() as conn:
                conn.execute(text(ddl))
            applied.append(f"{table}.{name}")
        except Exception:  # noqa: BLE001
            continue

    applied.extend(_rebuild_habit_unique())
    return applied


def _rebuild_habit_unique() -> list[str]:
    """把 `uq_habit_day` 从 (habit_id, checkin_date) 换成带 user_id 的三列。

    这不是修 bug：`habit_id` 是全局自增，两个用户各有一个习惯时 id 不同，
    旧的两列约束本来就不会跨用户冲突。

    改它是为了让约束语义完整——唯一性该在租户内表达。将来 habit 改成
    用户内编号或按用户分片时，不用再动表结构；三列组合同时也是一条
    「某用户某习惯某天」的联合索引。

    存量数据 user_id 全是 1，三列组合与原来的两列一一对应，重建不会失败。
    """
    inspector = inspect(engine)
    if "habit_logs" not in set(inspector.get_table_names()):
        return []

    for idx in inspector.get_indexes("habit_logs"):
        if idx["name"] != "uq_habit_day":
            continue
        cols = [str(c).lower() for c in (idx.get("column_names") or [])]
        if "user_id" in cols:
            return []  # 已经是新结构，幂等
        try:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE habit_logs DROP INDEX uq_habit_day"))
                conn.execute(
                    text(
                        "CREATE UNIQUE INDEX uq_habit_day "
                        "ON habit_logs (user_id, habit_id, checkin_date)"
                    )
                )
            return ["habit_logs.uq_habit_day(重建为含 user_id)"]
        except Exception:  # noqa: BLE001
            # 重建失败时保持原约束：宁可多用户打卡偶发冲突，
            # 也不能让表处于「没有唯一约束」的状态——那会写出重复打卡
            return []
    return []
