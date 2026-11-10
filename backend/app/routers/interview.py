"""主动访谈接口：让 Agent 主动问，而不是等用户想起来说。

和 `/notifications` 的分工：
- notifications 是「告诉你有问题」，读完就结束了；
- interview 是「问你要怎么处理」，每个选项都绑着真实写入动作。

和 `/conversations` 的分工：
- 对话是用户发起、开放式、多轮；
- 访谈是系统发起、封闭式、一问一答。封闭式才能做到「点一下就闭环」。
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..agents import interview
from ..database import get_db
from ..models import InterviewGap
from ..schemas import (
    Envelope,
    GapAnswerIn,
    GapAnswerOut,
    InterviewGapOut,
    InterviewRefreshOut,
    InterviewStats,
)
from .common import ok

router = APIRouter(prefix="/interview", tags=["interview"])


@router.get("/gaps", response_model=Envelope[list[InterviewGapOut]])
def list_gaps(
    refresh: bool = Query(default=True, description="是否先扫一遍数据缺口"),
    db: Session = Depends(get_db),
):
    """当前待回答的问题。

    默认先 refresh：否则用户可能看到一个已经解决的问题——那是最伤信任的一种 bug。
    """
    if refresh:
        interview.refresh(db)
    rows = interview.pending(db)
    return ok([InterviewGapOut.model_validate(r) for r in rows])


@router.post("/refresh", response_model=Envelope[InterviewRefreshOut])
def refresh_gaps(db: Session = Depends(get_db)):
    """手动重扫：新增缺口、刷新措辞、作废已消失的。"""
    got = interview.refresh(db)
    got["pending"] = len(interview.pending(db))
    return ok(InterviewRefreshOut(**got))


@router.post("/gaps/{gap_id}/answer", response_model=Envelope[GapAnswerOut])
def answer_gap(gap_id: int, body: GapAnswerIn, db: Session = Depends(get_db)):
    """点一个选项，执行它绑定的动作。"""
    gap = db.get(InterviewGap, gap_id)
    if gap is None:
        raise HTTPException(status_code=404, detail="问题不存在")
    if gap.status != "pending":
        # 双击、或者两个标签页同时点，第二次必须明确告诉用户已经处理过了，
        # 而不是默默返回 200 让人以为又执行了一次
        raise HTTPException(status_code=409, detail=f"这个问题已经处理过了（{gap.status}）")
    got, msg = interview.answer(db, gap_id, body.key)
    if got is None:
        raise HTTPException(status_code=400, detail=msg)
    return ok(GapAnswerOut(gap=InterviewGapOut.model_validate(got), message=msg), msg)


@router.post("/gaps/{gap_id}/dismiss", response_model=Envelope[GapAnswerOut])
def dismiss_gap(
    gap_id: int,
    days: int = Query(default=7, ge=1, le=90),
    db: Session = Depends(get_db),
):
    """先放着。不是「忽略」——到点会再来问。"""
    gap = db.get(InterviewGap, gap_id)
    if gap is None:
        raise HTTPException(status_code=404, detail="问题不存在")
    if gap.status != "pending":
        raise HTTPException(status_code=409, detail="这个问题已经处理过了")
    got, msg = interview.dismiss(db, gap_id, days)
    if got is None:
        raise HTTPException(status_code=400, detail=msg)
    return ok(GapAnswerOut(gap=InterviewGapOut.model_validate(got), message=msg), msg)


@router.get("/history", response_model=Envelope[list[InterviewGapOut]])
def gap_history(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """答过和放着的记录。用户要能回看「我当时是怎么处理的」。"""
    return ok([InterviewGapOut.model_validate(r) for r in interview.history(db, limit)])


@router.get("/stats", response_model=Envelope[InterviewStats])
def gap_stats(db: Session = Depends(get_db)):
    return ok(InterviewStats(**interview.stats(db)))
