"""P22 验收：读取隔离（阶段 3）。

这一轮验的是「看不见」——用户 A 的数据，用户 B 必须一条都读不到。
比阶段 2 危险得多：阶段 2 出错是数据归属错，阶段 3 出错是**数据泄露**。

五类要测的东西：

1. **列表隔离**：最常见的泄露面。列表接口漏过滤，等于把别人的数据摆在你面前。
2. **越权按 id 读**：返回 404 而不是 403——403 等于告诉攻击者「这条存在，只是你没权限」。
3. **RAG 检索**：最严重的一类。目标任务泄露只是尴尬，私人文档泄露是事故。
4. **聚合口径**：看板、成本、统计如果按全库算，会泄露「别人有多少数据」，
   而且用户看到的是错误数字，比看不到更糟。
5. **后台任务不被误拦**：调度器必须能扫全量用户，否则生产环境静默失效。

一条重要的方法论：**检测泄露时不能直接 `关键词 in 响应文本`**。
检索接口会回显 `query`，你查什么它就把什么还给你，这种检测恒为真——
本轮就踩过一次，差点误判成真泄露。必须只看检索结果本身。

用法：python verify_p22.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx
from sqlalchemy import func, select, text

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from app.database import SessionLocal, engine
from app.models import (
    TENANT_MODELS,
    Conversation,
    DocChunk,
    Goal,
    Message,
    User,
)
from app.tenancy import reset_current_user, set_current_user

BASE = "http://127.0.0.1:8000/api"
TIMEOUT = 120.0
TAG = f"v22_{int(time.time())}"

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
    print("P22 · 读取隔离（阶段 3）")
    print("=" * 64)

    ta, ua = reg("a")
    tb, ub = reg("b")
    print(f"\n测试账号 A(uid={ua}) / B(uid={ub})")
    check("A0 两个账号就绪", bool(ta) and bool(tb) and ua != ub, f"{ua} vs {ub}")

    doc_id = None
    key = f"私有密钥ZK{TAG}"
    try:
        # ---------------- A. 列表隔离 ----------------
        print("\nA. 列表隔离")
        ga = httpx.post(f"{BASE}/goals", headers=hdr(ta), json={"title": f"{TAG} A的目标", "domain": "knowledge"}, timeout=TIMEOUT).json()["data"]["id"]
        gb = httpx.post(f"{BASE}/goals", headers=hdr(tb), json={"title": f"{TAG} B的目标", "domain": "finance"}, timeout=TIMEOUT).json()["data"]["id"]

        la = [g["title"] for g in httpx.get(f"{BASE}/goals", headers=hdr(ta), timeout=TIMEOUT).json()["data"]]
        lb = [g["title"] for g in httpx.get(f"{BASE}/goals", headers=hdr(tb), timeout=TIMEOUT).json()["data"]]
        l1 = [g["title"] for g in httpx.get(f"{BASE}/goals", timeout=TIMEOUT).json()["data"]]

        check("A1 A 只看到自己的目标", la == [f"{TAG} A的目标"], str(la))
        check("A2 B 只看到自己的目标", lb == [f"{TAG} B的目标"], str(lb))
        check("A3 1 号看不到 A/B 的目标", f"{TAG} A的目标" not in l1 and f"{TAG} B的目标" not in l1, f"1号 {len(l1)} 条")

        # ---------------- B. 越权按 id ----------------
        print("\nB. 越权按 id 读")
        r1 = httpx.get(f"{BASE}/goals/{gb}", headers=hdr(ta), timeout=TIMEOUT)
        r2 = httpx.get(f"{BASE}/goals/{ga}", headers=hdr(tb), timeout=TIMEOUT)
        check("B1 A 读 B 的目标返回 404", r1.status_code == 404, f"{r1.status_code}")
        check("B2 B 读 A 的目标返回 404", r2.status_code == 404, f"{r2.status_code}")
        # 404 而不是 403：403 等于确认「这条存在，只是你没权限」
        check("B3 不是 403（不泄露资源是否存在）", r1.status_code != 403 and r2.status_code != 403, f"{r1.status_code}/{r2.status_code}")

        # ---------------- C. 聚合口径 ----------------
        print("\nC. 聚合口径")
        oa = httpx.get(f"{BASE}/dashboard/overview", headers=hdr(ta), timeout=TIMEOUT).json()["data"]
        ob = httpx.get(f"{BASE}/dashboard/overview", headers=hdr(tb), timeout=TIMEOUT).json()["data"]
        o1 = httpx.get(f"{BASE}/dashboard/overview", timeout=TIMEOUT).json()["data"]
        score_a = next((x["score"] for x in oa.get("radar") or [] if x["domain"] == "knowledge"), None)
        score_1 = next((x["score"] for x in o1.get("radar") or [] if x["domain"] == "knowledge"), None)
        check("C1 新用户看板是空基线（不继承 1 号数据）", oa.get("streak") == 0 and score_a != score_1, f"A 知识分={score_a}, 1号={score_1}")
        # 两个新用户之间也不能串号：A 的看板为空，B 的也必须为空
        check("C1b 另一个新用户同样为空（A/B 不互相串）", ob.get("streak") == 0, f"B 连续={ob.get('streak')}")

        ca = (httpx.get(f"{BASE}/cost/summary?days=7", headers=hdr(ta), timeout=TIMEOUT).json()["data"].get("total") or {})
        c1 = (httpx.get(f"{BASE}/cost/summary?days=7", timeout=TIMEOUT).json()["data"].get("total") or {})
        # 字段是 `total.runs`，不是 `calls`。写错字段名会让 `.get(默认值)` 蒙对，
        # 断言看着过了其实什么都没验——这里取到 None 就判失败。
        runs_a, runs_1 = ca.get("runs"), c1.get("runs")
        check(
            "C2 成本按用户统计",
            isinstance(runs_a, int) and isinstance(runs_1, int) and runs_a < runs_1,
            f"A={runs_a} vs 1号={runs_1}",
        )

        # ---------------- D. RAG 隔离 ----------------
        print("\nD. RAG 检索隔离（最高危）")
        body_text = f"这是我的私人研究记录。核心密钥是 {key}，每周复核。\n" * 3
        r = httpx.post(
            f"{BASE}/knowledge/documents",
            headers=hdr(ta),
            json={"title": f"{TAG} A的私人笔记", "content": body_text},
            timeout=TIMEOUT,
        )
        doc_id = (r.json().get("data") or {}).get("id")
        check("D1 A 上传私有文档成功", r.status_code == 200 and doc_id is not None, f"doc_id={doc_id}")

        def search(token: str | None) -> tuple[bool, int]:
            r = httpx.post(f"{BASE}/knowledge/search", headers=hdr(token), json={"query": key, "limit": 5}, timeout=TIMEOUT)
            d = r.json().get("data") or {}
            # 只序列化结果字段。`query` 会回显查询词，把它算进来检测恒为真。
            payload = json.dumps({k: d.get(k) for k in ("final", "reranked", "fused")}, ensure_ascii=False)
            return key in payload, len(d.get("final") or [])

        hit_a, n_a = search(ta)
        hit_b, n_b = search(tb)
        hit_1, n_1 = search(None)
        check("D2 A 自己能检索到（证明隔离没把功能关死）", hit_a, f"final={n_a}")
        check("D3 B 检索不到 A 的私有内容", not hit_b, f"final={n_b}")
        check("D4 1 号检索不到 A 的私有内容", not hit_1, f"final={n_1}")

        docs_b = httpx.get(f"{BASE}/knowledge/documents", headers=hdr(tb), timeout=TIMEOUT).json()["data"]
        docs_1 = httpx.get(f"{BASE}/knowledge/documents", timeout=TIMEOUT).json()["data"]
        check("D5 B 的文档列表不含 A 的文档", not any(d["id"] == doc_id for d in docs_b), f"{len(docs_b)} 篇")
        check("D6 1 号的文档列表不含 A 的文档", not any(d["id"] == doc_id for d in docs_1), f"{len(docs_1)} 篇")

        rd = httpx.get(f"{BASE}/knowledge/documents/{doc_id}", headers=hdr(tb), timeout=TIMEOUT)
        check("D7 B 按 id 读 A 的文档返回 404", rd.status_code == 404, f"{rd.status_code}")

        chunks_b = httpx.get(f"{BASE}/knowledge/documents/{doc_id}/chunks", headers=hdr(tb), timeout=TIMEOUT)
        check("D8 B 读 A 的文档分块被拒", chunks_b.status_code == 404, f"{chunks_b.status_code}")

        # ---------------- E. 对话与消息 ----------------
        print("\nE. 对话与消息")
        conv = Conversation(agent_code="planner", title=f"{TAG} A的会话")
        tok = set_current_user(ua)
        try:
            with SessionLocal() as db:
                db.add(conv)
                db.flush()
                m = Message(conversation_id=conv.id, role="user", content=f"{TAG} A的悄悄话")
                db.add(m)
                db.commit()
                cid = conv.id
        finally:
            reset_current_user(tok)

        convs_b = httpx.get(f"{BASE}/conversations?agent=planner", headers=hdr(tb), timeout=TIMEOUT)
        titles_b = [c.get("title") for c in (convs_b.json().get("data") or [])]
        check("E1 B 的会话列表不含 A 的会话", f"{TAG} A的会话" not in titles_b, f"{len(titles_b)} 条")

        read_b = httpx.get(f"{BASE}/conversations/{cid}", headers=hdr(tb), timeout=TIMEOUT)
        check("E2 B 按 id 读 A 的会话返回 404", read_b.status_code == 404, f"{read_b.status_code}")

        # ---------------- F. 后台任务不被误拦 ----------------
        print("\nF. 后台任务不被误拦")
        reset_current_user(set_current_user(None))
        with SessionLocal() as db:
            total_goals = db.scalar(select(func.count(Goal.id)))
            total_chunks = db.scalar(select(func.count(DocChunk.id)))
        check("F1 无上下文时能扫全量（调度器不会失效）", total_goals >= 3, f"目标 {total_goals} 条")
        check("F2 无上下文时能读到全部文档块", total_chunks >= 1, f"块 {total_chunks} 条")

        # ---------------- G. 逃生门 ----------------
        print("\nG. 逃生门 tenant_bypass")
        tok = set_current_user(ua)
        try:
            with SessionLocal() as db:
                own = db.scalar(select(func.count(Goal.id)))
                bypass = db.scalar(
                    select(func.count(Goal.id)).execution_options(tenant_bypass=True)
                )
        finally:
            reset_current_user(tok)
        check("G1 显式 bypass 可跨用户统计", bypass > own, f"自己 {own} / 全库 {bypass}")

        # ---------------- H. 兼容性 ----------------
        print("\nH. 兼容性")
        r = httpx.get(f"{BASE}/goals", timeout=TIMEOUT)
        check("H1 无令牌仍可读 1 号数据", r.status_code == 200 and len(r.json()["data"]) > 0, f"{len(r.json()['data'])} 条")
        r = httpx.get(f"{BASE}/tasks/today", timeout=TIMEOUT)
        check("H2 无令牌任务接口正常", r.status_code == 200, str(r.status_code))
        r = httpx.get(f"{BASE}/agents", timeout=TIMEOUT)
        check("H3 Agent 花名册保持全局可见", r.status_code == 200 and len(r.json()["data"]) >= 5, f"{len(r.json()['data'])} 个")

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
            orphan = conn.execute(text("SELECT COUNT(*) FROM goals WHERE user_id NOT IN (SELECT id FROM users)")).scalar()
        check("I1 测试数据已清理", left == 0, f"残留用户 {left} 个")
        check("I2 没有孤儿数据", orphan == 0, f"孤儿目标 {orphan} 条")

    print("\n" + "=" * 64)
    print(f"通过 {len(passed)} / {len(passed) + len(failed)}")
    if failed:
        print("\n失败项：")
        for item in failed:
            print(f"  - {item}")
        return 1
    print("阶段 3 完成：读写双向隔离，后台任务不受影响。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
