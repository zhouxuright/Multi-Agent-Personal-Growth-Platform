"""自我反思接口：跑一次反思、看历史版本、回滚。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..agents import reflection as refl
from ..agents.registry import AGENT_MAP
from ..database import get_db
from ..schemas import (
    Envelope,
    ReflectionOut,
    ReflectionRunIn,
    ReflectionStatsOut,
)
from .common import ok

router = APIRouter(prefix="/reflections", tags=["reflections"])


@router.get("/summary", response_model=Envelope[ReflectionStatsOut])
def reflections_summary(db: Session = Depends(get_db)):
    """每个 Agent 当前生效的是第几版经验。放前面，避免被 /{id} 吃掉。"""
    return ok(ReflectionStatsOut(**refl.summary(db)))


@router.get("/active/{code}", response_model=Envelope[ReflectionOut | None])
def active_reflection(code: str, db: Session = Depends(get_db)):
    if code not in AGENT_MAP:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {code}")
    item = refl.active(db, code)
    return ok(ReflectionOut.model_validate(item) if item else None)


@router.get("", response_model=Envelope[list[ReflectionOut]])
def list_reflections(
    agent_code: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=200),
    db: Session = Depends(get_db),
):
    items = refl.history(db, agent_code, limit)
    return ok([ReflectionOut.model_validate(r) for r in items])


@router.post("/run", response_model=Envelope[ReflectionOut])
def run_reflection(body: ReflectionRunIn, db: Session = Depends(get_db)):
    """让 Agent 复盘自己这段时间的表现，产出新一版经验。

    上一版会自动降级为 superseded —— 经验必须能被新证据推翻，
    否则一条早期写歪的经验会永远生效。
    """
    if body.agent_code not in AGENT_MAP:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {body.agent_code}")
    item = refl.generate(db, body.agent_code, days=body.window_days, use_llm=body.use_llm)
    msg = f"{body.agent_code} 反思完成，第 {item.version} 版，{len(item.lessons or [])} 条经验"
    return ok(ReflectionOut.model_validate(item), msg)


@router.post("/{reflection_id}/rollback", response_model=Envelope[ReflectionOut | None])
def rollback_reflection(reflection_id: int, db: Session = Depends(get_db)):
    """回滚到上一版。当前版标记 rolled_back，上一版重新生效。"""
    cur = db.get(refl.Reflection, reflection_id)
    if cur is None:
        raise HTTPException(status_code=404, detail="反思记录不存在")
    item = refl.rollback(db, reflection_id)
    return ok(ReflectionOut.model_validate(item) if item else None, "已回滚")
