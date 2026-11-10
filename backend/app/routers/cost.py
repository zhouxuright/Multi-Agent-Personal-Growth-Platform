"""成本与降级看板接口。

和 `/quality` 的分工：quality 看的是「输出质量」（引用率、采纳率、决策准确率），
这里看的是「运行成本」——花了多少钱、降级了几次、哪个 Agent 最贵。
两件事必须分开看：一个 Agent 可以质量很高但贵得离谱，也可以很便宜但一直在降级。
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..agents import costwatch
from ..database import get_db
from ..schemas import Envelope
from .common import ok

router = APIRouter(prefix="/cost", tags=["cost"])


@router.get("/summary", response_model=Envelope[dict])
def cost_summary(days: int = Query(default=7, ge=1, le=90), db: Session = Depends(get_db)):
    """总账 + 按天趋势 + 按 Agent 排行 + 降级原因。"""
    got = costwatch.summary(db, days)
    # 老库的历史记录没有 token 字段，说清楚有多少条是空账，
    # 免得用户以为「成本一直是 0」是功能坏了
    got["legacy_blank"] = costwatch.backfill_missing(db)
    return ok(got)


@router.get("/recent", response_model=Envelope[list])
def cost_recent(limit: int = Query(default=30, ge=1, le=200), db: Session = Depends(get_db)):
    """最近调用明细。聚合看不出单条异常，排查还是要逐条看。"""
    return ok(costwatch.recent(db, limit))
