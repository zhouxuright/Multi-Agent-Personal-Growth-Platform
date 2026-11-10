"""决策日志：把「为什么这么排」留下来。

系统里有一堆自动决策——今天先做哪个任务、一个目标怎么拆、会诊听谁的、
什么时候该插一句话。过去这些决策只有结论没有依据，事后想复盘
「上次那个排法到底对不对」无从下手，因为连当时依据什么都查不到了。

这个模块做四件事：

1. `log()` 写一条决策：结论 + 逐条依据 + 输入快照 + 置信度 + 谁用哪个引擎做的。
2. `mark()` 让用户当下标记采纳 / 否决，于是「我听不听它的」变成可统计的数字。
3. `review()` 隔一段时间再问「当初那个判断，现在看对吗」。
4. `stats()` / `quality()` 分别汇总采纳率和判断质量。

**为什么采纳率和准确率要分开**：这是两件事。
用户可能采纳了一个后来证明错的建议（判断失误），也可能否决了一个其实对的建议
（用户失误）。把两者混成一个数字，既看不出 Agent 靠不靠谱，
也看不出自己该不该更信任它。所以 `outcome` 记「听没听」，`verdict` 记「对不对」。

关键取舍：**依据必须是短句列表，不能是一坨 JSON**。
理由要能直接读出来，否则日志等于没写。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Decision

KINDS: dict[str, str] = {
    "sort": "今日排序",
    "decompose": "目标拆解",
    "consult": "团队会诊",
    "intervene": "主动干预",
    "plan": "计划生成",
}

OUTCOMES = ("pending", "accepted", "rejected", "ignored")

VERDICTS = ("right", "wrong", "mixed")
VERDICT_LABEL = {"right": "判断对了", "wrong": "判断错了", "mixed": "部分对"}

# 各类决策多久之后才值得回看。
# 排序类当天就能验证（做完发现顺序不对），拆解和计划要看两三周才知道，
# 一律设成 14 天会让「待回看」堆一堆其实已经有答案的记录。
REVIEW_DAYS: dict[str, int] = {
    "sort": 3,
    "decompose": 14,
    "consult": 7,
    "intervene": 7,
    "plan": 10,
}
DEFAULT_REVIEW_DAYS = 7

# 置信度校准的分桶边界
BUCKETS: list[tuple[float, float]] = [(0.0, 0.5), (0.5, 0.7), (0.7, 0.9), (0.9, 1.01)]


def next_review_at(kind: str, base: datetime | None = None) -> datetime:
    """按决策类型算出该在什么时候回看。

    单独抽出来是因为除了 `log()`，`trigger._fire()` 也会直接建 Decision
    （它要和通知在同一个事务里提交）。两处各写一份天数迟早会走偏。
    """
    return (base or datetime.now()) + timedelta(days=REVIEW_DAYS.get(kind, DEFAULT_REVIEW_DAYS))


def log(
    db: Session,
    kind: str,
    title: str,
    rationale: list[str] | None = None,
    inputs: dict | None = None,
    confidence: float = 0.6,
    engine: str = "rule",
    agent_code: str = "",
    ref_type: str = "",
    ref_id: int | None = None,
    commit: bool = True,
) -> Decision:
    """写一条决策日志。异常一律吞掉——记日志失败不能拖垮主流程。"""
    try:
        now = datetime.now()
        item = Decision(
            kind=kind,
            title=(title or "")[:200],
            rationale=[str(r)[:300] for r in (rationale or [])][:8],
            inputs=inputs or {},
            confidence=round(max(0.0, min(1.0, confidence)), 2),
            engine=engine,
            agent_code=agent_code,
            ref_type=ref_type,
            ref_id=ref_id,
            review_at=next_review_at(kind, now),
        )
        db.add(item)
        if commit:
            db.commit()
            db.refresh(item)
        else:
            db.flush()
        return item
    except Exception:  # noqa: BLE001
        db.rollback()
        return Decision(kind=kind, title=title, rationale=[], inputs={})


def mark(db: Session, decision_id: int, outcome: str, note: str = "") -> Decision | None:
    """标记采纳与否。outcome 非法时返回 None，交给路由报 400。"""
    if outcome not in OUTCOMES:
        return None
    item = db.get(Decision, decision_id)
    if item is None:
        return None
    item.outcome = outcome
    item.outcome_note = (note or "")[:255]
    item.decided_at = datetime.now()
    db.commit()
    db.refresh(item)
    return item


def review(db: Session, decision_id: int, verdict: str, note: str = "") -> Decision | None:
    """回填事后判断。verdict 非法时返回 None，交给路由报 400。

    允许改判——两周前觉得对的判断，一个月后可能发现是错的，
    这时候应该改，而不是锁死第一次的结论。
    传空字符串表示撤销回看（标错了想退回未回看状态），
    有撤销才敢放心地点，否则手滑一次就永久污染准确率。
    """
    if verdict not in VERDICTS and verdict != "":
        return None
    item = db.get(Decision, decision_id)
    if item is None:
        return None
    item.verdict = verdict
    item.verdict_note = (note or "")[:255] if verdict else ""
    item.reviewed_at = datetime.now() if verdict else None
    db.commit()
    db.refresh(item)
    return item


def due(db: Session, limit: int = 20) -> list[Decision]:
    """到期待回看、还没回看的决策。按应回看时间正序——拖最久的排最前。"""
    stmt = (
        select(Decision)
        .where(Decision.reviewed_at.is_(None), Decision.review_at.is_not(None))
        .where(Decision.review_at <= datetime.now())
        .order_by(Decision.review_at.asc())
        .limit(max(1, min(limit, 100)))
    )
    return list(db.scalars(stmt).all())


def backfill(db: Session, days: int = 90) -> int:
    """给没有 `review_at` 的老记录补一个。

    这个功能是后加的，之前的记录都没有回看时间。不补的话「待回看」
    永远空着，等于功能没上线。只补最近 90 天，再早的记录没人会去看。
    """
    since = datetime.now() - timedelta(days=days)
    rows = list(
        db.scalars(
            select(Decision).where(Decision.review_at.is_(None), Decision.created_at >= since)
        ).all()
    )
    for item in rows:
        base = item.created_at or datetime.now()
        item.review_at = base + timedelta(days=REVIEW_DAYS.get(item.kind, DEFAULT_REVIEW_DAYS))
    if rows:
        db.commit()
    return len(rows)


def stats(db: Session, days: int = 30) -> dict:
    """采纳率统计：整体 + 按类型 + 按 Agent。

    分母只算「已经表过态」的（accepted + rejected），
    pending 混进去会把采纳率稀释成一个没意义的低数字。
    """
    since = datetime.now() - timedelta(days=max(1, days))
    rows = db.execute(
        select(Decision.kind, Decision.agent_code, Decision.outcome, func.count(Decision.id))
        .where(Decision.created_at >= since)
        .group_by(Decision.kind, Decision.agent_code, Decision.outcome)
    ).all()

    def blank() -> dict:
        return {"total": 0, "accepted": 0, "rejected": 0, "pending": 0, "ignored": 0, "rate": 0.0}

    overall = blank()
    by_kind: dict[str, dict] = {}
    by_agent: dict[str, dict] = {}

    for kind, agent, outcome, count in rows:
        c = int(count)
        for bucket in (overall, by_kind.setdefault(kind, blank()), by_agent.setdefault(agent or "-", blank())):
            bucket["total"] += c
            if outcome in ("accepted", "rejected", "pending", "ignored"):
                bucket[outcome] += c

    def rate(b: dict) -> dict:
        judged = b["accepted"] + b["rejected"]
        b["rate"] = round(b["accepted"] / judged * 100, 1) if judged else 0.0
        b["judged"] = judged
        return b

    rate(overall)
    for b in by_kind.values():
        rate(b)
    for b in by_agent.values():
        rate(b)

    return {
        "days": days,
        "overall": overall,
        "by_kind": [
            {"kind": k, "label": KINDS.get(k, k), **v}
            for k, v in sorted(by_kind.items(), key=lambda kv: -kv[1]["total"])
        ],
        "by_agent": [
            {"agent_code": k, **v} for k, v in sorted(by_agent.items(), key=lambda kv: -kv[1]["total"])
        ],
    }


def quality(db: Session, days: int = 90) -> dict:
    """判断质量：回看了多少、对了多少、置信度和实际准确率是否匹配。

    `accuracy` 把 mixed 算半对：判「部分对」等于承认自己只看到了部分因果，
    直接当错会低估，直接当对会高估。
    """
    since = datetime.now() - timedelta(days=max(1, days))
    rows = list(db.scalars(select(Decision).where(Decision.created_at >= since)).all())

    reviewed = [d for d in rows if d.reviewed_at is not None and d.verdict]
    pending = [d for d in rows if d.reviewed_at is None and d.review_at is not None]
    now = datetime.now()
    due_count = sum(1 for d in pending if d.review_at and d.review_at <= now)

    right = sum(1 for d in reviewed if d.verdict == "right")
    wrong = sum(1 for d in reviewed if d.verdict == "wrong")
    mixed = sum(1 for d in reviewed if d.verdict == "mixed")
    total = len(reviewed)
    accuracy = round((right + mixed * 0.5) / total * 100, 1) if total else 0.0

    # 置信度校准：说自己有 80% 把握的那些，实际对了几成。
    # 如果 0.9 以上那档的准确率反而不如 0.5-0.7 那档，说明置信度是拍出来的。
    calibration = []
    for low, high in BUCKETS:
        group = [d for d in reviewed if low <= (d.confidence or 0) < high]
        n = len(group)
        r = sum(1 for d in group if d.verdict == "right")
        m = sum(1 for d in group if d.verdict == "mixed")
        calibration.append(
            {
                "low": low,
                "high": round(high, 2) if high <= 1 else 1.0,
                "label": f"{int(low * 100)}-{int(min(high, 1.0) * 100)}%",
                "total": n,
                "right": r,
                "mixed": m,
                "accuracy": round((r + m * 0.5) / n * 100, 1) if n else 0.0,
            }
        )

    by_kind: dict[str, dict] = {}
    for d in reviewed:
        b = by_kind.setdefault(
            d.kind,
            {
                "kind": d.kind,
                "label": KINDS.get(d.kind, d.kind),
                "total": 0,
                "right": 0,
                "wrong": 0,
                "mixed": 0,
            },
        )
        b["total"] += 1
        if d.verdict in ("right", "wrong", "mixed"):
            b[d.verdict] += 1
    for b in by_kind.values():
        b["accuracy"] = round((b["right"] + b["mixed"] * 0.5) / b["total"] * 100, 1) if b["total"] else 0.0

    return {
        "days": days,
        "reviewed": total,
        "due": due_count,
        "pending": len(pending),
        "right": right,
        "wrong": wrong,
        "mixed": mixed,
        "accuracy": accuracy,
        "coverage": round(total / (total + due_count) * 100, 1) if (total + due_count) else 0.0,
        "calibration": calibration,
        "by_kind": sorted(by_kind.values(), key=lambda kv: -kv["total"]),
    }


def timeline(
    db: Session,
    kind: str = "",
    outcome: str = "",
    limit: int = 50,
) -> list[Decision]:
    stmt = select(Decision).order_by(Decision.id.desc()).limit(max(1, min(limit, 200)))
    if kind:
        stmt = stmt.where(Decision.kind == kind)
    if outcome:
        stmt = stmt.where(Decision.outcome == outcome)
    return list(db.scalars(stmt).all())
