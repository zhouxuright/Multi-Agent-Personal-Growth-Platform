"""团队会诊：一个问题拆给 2-3 位 Agent，各给一段判断，再由主责 Agent 汇总。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.registry import AGENT_MAP
from ..agents.team import ANGLE, MAX_MEMBERS, pick_members, solve
from ..database import get_db
from ..models import Agent, AgentRun
from ..schemas import Envelope, TeamSolveIn, TeamSolveOut
from .common import ok

router = APIRouter(prefix="/team", tags=["team"])


@router.get("/roster", response_model=Envelope[list[dict]])
def roster(db: Session = Depends(get_db)):
    """可选成员：谁擅长哪一块，前端用来做手动选人。"""
    agents = db.scalars(select(Agent).order_by(Agent.id)).all()
    return ok(
        [
            {
                "code": a.code,
                "name": a.name,
                "role": a.role,
                "emoji": a.emoji,
                "color": a.color,
                "angle": ANGLE.get(a.code, a.domain),
            }
            for a in agents
        ]
    )


@router.get("/preview", response_model=Envelope[dict])
def preview(question: str = Query(min_length=1, max_length=500)):
    """不调用模型，先看会叫上哪几位（省得白等一次）。"""
    primary, members, reason = pick_members(question)
    return ok(
        {
            "primary": primary,
            "members": [
                {
                    "code": c,
                    "name": AGENT_MAP.get(c, {}).get("name", c),
                    "emoji": AGENT_MAP.get(c, {}).get("emoji", "🤖"),
                    "angle": ANGLE.get(c, ""),
                }
                for c in members
            ],
            "reason": reason,
            "max_members": MAX_MEMBERS,
        }
    )


@router.post("/solve", response_model=Envelope[TeamSolveOut])
def team_solve(body: TeamSolveIn, db: Session = Depends(get_db)):
    try:
        result = solve(db, body.question, body.agents)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(result, f"{len(result['members'])} 位 Agent 已会诊")


@router.get("/runs", response_model=Envelope[list[dict]])
def team_runs(limit: int = Query(default=10, ge=1, le=50), db: Session = Depends(get_db)):
    """历史会诊记录，前端可以回看当时各方怎么说。"""
    runs = db.scalars(
        select(AgentRun)
        .where(AgentRun.trigger_event == "team.solve")
        .order_by(AgentRun.id.desc())
        .limit(limit)
    ).all()
    return ok(
        [
            {
                "id": r.id,
                "question": (r.actions or {}).get("question", r.input_summary),
                "synthesis": (r.actions or {}).get("synthesis", r.output_text),
                "members": (r.actions or {}).get("members", []),
                "agent_code": r.agent_code,
                "agent_name": AGENT_MAP.get(r.agent_code, {}).get("name", r.agent_code),
                "latency_ms": r.latency_ms,
                "created_at": r.created_at.isoformat(),
            }
            for r in runs
        ]
    )
