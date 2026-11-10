"""决策日志：看历史决策、标采纳与否、隔段时间回填「当初那个判断对不对」。

这个模块的接口很少，但它是「Agent 到底靠不靠谱」从感觉变成数字的唯一入口。
采纳率和准确率分开统计——听不听它的，和它对不对，是两件事。
"""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..agents import decision as dec
from ..agents.registry import AGENT_MAP
from ..database import get_db
from ..models import Decision
from ..schemas import (
    DecisionMarkIn,
    DecisionOut,
    DecisionQualityOut,
    DecisionReviewIn,
    DecisionStatsOut,
    Envelope,
)
from .common import ok

router = APIRouter(prefix="/decisions", tags=["decisions"])


def _to_out(item: Decision) -> DecisionOut:
    out = DecisionOut.model_validate(item)
    out.kind_label = dec.KINDS.get(item.kind, item.kind)
    out.agent_name = AGENT_MAP.get(item.agent_code, {}).get("name", item.agent_code or "-")
    out.verdict_label = dec.VERDICT_LABEL.get(item.verdict, "")
    out.review_due = bool(
        item.reviewed_at is None and item.review_at is not None and item.review_at <= datetime.now()
    )
    return out


@router.get("", response_model=Envelope[list[DecisionOut]])
def list_decisions(
    kind: str = "",
    outcome: str = "",
    limit: int = 50,
    db: Session = Depends(get_db),
):
    items = dec.timeline(db, kind=kind, outcome=outcome, limit=limit)
    return ok([_to_out(i) for i in items])


@router.get("/stats", response_model=Envelope[DecisionStatsOut])
def decision_stats(days: int = 30, db: Session = Depends(get_db)):
    data = dec.stats(db, days=max(1, min(days, 365)))
    return ok(DecisionStatsOut(**data))


@router.get("/quality", response_model=Envelope[DecisionQualityOut])
def decision_quality(days: int = 90, db: Session = Depends(get_db)):
    """判断质量：回看覆盖度、准确率、置信度校准。"""
    data = dec.quality(db, days=max(1, min(days, 365)))
    return ok(DecisionQualityOut(**data))


@router.get("/due", response_model=Envelope[list[DecisionOut]])
def due_reviews(limit: int = 20, db: Session = Depends(get_db)):
    """到期待回看、还没回填的决策。"""
    return ok([_to_out(i) for i in dec.due(db, limit=max(1, min(limit, 100)))])


@router.get("/kinds", response_model=Envelope[list[dict]])
def list_kinds():
    return ok([{"key": k, "label": v} for k, v in dec.KINDS.items()])


@router.get("/{decision_id}", response_model=Envelope[DecisionOut])
def get_decision(decision_id: int, db: Session = Depends(get_db)):
    item = db.get(Decision, decision_id)
    if item is None:
        raise HTTPException(404, "决策记录不存在")
    return ok(_to_out(item))


@router.post("/{decision_id}/mark", response_model=Envelope[DecisionOut])
def mark_decision(decision_id: int, payload: DecisionMarkIn, db: Session = Depends(get_db)):
    item = dec.mark(db, decision_id, payload.outcome, payload.note)
    if item is None:
        exists = db.get(Decision, decision_id)
        if exists is None:
            raise HTTPException(404, "决策记录不存在")
        raise HTTPException(400, f"outcome 只能是 {'/'.join(dec.OUTCOMES)}")
    label = {"accepted": "已标记为采纳", "rejected": "已标记为否决", "ignored": "已标记为忽略"}.get(
        payload.outcome, "已更新"
    )
    return ok(_to_out(item), label)


@router.post("/{decision_id}/review", response_model=Envelope[DecisionOut])
def review_decision(decision_id: int, payload: DecisionReviewIn, db: Session = Depends(get_db)):
    """事后回看：当初那个判断，现在看是对的、错的，还是只对了一部分。

    `verdict` 传空字符串表示撤销回看，退回未回看状态。
    """
    item = dec.review(db, decision_id, payload.verdict, payload.note)
    if item is None:
        exists = db.get(Decision, decision_id)
        if exists is None:
            raise HTTPException(404, "决策记录不存在")
        raise HTTPException(400, f"verdict 只能是 {'/'.join(dec.VERDICTS)}，或空字符串表示撤销")
    label = (
        f"已记下：{dec.VERDICT_LABEL.get(payload.verdict, payload.verdict)}"
        if payload.verdict
        else "已撤销回看"
    )
    return ok(_to_out(item), label)


@router.delete("/{decision_id}", response_model=Envelope[dict])
def delete_decision(decision_id: int, db: Session = Depends(get_db)):
    item = db.get(Decision, decision_id)
    if item is None:
        raise HTTPException(404, "决策记录不存在")
    db.delete(item)
    db.commit()
    return ok({"deleted": decision_id}, "已删除")
