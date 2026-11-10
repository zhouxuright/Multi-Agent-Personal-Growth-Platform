"""成本 / 延迟 / 降级看板：让「跑这个系统要花多少钱」变成可查的数字。

## 为什么这个模块值得单独存在

平台早就有 `agent_runs`，也一直在记 `engine`（rule / llm）和 `latency_ms`。
但从来没人算过两件事：**花了多少**、**降级了几次**。

于是出现一种很典型的自我感觉良好：界面上一片绿，每个请求都 200，
实际上模型可能在十分钟前就因为超时全部退回规则引擎了——
用户拿到的建议质量掉了一档，但没有任何地方会告诉他。

## 降级率不能靠 `engine` 反推

直觉做法是「`engine == 'rule'` 就算降级」，这是错的。事件触发、定时推送、
工具执行这些路径**本来就不打算用模型**，它们用规则是设计如此，不是失败。
按 `engine` 反推会把降级率算到十倍以上，然后你会去修一个不存在的问题。

所以判定必须来自「尝试过但没有成功」这个事实本身，
也就是 `llm.record_failure()` 的计数，落到 `agent_runs.degraded`。

## 钱是估算，不是账单

单价来自配置（`LLM_PRICE_IN` / `LLM_PRICE_OUT`），换 provider 必须改。
看板上的金额和真实账单必然有偏差，所以返回值里带 `price_note`——
**错的钱比没有钱更糟**，至少要让用户知道这是按什么价算的。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Agent, AgentRun

# 默认观察窗口
DEFAULT_DAYS = 7


def _since(days: int) -> datetime:
    return datetime.combine(date.today() - timedelta(days=days - 1), datetime.min.time())


def _pct(part: int, total: int) -> float:
    return round(part / total, 4) if total else 0.0


def _p95(values: list[int]) -> int:
    """P95 延迟。平均延迟会被大量 0ms 的规则调用稀释，
    看不出「偶尔有请求卡 40 秒」这种真正影响体验的问题。"""
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(len(ordered) * 0.95))
    return int(ordered[idx])


def summary(db: Session, days: int = DEFAULT_DAYS) -> dict:
    """一段时间内的总账 + 按天趋势 + 按 Agent 排行。"""
    days = max(1, min(90, days))
    start = _since(days)
    runs = db.scalars(select(AgentRun).where(AgentRun.created_at >= start)).all()

    total = len(runs)
    tokens_in = sum(r.tokens_in or 0 for r in runs)
    tokens_out = sum(r.tokens_out or 0 for r in runs)
    cost = sum(r.cost_cny or 0 for r in runs)
    degraded = [r for r in runs if r.degraded]
    llm_runs = [r for r in runs if r.engine == "llm"]

    # 按天：成本曲线。日期用字符串，前端直接当 x 轴标签
    by_day: dict[str, dict] = {}
    for r in runs:
        key = r.created_at.strftime("%m-%d")
        row = by_day.setdefault(
            key, {"day": key, "runs": 0, "cost": 0.0, "tokens": 0, "degraded": 0, "latency": []}
        )
        row["runs"] += 1
        row["cost"] += r.cost_cny or 0
        row["tokens"] += (r.tokens_in or 0) + (r.tokens_out or 0)
        row["degraded"] += 1 if r.degraded else 0
        row["latency"].append(r.latency_ms or 0)

    trend = []
    for key in sorted(by_day):
        row = by_day[key]
        trend.append(
            {
                "day": row["day"],
                "runs": row["runs"],
                "cost": round(row["cost"], 6),
                "tokens": row["tokens"],
                "degraded": row["degraded"],
                "avg_latency": int(sum(row["latency"]) / len(row["latency"])) if row["latency"] else 0,
            }
        )

    # 按 Agent：谁最贵、谁最不稳。花得多但降级率也高的，就是该优化的那个
    labels = {a.code: a.name for a in db.scalars(select(Agent)).all()}
    by_agent: dict[str, dict] = {}
    for r in runs:
        code = r.agent_code or "system"
        row = by_agent.setdefault(
            code,
            {
                "agent_code": code,
                "name": labels.get(code, code),
                "runs": 0,
                "cost": 0.0,
                "tokens": 0,
                "degraded": 0,
                "latency": [],
            },
        )
        row["runs"] += 1
        row["cost"] += r.cost_cny or 0
        row["tokens"] += (r.tokens_in or 0) + (r.tokens_out or 0)
        row["degraded"] += 1 if r.degraded else 0
        row["latency"].append(r.latency_ms or 0)

    agents = [
        {
            "agent_code": row["agent_code"],
            "name": row["name"],
            "runs": row["runs"],
            "cost": round(row["cost"], 6),
            "tokens": row["tokens"],
            "degraded": row["degraded"],
            "degrade_rate": _pct(row["degraded"], row["runs"]),
            "avg_latency": int(sum(row["latency"]) / len(row["latency"])) if row["latency"] else 0,
        }
        for row in by_agent.values()
    ]
    agents.sort(key=lambda x: (-x["cost"], -x["runs"]))

    # 引擎分布：一眼看出「现在到底有多少活是模型干的」
    engines: dict[str, int] = {}
    for r in runs:
        engines[r.engine or "rule"] = engines.get(r.engine or "rule", 0) + 1

    all_latency = [r.latency_ms or 0 for r in runs]
    # 降级原因按出现频次排，前端只显示前三条——原因字符串里带异常类名，
    # 同类失败会聚成一条，比逐条罗列有用
    reasons: dict[str, int] = {}
    for r in degraded:
        key = (r.degrade_reason or "未记录原因")[:60]
        reasons[key] = reasons.get(key, 0) + 1

    return {
        "window_days": days,
        "total": {
            "runs": total,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "tokens": tokens_in + tokens_out,
            "cost": round(cost, 6),
            "cost_per_run": round(cost / total, 8) if total else 0.0,
            "degraded": len(degraded),
            "degrade_rate": _pct(len(degraded), total),
            "llm_runs": len(llm_runs),
            "llm_rate": _pct(len(llm_runs), total),
            "avg_latency": int(sum(all_latency) / len(all_latency)) if all_latency else 0,
            "p95_latency": _p95(all_latency),
        },
        "engines": engines,
        "trend": trend,
        "agents": agents,
        "degrade_reasons": [
            {"reason": k, "count": v}
            for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])[:5]
        ],
        "price_note": (
            f"按输入 ¥{settings.LLM_PRICE_IN}/百万 token、输出 ¥{settings.LLM_PRICE_OUT}/百万 token 估算，"
            "不是真实账单。换 provider 记得改 .env 里的 LLM_PRICE_IN / LLM_PRICE_OUT。"
        ),
        "llm_enabled": settings.llm_enabled,
        "model": settings.LLM_MODEL if settings.llm_enabled else "",
    }


def recent(db: Session, limit: int = 30) -> list[dict]:
    """最近的调用明细。看板给的是聚合，排查问题还是要看单条。"""
    rows = db.scalars(select(AgentRun).order_by(AgentRun.id.desc()).limit(max(1, min(200, limit)))).all()
    labels = {a.code: a.name for a in db.scalars(select(Agent)).all()}
    return [
        {
            "id": r.id,
            "agent_code": r.agent_code,
            "name": labels.get(r.agent_code, r.agent_code),
            "trigger": r.trigger_event,
            "engine": r.engine,
            "tokens_in": r.tokens_in or 0,
            "tokens_out": r.tokens_out or 0,
            "cost": round(r.cost_cny or 0, 8),
            "degraded": bool(r.degraded),
            "degrade_reason": r.degrade_reason or "",
            "latency_ms": r.latency_ms or 0,
            "created_at": r.created_at.isoformat(timespec="seconds"),
        }
        for r in rows
    ]


def backfill_missing(db: Session) -> int:
    """老数据的 token 是 0（列是后加的）。这里不编造数字，只把「引擎是 llm 但
    token 为 0」的条数统计出来，让用户知道有多少历史账是空的。"""
    return int(
        db.scalar(
            select(func.count(AgentRun.id)).where(
                AgentRun.engine == "llm", AgentRun.tokens_in == 0, AgentRun.tokens_out == 0
            )
        )
        or 0
    )
