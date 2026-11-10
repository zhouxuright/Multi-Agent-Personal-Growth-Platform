"""P23 验收：边界处理（阶段 4）。

前三个阶段解决了「能登录、有归属、看不见」。这一轮解决的是那些
**平时不出现、出事就是事故**的边界：

1. **调度器必须按用户逐个跑**。一次跑全量的话，`before_flush` 在无上下文时
   靠 `DEFAULT 1` 兜底，所有用户的通知都写进 1 号——2 号永远收不到简报，
   而且不报错，只能等用户自己发现「怎么一直没收到」。
2. **新用户不能是空壳**。没有任何自动化规则等于产品功能缺失；
   但也不能灌 demo 假数据，那是 1 号的演示内容。
3. **备份不能带走别人的账号**。`users` 表不在租户过滤范围内，
   不特殊处理的话，一个用户导出备份会拿到全站邮箱和密码哈希。
4. **停用要真的停**。登录拒绝、旧令牌失效、调度器跳过，但数据保留。

调度器那段用「替换函数 + 记录调用时的 uid」来验证，不依赖业务逻辑——
否则测的就变成「简报生成规则对不对」，而不是「有没有按用户循环」。

用法：python verify_p23.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx
from sqlalchemy import func, select, text

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from app import tenancy
from app.agents import scheduler
from app.database import SessionLocal, engine
from app.models import (
    TENANT_MODELS,
    Goal,
    Habit,
    Trigger,
    User,
)

BASE = "http://127.0.0.1:8000/api"
TIMEOUT = 120.0
TAG = f"v23_{int(time.time())}"

passed: list[str] = []
failed: list[str] = []


def check(tag: str, ok: bool, detail: str = "") -> None:
    if ok:
        passed.append(tag)
        print(f"  [PASS] {tag}" + (f" — {detail}" if detail else ""))
    else:
        failed.append(f"{tag} — {detail}")
        print(f"  [FAIL] {tag} — {detail}")


def hdr(token: str | None) -> dict:
    return {"Authorization": f"Bearer {token}"} if token else {}


def reg(tag: str) -> tuple[str, int]:
    r = httpx.post(
        f"{BASE}/auth/register",
        json={"email": f"{tag}{TAG}@example.com", "password": "Str0ngPass!", "name": tag},
        timeout=TIMEOUT,
    )
    d = r.json().get("data") or {}
    return d.get("token") or "", (d.get("user") or {}).get("id") or 0


def main() -> int:
    print("=" * 64)
    print("P23 · 边界处理（阶段 4）")
    print("=" * 64)

    ta, ua = reg("甲")
    tb, ub = reg("乙")
    print(f"\n测试账号 甲(uid={ua}) / 乙(uid={ub})")
    check("A0 两个账号就绪", bool(ta) and bool(tb) and ua != ub, f"{ua} vs {ub}")

    try:
        # ---------------- A. 新用户初始化 ----------------
        print("\nA. 新用户初始化")
        with SessionLocal() as db:
            trig = db.scalars(select(Trigger).where(Trigger.user_id == ua)).all()
            goals = db.scalars(select(Goal).where(Goal.user_id == ua)).all()
            habits = db.scalars(select(Habit).where(Habit.user_id == ua)).all()
        check("A1 注册后自动有内置触发规则", len(trig) > 0, f"{len(trig)} 条")
        check("A2 规则归属到新用户（不是 1 号）", all(t.user_id == ua for t in trig), f"uid={ua}")
        check("A3 没有灌 demo 假数据", len(goals) == 0 and len(habits) == 0, f"目标 {len(goals)} / 习惯 {len(habits)}")

        # ---------------- B. 用户档案 ----------------
        print("\nB. 用户档案")
        me = httpx.get(f"{BASE}/users/me", headers=hdr(ta), timeout=TIMEOUT).json()["data"]
        check("B1 /users/me 返回自己（不是 1 号）", me.get("id") == ua and me.get("name") == "甲", f"id={me.get('id')} name={me.get('name')}")

        httpx.patch(f"{BASE}/users/me", headers=hdr(ta), json={"motto": f"{TAG} 的签名"}, timeout=TIMEOUT)
        with SessionLocal() as db:
            ua_row = db.get(User, ua)
            u1_row = db.get(User, 1)
        check("B2 改签名只改自己", ua_row.motto == f"{TAG} 的签名" and u1_row.motto != f"{TAG} 的签名", f"甲={ua_row.motto!r}")

        # ---------------- C. 备份隔离 ----------------
        print("\nC. 备份隔离")
        raw = httpx.get(f"{BASE}/backup/export", headers=hdr(ta), timeout=TIMEOUT)
        body = raw.json()
        tables = (body.get("data") or body).get("tables") or {}
        users_in = tables.get("users") or []
        check("C1 导出只含自己一个账号", len(users_in) == 1 and users_in[0].get("id") == ua, f"{len(users_in)} 条")
        check("C2 导出不含密码哈希", "password_hash" not in raw.text, "已剔除敏感列")
        check("C3 导出不含别人的目标", all(g.get("user_id") in (None, ua) for g in (tables.get("goals") or [])), f"目标 {len(tables.get('goals') or [])} 条")

        sm = httpx.get(f"{BASE}/backup/summary", headers=hdr(ta), timeout=TIMEOUT).json()["data"]
        check("C4 备份概况显示的是自己", sm.get("user") == "甲", f"user={sm.get('user')}")

        md = httpx.get(f"{BASE}/backup/markdown", headers=hdr(ta), timeout=TIMEOUT)
        md_ok = (
            md.status_code == 200
            and "password_hash" not in md.text
            and "甲" in md.text
            and "乙" not in md.text
        )
        check("C5 Markdown 归档可导出、只含自己、无敏感字段", md_ok, f"{md.status_code}")

        # ---------------- D. 调度器按用户循环 ----------------
        print("\nD. 调度器按用户循环")
        seen: list[int | None] = []
        originals = {n: getattr(scheduler, n) for n in ("tick", "expire_stale", "automation_tick", "run_due")}
        scheduler.tick = lambda db: (seen.append(tenancy.current_user_id()), [])[1]
        scheduler.expire_stale = lambda db: 0
        scheduler.automation_tick = lambda db: 0
        scheduler.run_due = lambda db: []
        try:
            scheduler._run_tick()
        finally:
            for name, fn in originals.items():
                setattr(scheduler, name, fn)

        check("D1 每个用户都被单独调用一次", seen.count(ua) == 1 and seen.count(ub) == 1, f"共 {len(seen)} 次")
        check("D2 调用时都有身份（不是无上下文）", all(u is not None for u in seen), str(seen))
        check("D3 覆盖了 1 号用户", 1 in seen, str(seen))

        # 停用后不再被调度
        httpx.post(f"{BASE}/auth/deactivate", headers=hdr(tb), timeout=TIMEOUT)
        seen.clear()
        scheduler.tick = lambda db: (seen.append(tenancy.current_user_id()), [])[1]
        try:
            scheduler._run_tick()
        finally:
            for name, fn in originals.items():
                setattr(scheduler, name, fn)
        check("D4 停用用户被调度器跳过", ub not in seen, f"本轮 {seen}")
        check("D5 停用不影响其他用户", ua in seen and 1 in seen, f"本轮 {seen}")

        # 真实跑一轮，确认多用户下不炸
        try:
            scheduler._run_tick()
            ok_real = True
            err = ""
        except Exception as exc:  # noqa: BLE001
            ok_real, err = False, str(exc)[:80]
        check("D6 真实执行一轮不抛异常", ok_real, err or "多用户下正常")

        # ---------------- E. 停用账号 ----------------
        print("\nE. 停用账号")
        r = httpx.get(f"{BASE}/auth/me", headers=hdr(tb), timeout=TIMEOUT)
        check("E1 停用后旧令牌失效", r.status_code == 401, f"{r.status_code}")
        r = httpx.post(f"{BASE}/auth/login", json={"email": f"乙{TAG}@example.com", "password": "Str0ngPass!"}, timeout=TIMEOUT)
        check("E2 停用后不能登录", r.status_code == 403, f"{r.status_code}")

        with SessionLocal() as db:
            kept = db.get(User, ub)
            kept_trig = db.scalar(select(func.count(Trigger.id)).where(Trigger.user_id == ub))
        check("E3 数据保留（软删除）", kept is not None and kept.status == "disabled", f"status={getattr(kept, 'status', None)}")
        check("E4 停用后其规则仍在库里", (kept_trig or 0) > 0, f"{kept_trig} 条")

        # ---------------- F. 兼容性 ----------------
        print("\nF. 兼容性")
        r = httpx.get(f"{BASE}/users/me", timeout=TIMEOUT)
        check("F1 无令牌仍返回 1 号档案", r.status_code == 200 and r.json()["data"]["id"] == 1, f"id={r.json()['data'].get('id')}")
        r = httpx.get(f"{BASE}/dashboard/overview", timeout=TIMEOUT)
        check("F2 无令牌看板正常", r.status_code == 200, str(r.status_code))

    finally:
        # ---------------- 清理 ----------------
        print("\n清理")
        child_first = ("messages", "habit_logs", "doc_chunks", "tasks")
        for uid in (ua, ub):
            if not uid:
                continue
            with SessionLocal() as db:
                for name in child_first:
                    db.execute(text(f"DELETE FROM {name} WHERE user_id = :u"), {"u": uid})
                for m in TENANT_MODELS:
                    if m.__tablename__ in child_first:
                        continue
                    db.execute(text(f"DELETE FROM {m.__tablename__} WHERE user_id = :u"), {"u": uid})
                db.commit()
        with SessionLocal() as db:
            for u in db.scalars(select(User).where(User.email.like(f"%{TAG}%"))).all():
                db.delete(u)
            db.commit()

        with engine.connect() as conn:
            left = conn.execute(text("SELECT COUNT(*) FROM users WHERE email LIKE :p"), {"p": f"%{TAG}%"}).scalar()
            orphan = conn.execute(
                text("SELECT COUNT(*) FROM notifications WHERE user_id NOT IN (SELECT id FROM users)")
            ).scalar()
        check("G1 测试数据已清理", left == 0, f"残留 {left} 个")
        check("G2 没有孤儿通知", orphan == 0, f"{orphan} 条")

    print("\n" + "=" * 64)
    print(f"通过 {len(passed)} / {len(passed) + len(failed)}")
    if failed:
        print("\n失败项：")
        for item in failed:
            print(f"  - {item}")
        return 1
    print("阶段 4 完成：边界处理就绪。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
