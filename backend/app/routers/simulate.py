"""What-if 沙盘接口：按历史速率外推不同投入水平下的结果。

和 `/dashboard/overview` 的分工：
- overview 是「现在是什么样」，实时算，只陈述事实；
- 沙盘是「如果改成这样会怎么样」，带假设、带对照组、带免责说明。

沙盘永远不改数据，只读。它是整个系统里唯一一个纯假设性的模块，
所以返回值里必须带 `caveat`——不写清楚「这是线性外推」，
用户会把它当成预测，然后据此做一个不现实的承诺。
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..agents import simulate
from ..database import get_db
from ..schemas import Envelope, SimulateIn, SimulateSolveIn
from .common import ok

router = APIRouter(prefix="/simulate", tags=["simulate"])


@router.get("/baseline", response_model=Envelope[dict])
def baseline(db: Session = Depends(get_db)):
    """当前真实速率。调参数之前先看这个，否则不知道该从哪调起。"""
    got = simulate.rates(db)
    got["caveat"] = simulate.CAVEAT
    return ok(got)


@router.post("/run", response_model=Envelope[dict])
def run(body: SimulateIn, db: Session = Depends(get_db)):
    """跑一次假设。同时返回「什么都不改」的对照组，前端并排显示差值。"""
    return ok(simulate.project(db, body.model_dump()))


@router.post("/solve", response_model=Envelope[dict])
def solve(body: SimulateSolveIn, db: Session = Depends(get_db)):
    """反向求解：想把某维度做到 X 分，需要多投多少。

    和 `/run` 的区别：`/run` 是「给投入 → 看结果」，这里是「给目标 → 要投入」。
    目标不可达时不会硬凑一个数字，而是返回天花板和卡住的那一项。
    """
    return ok(simulate.solve(db, body.model_dump()))
