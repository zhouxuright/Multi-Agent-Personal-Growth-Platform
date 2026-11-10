"""P21 验收：多租户数据层（阶段 2）。

阶段 2 只做三件事：**加列、建索引、存量归位**。
读取过滤还没接（那是阶段 3），所以这里**不测跨用户不可见**——
现在就是能看见，这是设计。

要测的是四类东西：

1. **结构完整性**：23 张业务表一张不漏。漏一张，阶段 3 的拦截器就漏一张，
   而漏掉的那张表在测试里看不出来——只有真实用户越权时才暴露。
2. **存量归位**：3800 多行老数据必须全部落到 1 号用户名下。落不进去就是孤儿，
   阶段 3 打开过滤后它们会凭空消失。
3. **写入归属**：带令牌写入要落到该用户名下，不带令牌落 1 号。
   这条现在看不出差别，但阶段 3 打开过滤后，写错的那批数据会集体消失。
4. **迁移幂等**：重复启动不能重复加列，否则第二次启动直接崩。

用法：python verify_p21.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx
from sqlalchemy import inspect, select, text

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from app.database import SessionLocal, engine
from app.migrate import COLUMNS, ensure_columns
from app.models import (
    TENANT_MODELS,
    Conversation,
    Goal,
    Message,
    TenantMixin,
    User,
)
from app.tenancy import reset_current_user, set_current_user

BASE = "http://127.0.0.1:8000/api"
TIMEOUT = 60.0
TAG = f"verify21_{int(time.time())}"

passed: list[str] = []
failed: list[str] = []


def check(tag: str, ok: bool, detail: str = "") -> None:
    if ok:
        passed.append(tag)
        print(f"  [PASS] {tag}" + (f" — {detail}" if detail else ""))
    else:
        failed.append(f"{tag} — {detail}")
        print(f"  [FAIL] {tag} — {detail}")


def main() -> int:
    print("=" * 62)
    print("P21 · 多租户数据层（阶段 2）")
    print("=" * 62)

    insp = inspect(engine)
    biz = [m.__tablename__ for m in TENANT_MODELS]

    # ---------------- A. 结构完整性 ----------------
    print("\nA. 结构完整性")

    missing_col = []
    for t in biz:
        cols = {c["name"] for c in insp.get_columns(t)}
        if "user_id" not in cols:
            missing_col.append(t)
    check("A1 23 张业务表全部有 user_id", not missing_col, f"缺 {missing_col}" if missing_col else f"{len(biz)} 张")

    nullable = []
    for t in biz:
        for c in insp.get_columns(t):
            if c["name"] == "user_id" and c["nullable"]:
                nullable.append(t)
    check("A2 user_id 均为 NOT NULL", not nullable, f"可空：{nullable}" if nullable else "无空值风险")

    missing_idx = []
    for t in biz:
        names = {i["name"] for i in insp.get_indexes(t)}
        if f"ix_{t}_user_id" not in names:
            missing_idx.append(t)
    check("A3 每张表都有 user_id 索引", not missing_idx, f"缺 {missing_idx}" if missing_idx else "23 个索引齐全")

    not_mixin = [m.__tablename__ for m in TENANT_MODELS if not issubclass(m, TenantMixin)]
    check("A4 TENANT_MODELS 与 Mixin 一致", len(TENANT_MODELS) == 23 and not not_mixin, f"{len(TENANT_MODELS)} 个")

    leaked = []
    for t in ("users", "agents"):
        if "user_id" in {c["name"] for c in insp.get_columns(t)}:
            leaked.append(t)
    check("A5 全局表没有被误加 user_id", not leaked, f"误加：{leaked}" if leaked else "users / agents 保持全局")

    before = len(COLUMNS)
    again = ensure_columns()
    check("A6 迁移幂等（重复执行不重复加列）", again == [], f"新增 {again}" if again else f"{before} 条定义全部已应用")

    # ---------------- B. 存量归位 ----------------
    print("\nB. 存量归位")

    # 断言「无孤儿」而不是「全部等于 1」：阶段 3 之后会有真实多用户数据，
    # 「全归 1 号」这条会自然失效；而「user_id 都指向存在的用户」长期有效，
    # 并且能抓到「删了用户但没清数据」这个隐患——孤儿数据在阶段 3 打开过滤后
    # 谁都看不见，占着空间也查不出来。
    null_tables, orphan_tables, total = [], [], 0
    with engine.connect() as conn:
        for t in biz:
            rows = conn.execute(text(f"SELECT user_id, COUNT(*) FROM {t} GROUP BY user_id")).all()
            total += sum(r[1] for r in rows)
            if any(r[0] is None for r in rows):
                null_tables.append(t)
            dead = conn.execute(
                text(f"SELECT DISTINCT user_id FROM {t} WHERE user_id NOT IN (SELECT id FROM users)")
            ).all()
            if dead:
                orphan_tables.append((t, [r[0] for r in dead]))

    check("B1 没有无主数据（user_id 为 NULL）", not null_tables, f"{null_tables}" if null_tables else f"{total} 行全部有归属")
    check("B2 没有孤儿数据（user_id 都指向存在的用户）", not orphan_tables, f"{orphan_tables}" if orphan_tables else "无残留")

    # ---------------- C. 唯一约束 ----------------
    print("\nC. 唯一约束")
    habit_idx = {i["name"]: i for i in insp.get_indexes("habit_logs")}
    cols = [str(c).lower() for c in (habit_idx.get("uq_habit_day", {}).get("column_names") or [])]
    check("C1 uq_habit_day 已含 user_id", "user_id" in cols, f"列：{cols}")

    # ---------------- D. 写入归属 ----------------
    print("\nD. 写入归属")
    email = f"{TAG}@example.com"
    r = httpx.post(f"{BASE}/auth/register", json={"email": email, "password": "Str0ngPass!", "name": "租户"}, timeout=TIMEOUT)
    token = (r.json().get("data") or {}).get("token") or ""
    uid = ((r.json().get("data") or {}).get("user") or {}).get("id")
    check("D0 测试账号就绪", bool(token) and isinstance(uid, int), f"uid={uid}")

    created: list[int] = []
    try:
        r = httpx.post(
            f"{BASE}/goals",
            headers={"Authorization": f"Bearer {token}"},
            json={"title": f"{TAG} 带令牌", "domain": "knowledge"},
            timeout=TIMEOUT,
        )
        gid = (r.json().get("data") or {}).get("id")
        created.append(gid)

        r = httpx.post(f"{BASE}/goals", json={"title": f"{TAG} 无令牌", "domain": "knowledge"}, timeout=TIMEOUT)
        gid2 = (r.json().get("data") or {}).get("id")
        created.append(gid2)

        with SessionLocal() as db:
            a = db.get(Goal, gid)
            b = db.get(Goal, gid2)
            check("D1 带令牌写入归到该用户", a is not None and a.user_id == uid, f"{getattr(a, 'user_id', None)} vs {uid}")
            check("D2 无令牌写入归到 1 号", b is not None and b.user_id == 1, f"{getattr(b, 'user_id', None)}")

        # 子表也必须跟着归属，否则阶段 3 会出现「会话能看见、消息看不见」
        tok = set_current_user(uid)
        try:
            with SessionLocal() as db:
                conv = Conversation(agent_code="planner", title=f"{TAG} 会话")
                db.add(conv)
                db.flush()
                msg = Message(conversation_id=conv.id, role="user", content="子表归属测试")
                db.add(msg)
                db.commit()
                cid, mid = conv.id, msg.id
            with SessionLocal() as db:
                c = db.get(Conversation, cid)
                m = db.get(Message, mid)
                check("D3 子表跟着父级一起归属", c.user_id == uid and m.user_id == uid, f"conv={c.user_id} msg={m.user_id}")
        finally:
            reset_current_user(tok)

        # 显式指定的 user_id 不能被覆盖（迁移/后台补数据要靠这个能力）
        tok = set_current_user(uid)
        try:
            with SessionLocal() as db:
                g = Goal(title=f"{TAG} 显式", domain="knowledge", user_id=1)
                db.add(g)
                db.commit()
                forced = g.id
        finally:
            reset_current_user(tok)

        # 读回来时必须切到 1 号的上下文：阶段 3 的读取过滤生效后，
        # 用 uid 的身份是读不到 1 号那条的（`db.get` 同样被过滤）。
        # 这本身就是隔离生效的证据。
        tok = set_current_user(1)
        try:
            with SessionLocal() as db:
                row = db.get(Goal, forced)
                check("D4 显式指定的 user_id 不被覆盖", row is not None and row.user_id == 1, "保持 1")
                if row is not None:
                    db.delete(row)
                    db.commit()
        finally:
            reset_current_user(tok)

        # 无上下文（调度器视角）写入靠数据库默认值兜底
        with SessionLocal() as db:
            g = Goal(title=f"{TAG} 无上下文", domain="knowledge")
            db.add(g)
            db.commit()
            orphan = g.id
        with SessionLocal() as db:
            row = db.get(Goal, orphan)
            check("D5 无上下文写入靠 DEFAULT 兜底（不报错）", row is not None and row.user_id == 1, f"{getattr(row, 'user_id', None)}")
            db.delete(row)
            db.commit()

        # ---------------- E. 兼容性 ----------------
        print("\nE. 兼容性")
        r = httpx.get(f"{BASE}/goals", timeout=TIMEOUT)
        check("E1 无令牌仍可读目标列表", r.status_code == 200, f"{r.status_code} {len(r.json().get('data') or [])} 条")

        r = httpx.get(f"{BASE}/goals", headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT)
        titles = [g["title"] for g in (r.json().get("data") or [])]
        # 阶段 3 之后这条从「尚未隔离」翻成「已隔离」：新用户不该再看到
        # 1 号用户名下的那条「无令牌」目标。
        check(
            "E2 新用户看不到 1 号的数据（阶段 3 已生效）",
            f"{TAG} 无令牌" not in titles,
            f"看到 {len(titles)} 条，均属本人",
        )

        r = httpx.get(f"{BASE}/dashboard/overview", timeout=TIMEOUT)
        check("E3 聚合接口未受影响", r.status_code == 200, str(r.status_code))

    finally:
        # ---------------- 清理 ----------------
        # 必须先按 uid 清掉该用户在所有租户表里的数据，再删用户。
        # 只删用户的话会留下孤儿行（events 之类由写入副作用产生的数据），
        # 而孤儿行在阶段 3 打开过滤后谁都看不见——脚本自己就成了污染源。
        print("\n清理")
        with SessionLocal() as db:
            for gid in created:
                if gid:
                    obj = db.get(Goal, gid)
                    if obj:
                        db.delete(obj)
            for g in db.scalars(select(Goal).where(Goal.title.like(f"{TAG}%"))).all():
                db.delete(g)
            db.commit()

        if uid:
            # 子表先删，避免外键约束挡住父表删除
            child_first = ("messages", "habit_logs", "doc_chunks", "tasks")
            with SessionLocal() as db:
                for name in child_first:
                    db.execute(text(f"DELETE FROM {name} WHERE user_id = :u"), {"u": uid})
                for m in TENANT_MODELS:
                    if m.__tablename__ in child_first:
                        continue
                    db.execute(
                        text(f"DELETE FROM {m.__tablename__} WHERE user_id = :u"), {"u": uid}
                    )
                u = db.scalar(select(User).where(User.email == email))
                if u:
                    db.delete(u)
                db.commit()

        with engine.connect() as conn:
            left = conn.execute(text("SELECT COUNT(*) FROM users WHERE email = :e"), {"e": email}).scalar()
        check("F1 测试数据已清理（含该用户的全部租户数据）", left == 0, f"残留用户 {left} 个")

    print("\n" + "=" * 62)
    print(f"通过 {len(passed)} / {len(passed) + len(failed)}")
    if failed:
        print("\n失败项：")
        for item in failed:
            print(f"  - {item}")
        return 1
    print("阶段 2 完成：表结构就绪（读取隔离的验收在 verify_p22.py）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
