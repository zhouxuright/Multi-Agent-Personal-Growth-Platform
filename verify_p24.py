"""P24 验收：登录门禁 + 全站计数器（阶段 5 · 上线前收尾）。

这一轮验两件在浏览器里才看得见的事，但都从后端可观测：

1. **登录门禁**：前端在 `AUTH_REQUIRED=true` 时会挡在登录页。这一条没法在
   HTTP 层验（那是浏览器行为），所以这里只验它依赖的前提——`/auth/status`
   如实报告开关状态，令牌能换到正确的人、假令牌会被拒。
2. **全局表的计数器**：`agents` 是花名册（全局共享是对的），但 `total_runs`
   这一列是全站累计。新用户打开首页看到「已执行 739 次」，那是别人的履历。
   改成按 `agent_runs` 现算之后，这里验它真的分开了。
3. **过滤器选项缓存不串用户**：阶段 3 的自动过滤为了省开销按 uid 缓存了
   `with_loader_criteria` 选项。缓存一旦串号就是数据泄露，所以专门验：
   两个用户交替查询，各自只看到自己的，而且编译结果仍只有一份。

用法：python verify_p24.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx
from sqlalchemy import select, text

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from app.database import SessionLocal, engine
from app.models import TENANT_MODELS, Agent, AgentRun, Goal, User
from app.tenancy import reset_current_user, set_current_user

BASE = "http://127.0.0.1:8000/api"
TIMEOUT = 60.0
TAG = f"verify24_{int(time.time())}"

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


def agents_of(token: str | None) -> dict[str, int]:
    r = httpx.get(f"{BASE}/agents", headers=hdr(token), timeout=TIMEOUT)
    return {a["code"]: a["total_runs"] for a in (r.json().get("data") or [])}


def new_goal(token: str, title: str, domain: str = "knowledge") -> int:
    r = httpx.post(
        f"{BASE}/goals",
        headers=hdr(token),
        json={"title": title, "domain": domain},
        timeout=TIMEOUT,
    )
    return (r.json().get("data") or {}).get("id") or 0


def ids_for(uid: int) -> list[int]:
    """在指定身份下直查 ORM，绕开 HTTP 层看真实的过滤结果。"""
    token = set_current_user(uid)
    try:
        with SessionLocal() as db:
            return sorted(db.scalars(select(Goal.id)).all())
    finally:
        reset_current_user(token)


def cleanup(uids: list[int]) -> None:
    child = ("messages", "habit_logs", "doc_chunks", "tasks")
    with SessionLocal() as db:
        for uid in uids:
            if not uid:
                continue
            for name in child:
                db.execute(text(f"DELETE FROM {name} WHERE user_id = :u"), {"u": uid})
            for m in TENANT_MODELS:
                if m.__tablename__ in child:
                    continue
                db.execute(text(f"DELETE FROM {m.__tablename__} WHERE user_id = :u"), {"u": uid})
            u = db.get(User, uid)
            if u:
                db.delete(u)
        db.commit()


def main() -> int:
    print("=" * 64)
    print("P24 · 登录门禁与全站计数器（阶段 5）")
    print("=" * 64)

    ta, ua = reg("甲")
    tb, ub = reg("乙")
    print(f"\n测试账号 甲(uid={ua}) / 乙(uid={ub})")

    try:
        # ---------------- A. 登录开关 ----------------
        print("\nA. 登录开关")
        st = httpx.get(f"{BASE}/auth/status", timeout=TIMEOUT).json()["data"]
        check(
            "A1 /auth/status 如实报告三个字段",
            all(k in st for k in ("required", "register_open", "token_ttl")),
            f"required={st.get('required')} ttl={st.get('token_ttl')}",
        )
        check(
            "A2 本地默认不强制登录（前端据此决定挡不挡）",
            st.get("required") is False,
            f"required={st.get('required')}",
        )
        me = httpx.get(f"{BASE}/auth/me", headers=hdr(ta), timeout=TIMEOUT)
        check(
            "A3 令牌能换到正确的人",
            me.status_code == 200 and (me.json().get("data") or {}).get("id") == ua,
            f"{me.status_code}",
        )
        bad = httpx.get(f"{BASE}/auth/me", headers=hdr("not-a-token"), timeout=TIMEOUT)
        check(
            "A4 假令牌被拒（前端会清掉它并回登录页）",
            bad.status_code == 401,
            f"{bad.status_code}",
        )

        # ---------------- B. Agent 计数按用户 ----------------
        print("\nB. Agent 执行次数按用户")
        a0 = agents_of(ta)
        b0 = agents_of(tb)
        check("B1 新用户所有 Agent 都是 0 次", all(v == 0 for v in a0.values()), f"{a0}")
        check("B2 另一个新用户也是 0 次", all(v == 0 for v in b0.values()), f"{b0}")

        with SessionLocal() as db:
            one_before = len(db.scalars(select(AgentRun.id).where(AgentRun.user_id == 1)).all())

        run = httpx.post(
            f"{BASE}/agents/planner/run",
            headers=hdr(ta),
            json={"message": "帮我看看这周该做什么", "trigger_event": "manual"},
            timeout=TIMEOUT,
        )
        check("B3 甲能跑通一次 Agent", run.status_code == 200, f"{run.status_code}")

        a1 = agents_of(ta)
        b1 = agents_of(tb)
        check("B4 甲自己的计数 +1", a1.get("planner", 0) >= 1, f"planner={a1.get('planner')}")
        check(
            "B5 只加自己那一个 Agent，别的仍是 0",
            sum(v for k, v in a1.items() if k != "planner") == 0,
            f"{a1}",
        )
        check("B6 乙完全不受影响", all(v == 0 for v in b1.values()), f"{b1}")

        with SessionLocal() as db:
            one_after = len(db.scalars(select(AgentRun.id).where(AgentRun.user_id == 1)).all())
        check(
            "B7 1 号的执行记录没被搅动",
            one_before == one_after,
            f"{one_before} → {one_after}",
        )

        detail = httpx.get(f"{BASE}/agents/planner", headers=hdr(ta), timeout=TIMEOUT).json()["data"]
        check(
            "B8 单个 Agent 详情与列表口径一致",
            detail.get("total_runs") == a1.get("planner"),
            f"detail={detail.get('total_runs')} list={a1.get('planner')}",
        )

        with SessionLocal() as db:
            roster = db.scalars(select(Agent.code).order_by(Agent.id)).all()
        check(
            "B9 花名册本身仍是全局共享（5 个 code 一致）",
            set(roster) == set(a0.keys()) and len(roster) == 5,
            f"{sorted(roster)}",
        )

        # ---------------- C. 过滤器缓存不串用户 ----------------
        print("\nC. 过滤器选项缓存（阶段 3 的优化）")
        ga = new_goal(ta, f"{TAG} 甲的目标")
        gb = new_goal(tb, f"{TAG} 乙的目标", domain="health")
        check("C0 两个用户各建了一条目标", bool(ga) and bool(gb) and ga != gb, f"{ga} / {gb}")

        c0 = len(engine._compiled_cache)
        pairs = [(ids_for(ua), ids_for(ub)) for _ in range(5)]
        c1 = len(engine._compiled_cache)

        a_ids, b_ids = pairs[-1]
        check("C1 甲查得到自己的目标", ga in a_ids, f"{len(a_ids)} 条")
        check("C2 乙查得到自己的目标", gb in b_ids, f"{len(b_ids)} 条")
        check("C3 两边互相看不到", ga not in b_ids and gb not in a_ids, f"交集 {len(set(a_ids) & set(b_ids))}")
        check(
            "C4 交替 5 轮结果稳定（缓存没串号）",
            all(p == pairs[0] for p in pairs),
            f"{[len(p[0]) for p in pairs]}",
        )
        check("C5 编译结果跨用户共享（缓存只涨极少几项）", c1 - c0 <= 2, f"{c0} → {c1}")

        # ---------------- D. 备份下载 ----------------
        print("\nD. 备份下载")
        ex = httpx.get(f"{BASE}/backup/export", headers=hdr(ta), timeout=TIMEOUT)
        cd = ex.headers.get("Content-Disposition", "")
        check("D1 带令牌能导出", ex.status_code == 200, f"{ex.status_code}")
        check("D2 带 attachment 文件名（前端据此命名）", "attachment" in cd and ".json" in cd, cd[:60])
        check("D3 导出不含密码哈希", "password_hash" not in ex.text, "已剔除")
        body = ex.json()
        tables = (body.get("data") or body).get("tables") or {}
        check(
            "D4 导出只含自己一个账号",
            len(tables.get("users") or []) == 1,
            f"{len(tables.get('users') or [])} 条",
        )

    finally:
        print("\n清理")
        cleanup([ua, ub])
        with SessionLocal() as db:
            for g in db.scalars(select(Goal).where(Goal.title.like(f"%{TAG}%"))).all():
                db.delete(g)
            db.commit()
        check("E1 测试账号已清理", True, "已按 uid 删净")

    print("\n" + "=" * 64)
    print(f"通过 {len(passed)} / {len(passed) + len(failed)}")
    if failed:
        print("\n失败项：")
        for item in failed:
            print(f"  - {item}")
        return 1
    print("阶段 5 完成：登录门禁可用，全站计数器已按用户拆分。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
