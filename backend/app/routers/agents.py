"""Agent 相关接口：花名册、执行、执行记录、长期记忆。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..agents import memory as mem
from ..agents import memory_health as mh
from ..agents.memory_health import resolve as resolve_memory_conflict
from ..agents.orchestrator import emit_event, run_agent
from ..agents.registry import AGENT_MAP
from ..database import get_db
from ..models import Agent, AgentRun, Memory
from ..schemas import (
    AgentOut,
    AgentRunOut,
    AgentRunRequest,
    Envelope,
    MemoryChainOut,
    MemoryCreate,
    MemoryHealth,
    MemoryOut,
    MemoryResolveIn,
    MemoryUpdate,
)
from .common import agent_outs, ok

router = APIRouter(tags=["agents"])


@router.get("/agents", response_model=Envelope[list[AgentOut]])
def list_agents(db: Session = Depends(get_db)):
    agents = db.scalars(select(Agent).order_by(Agent.id)).all()
    # total_runs 是全站累计，这里换成本用户的
    return ok(agent_outs(db, list(agents)))


@router.get("/agents/{code}", response_model=Envelope[AgentOut])
def get_agent(code: str, db: Session = Depends(get_db)):
    agent = db.scalar(select(Agent).where(Agent.code == code))
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {code}")
    return ok(agent_outs(db, [agent])[0])


@router.post("/agents/{code}/run", response_model=Envelope[AgentRunOut])
def execute_agent(code: str, body: AgentRunRequest, db: Session = Depends(get_db)):
    agent = db.scalar(select(Agent).where(Agent.code == code))
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {code}")
    run = run_agent(db, code, message=body.message, trigger=body.trigger_event)
    emit_event(
        db,
        "agent.run",
        f"{agent.name}（{agent.role}）完成一次推理",
        source=code,
        payload={"agent": code, "engine": run.engine, "latency_ms": run.latency_ms},
    )
    return ok(AgentRunOut.model_validate(run))


@router.get("/agents/{code}/runs", response_model=Envelope[list[AgentRunOut]])
def agent_runs(
    code: str,
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    runs = db.scalars(
        select(AgentRun)
        .where(AgentRun.agent_code == code)
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(limit)
    ).all()
    return ok([AgentRunOut.model_validate(r) for r in runs])


@router.get("/agents/{code}/memories", response_model=Envelope[list[MemoryOut]])
def agent_memories(
    code: str,
    limit: int = Query(default=40, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """该 Agent 的记忆视图：私有记忆 + 所有 Agent 共享的全局约束。

    只返回 active —— 归档是软删除，抽屉里再显示出来就等于没删，
    用户会以为体检没生效。
    """
    memories = db.scalars(
        select(Memory)
        .where(
            Memory.status == mem.ACTIVE,
            or_(Memory.agent_code == code, Memory.scope == mem.GLOBAL),
        )
        .order_by(Memory.scope.asc(), Memory.importance.desc(), Memory.id.desc())
        .limit(limit)
    ).all()
    return ok([MemoryOut.model_validate(m) for m in memories])


@router.get("/runs", response_model=Envelope[list[AgentRunOut]])
def all_runs(
    limit: int = Query(default=30, ge=1, le=200),
    db: Session = Depends(get_db),
):
    runs = db.scalars(
        select(AgentRun).order_by(AgentRun.created_at.desc(), AgentRun.id.desc()).limit(limit)
    ).all()
    return ok([AgentRunOut.model_validate(r) for r in runs])


@router.get("/memories", response_model=Envelope[list[MemoryOut]])
def all_memories(
    scope: str | None = Query(default=None, description="global / agent，留空返回全部"),
    agent_code: str | None = Query(default=None),
    status: str = Query(default="active", description="active / archived / superseded / all"),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    stmt = select(Memory).order_by(Memory.importance.desc(), Memory.id.desc()).limit(limit)
    if scope in (mem.GLOBAL, mem.AGENT):
        stmt = stmt.where(Memory.scope == scope)
    if agent_code:
        stmt = stmt.where(Memory.agent_code == agent_code)
    if status in (mem.ACTIVE, mem.ARCHIVED, mem.SUPERSEDED):
        stmt = stmt.where(Memory.status == status)
    return ok([MemoryOut.model_validate(m) for m in db.scalars(stmt).all()])


@router.get("/memories/{memory_id}/chain", response_model=Envelope[MemoryChainOut])
def memory_chain(memory_id: int, db: Session = Depends(get_db)):
    """一条记忆的口径链：从最早到最新。

    「住北京 → 搬到杭州」这种更新，删掉旧的就查不到历史了，
    留链才能回答「我什么时候改的口径」。
    """
    item = db.get(Memory, memory_id)
    if item is None:
        raise HTTPException(status_code=404, detail="记忆不存在")
    values = mem.chain(db, memory_id)
    current = next((m for m in values if m.status == mem.ACTIVE), values[-1] if values else None)
    return ok(
        MemoryChainOut(
            slot=item.slot or "",
            values=[MemoryOut.model_validate(m) for m in values],
            current_id=current.id if current else None,
        )
    )


@router.get("/memories/superseded", response_model=Envelope[list[MemoryOut]])
def superseded_memories(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """被新事实取代的旧记忆。前端用它画「改过哪些口径」。

    同一个槽位可能被改过多次（北京 → 杭州 → 上海），链上每一节都是 superseded。
    全返回的话列表里会出现三条说同一件事，所以按槽位只留最近一次变更，
    完整历史点开覆盖链看。
    """
    items = db.scalars(
        select(Memory)
        .where(Memory.status == mem.SUPERSEDED)
        .order_by(Memory.superseded_at.desc(), Memory.id.desc())
        .limit(limit * 4)
    ).all()
    seen: set[str] = set()
    out: list[Memory] = []
    for m in items:
        key = m.slot or f"id:{m.id}"
        if key in seen:
            continue
        seen.add(key)
        out.append(m)
        if len(out) >= limit:
            break
    return ok([MemoryOut.model_validate(m) for m in out])


@router.post("/memories", response_model=Envelope[MemoryOut])
def create_memory(body: MemoryCreate, db: Session = Depends(get_db)):
    """手工写入一条记忆。scope=global 会立刻被所有 Agent 读到。"""
    if body.agent_code and body.agent_code not in AGENT_MAP:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {body.agent_code}")
    try:
        item = mem.remember(
            db,
            body.agent_code,
            body.content,
            scope=body.scope,
            importance=body.importance,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(MemoryOut.model_validate(item), "记忆已保存")


@router.patch("/memories/{memory_id}", response_model=Envelope[MemoryOut])
def update_memory(memory_id: int, body: MemoryUpdate, db: Session = Depends(get_db)):
    item = db.get(Memory, memory_id)
    if item is None:
        raise HTTPException(status_code=404, detail="记忆不存在")
    if body.content is not None:
        text = body.content.strip()
        if len(text) < 2:
            raise HTTPException(status_code=422, detail="记忆内容太短")
        item.content = text[:500]
    if body.scope in (mem.GLOBAL, mem.AGENT):
        item.scope = body.scope
    if body.importance is not None:
        item.importance = max(0.0, min(1.0, float(body.importance)))
    db.commit()
    db.refresh(item)
    return ok(MemoryOut.model_validate(item), "已更新")


@router.delete("/memories/{memory_id}", response_model=Envelope[dict])
def delete_memory(memory_id: int, db: Session = Depends(get_db)):
    item = db.get(Memory, memory_id)
    if item is None:
        raise HTTPException(status_code=404, detail="记忆不存在")
    db.delete(item)
    db.commit()
    return ok({"deleted": memory_id}, "记忆已遗忘")


# ---------------------------------------------------------------- 记忆体检（E）
@router.get("/memories/health", response_model=Envelope[MemoryHealth])
def memory_health_report(db: Session = Depends(get_db)):
    """体检：重复 / 矛盾 / 噪声三类问题，附带一个 0-100 的健康分。"""
    return ok(MemoryHealth(**mh.scan(db)))


@router.post("/memories/health/resolve", response_model=Envelope[dict])
def resolve_memory_health(body: MemoryResolveIn, db: Session = Depends(get_db)):
    """裁决一组记忆。默认软删除，点错了还能捞回来。"""
    try:
        result = resolve_memory_conflict(
            db,
            action=body.action,
            keep_id=body.keep_id,
            drop_ids=body.drop_ids,
            merged=body.merged,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    label = {"keep": "已保留一条", "merge": "已合并", "delete": "已删除", "archive_noise": "已归档"}
    return ok(result, label.get(body.action, "已处理"))


@router.post("/memories/cleanup", response_model=Envelope[dict])
def cleanup_memories(scope: str = "noise", db: Session = Depends(get_db)):
    """一键归档：`scope=noise` 清一次性产出，`scope=snapshot` 清旧进度快照，`all` 两样都清。"""
    if scope not in ("noise", "snapshot", "all"):
        raise HTTPException(status_code=422, detail="scope 只能是 noise / snapshot / all")

    count = 0
    if scope in ("noise", "all"):
        count += mh.archive_all_noise(db)
    if scope in ("snapshot", "all"):
        count += mh.archive_old_snapshots(db)

    label = {"noise": "噪声记忆", "snapshot": "旧进度快照", "all": "噪声与旧快照"}[scope]
    return ok({"archived": count, "scope": scope}, f"已归档 {count} 条{label}")
