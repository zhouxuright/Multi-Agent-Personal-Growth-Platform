"""多租户改造之后，性能到底掉了多少？

两个问题分开测，因为它们的答案可能相反：

**A. 接口层**：真实并发下 QPS 和延迟长什么样。这是用户能感知的数字。
**B. 过滤层**：`with_loader_criteria` 给每条 SELECT 追加 23 个 `with` 选项，
   单次查询贵了多少微秒。这是根因层面的数字。

为什么必须分开：接口层的数字被业务逻辑（聚合、RAG、序列化）稀释得看不出过滤器的开销，
而只看过滤层的微秒数又会高估——真实请求里一次查询占不到总耗时的 1%。

    cd backend
    .venv\\Scripts\\python scripts/load_test.py                 # 默认 300 请求 / 16 并发
    .venv\\Scripts\\python scripts/load_test.py --n 1000 -c 32

注意：压测会打真实数据库。全部是只读请求，但**不要在生产库上跑**。
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal, engine  # noqa: E402
from app.models import Goal  # noqa: E402
from app.tenancy import reset_current_user, set_current_user  # noqa: E402

BASE = "http://127.0.0.1:8000/api"
TIMEOUT = 60.0

# 只读、覆盖三种典型形状：重聚合 / 列表 / 混合检索
# 检索是 POST（查询词、limit、要不要 LLM 重排都在 body 里），不能拼在 URL 上
ENDPOINTS = [
    ("GET", "/dashboard/overview", None, "看板聚合（最重）"),
    ("GET", "/goals", None, "目标列表"),
    ("POST", "/knowledge/search", {"query": "目标", "limit": 4}, "RAG 混合检索"),
]


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))
    return ordered[idx]


async def hit(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    method: str,
    path: str,
    body: dict | None,
) -> tuple[bool, float]:
    async with sem:
        t0 = time.perf_counter()
        try:
            r = await client.request(method, BASE + path, json=body, timeout=TIMEOUT)
            ok = r.status_code == 200
        except Exception:  # noqa: BLE001
            ok = False
        return ok, (time.perf_counter() - t0) * 1000


async def bench_endpoint(
    method: str, path: str, body: dict | None, total: int, conc: int, client: httpx.AsyncClient
) -> dict:
    sem = asyncio.Semaphore(conc)
    # 预热：第一个请求要建连接池 + 编译语句，算进去会把 p50 拉高
    await hit(client, sem, method, path, body)

    t0 = time.perf_counter()
    results = await asyncio.gather(
        *[hit(client, sem, method, path, body) for _ in range(total)]
    )
    elapsed = time.perf_counter() - t0

    ok = [ms for good, ms in results if good]
    return {
        "path": path,
        "n": total,
        "fail": total - len(ok),
        "qps": len(ok) / elapsed if elapsed else 0.0,
        "p50": statistics.median(ok) if ok else 0.0,
        "p95": pct(ok, 0.95),
        "p99": pct(ok, 0.99),
        "max": max(ok) if ok else 0.0,
    }


def bench_filter(rounds: int) -> dict:
    """同一查询，开/关租户过滤各跑 rounds 次，比单次开销。

    `select(Goal.id)` 只取一列，不实例化对象，所以测到的基本就是
    「语句编译 + 执行」本身，不会被 ORM 对象构造稀释。
    """
    def run(bypass: bool, rounds: int) -> float:
        t0 = time.perf_counter()
        with SessionLocal() as db:
            for _ in range(rounds):
                stmt = select(Goal.id).limit(50)
                if bypass:
                    stmt = stmt.execution_options(tenant_bypass=True)
                db.execute(stmt).all()
        return (time.perf_counter() - t0) / rounds * 1_000_000  # μs/次

    token = set_current_user(1)
    try:
        run(bypass=False, rounds=50)  # 预热：第一次要把语句编出来
        plain_a = run(bypass=True, rounds=rounds)
        filtered = run(bypass=False, rounds=rounds)
        plain_b = run(bypass=True, rounds=rounds)
    finally:
        reset_current_user(token)
    # 跑两遍无过滤取均值：单次测量会被 MySQL 缓冲池预热和调度器 tick 带偏，
    # 一前一后夹住能抵消掉漂移
    plain = (plain_a + plain_b) / 2
    return {"filtered": filtered, "plain": plain, "rounds": rounds}


def count_queries() -> int:
    """数一次看板请求到底发多少条 SELECT。

    直接在进程内调路由函数，用 `before_cursor_execute` 计数——比在服务端
    加临时中间件干净，也不用重启服务。知道这个数，才能把「单条 +258μs」
    换算成「一次请求多花几毫秒」，否则那个微秒数没有意义。
    """
    from sqlalchemy import event as sa_event

    from app.routers.dashboard import overview

    counter = {"n": 0}

    def _count(conn, cursor, statement, params, context, executemany):
        counter["n"] += 1

    sa_event.listen(engine, "before_cursor_execute", _count)
    token = set_current_user(1)
    try:
        with SessionLocal() as db:
            overview(db)
    finally:
        reset_current_user(token)
        sa_event.remove(engine, "before_cursor_execute", _count)
    return counter["n"]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300, help="每个接口的请求数")
    ap.add_argument("-c", "--concurrency", type=int, default=16, help="并发数")
    ap.add_argument("--rounds", type=int, default=2000, help="过滤层对照的循环次数")
    args = ap.parse_args()

    print("=" * 66)
    print(f"多租户压测 · {args.n} 请求 / {args.concurrency} 并发")
    print("=" * 66)

    rows: list[dict] = []
    # trust_env=False 必须加：本机配了 HTTP_PROXY 时 httpx 会把绝对 URL 发给代理，
    # 服务端收到的是 `GET http://127.0.0.1:8000/api/goals` 这种畸形路径，
    # 全部 404——看起来像「接口挂了」，其实是压测脚本自己走错了路
    async with httpx.AsyncClient(trust_env=False) as client:
        for method, path, body, label in ENDPOINTS:
            row = await bench_endpoint(method, path, body, args.n, args.concurrency, client)
            row["label"] = label
            rows.append(row)
            print(
                f"  {label:14} QPS {row['qps']:7.1f}  "
                f"p50 {row['p50']:6.1f}ms  p95 {row['p95']:6.1f}ms  "
                f"失败 {row['fail']}"
            )

    print("\n过滤层开销（同一条 SELECT，开关 tenant_bypass）")
    f = bench_filter(args.rounds)
    delta = f["filtered"] - f["plain"]
    ratio = (f["filtered"] / f["plain"]) if f["plain"] else 0.0
    print(f"  无过滤 {f['plain']:6.1f} μs/次")
    print(f"  有过滤 {f['filtered']:6.1f} μs/次")
    print(f"  差值   {delta:+6.1f} μs/次（{ratio:.2f}×，{f['rounds']} 次循环取均值）")

    total_fail = sum(r["fail"] for r in rows)
    print("\n" + "=" * 66)
    if total_fail:
        print(f"有 {total_fail} 个请求失败——先确认服务是否正常，数字才可信。")
        return 1

    worst = max(rows, key=lambda r: r["p95"])
    nq = count_queries()
    per_req = nq * delta / 1000  # ms
    share = (per_req / worst["p50"] * 100) if worst["p50"] else 0.0
    print(f"一次看板请求会发 {nq} 条 SELECT")
    print(f"过滤总成本 ≈ {per_req:.1f}ms，占该接口 p50（{worst['p50']:.0f}ms）的 {share:.1f}%")
    print(f"最慢接口：{worst['label']} p95 {worst['p95']:.0f}ms（{worst['path']}）")
    if share < 10:
        print(
            f"结论：过滤器单次 {delta:.0f}μs，摊到一次请求约 {per_req:.1f}ms（{share:.1f}%），"
            "被业务逻辑淹没。改造没有引入性能问题。"
        )
    else:
        print(
            f"结论：过滤器占了一次请求的 {share:.1f}%，已经不是噪声——"
            "下一步该按语句实际涉及的 mapper 裁剪 with 选项，而不是继续加缓存。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
