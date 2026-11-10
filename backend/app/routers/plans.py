"""执行计划：Agent 先把多步操作列出来，用户点了才真动数据。

三个动作：
- 查：列出待确认 / 已执行的计划
- 执行：逐步跑完，每步结果都回填；整份计划只写一条 AgentRun，方便统一撤销
- 撤销：逆序回滚已经执行的步骤
"""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from ..agents import decision as dec
from ..agents import llm
from ..agents.plan_store import expire_stale, to_out
from ..agents.tools import TOOLS, can_undo, run, undo
from ..database import get_db
from ..models import AgentRun, Decision, Plan
from ..schemas import Envelope, PlanExecuteResult, PlanOut
from .common import ok

router = APIRouter(prefix="/plans", tags=["plans"])


def _settle_decisions(db: Session, plan: Plan, outcome: str, note: str = "", override: bool = False) -> int:
    """把「这份计划背后的判断」自动结算成采纳 / 否决。

    用户点执行就等于认可了拆解和排序，点撤销就等于推翻了。
    让他再手动去决策日志里点一遍，没人会做——所以这里代劳。

    `override=True` 时连已经标过的一起改判：撤销是对最终结果的否定，
    之前那句「计划已执行」的采纳不该继续算数，否则采纳率会一直虚高。
    """
    stmt = select(Decision).where(Decision.ref_type == "plan", Decision.ref_id == plan.id)
    if not override:
        stmt = stmt.where(Decision.outcome == "pending")
    rows = db.scalars(stmt).all()
    if not rows:
        return 0
    for item in rows:
        item.outcome = outcome
        item.outcome_note = note[:255]
        item.decided_at = datetime.now()
    db.commit()
    return len(rows)


def _to_out(plan: Plan) -> PlanOut:
    return to_out(plan)


@router.get("", response_model=Envelope[list[PlanOut]])
def list_plans(
    status: str | None = Query(
        default=None, description="pending / executed / partial / failed / cancelled / undone / expired"
    ),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    # 顺手清掉超时未确认的：否则列表里会堆一串早就没意义的待确认
    expire_stale(db)
    stmt = select(Plan).order_by(Plan.created_at.desc(), Plan.id.desc()).limit(limit)
    if status:
        stmt = stmt.where(Plan.status == status)
    plans = db.scalars(stmt).all()
    return ok([_to_out(p) for p in plans])


@router.get("/{plan_id}", response_model=Envelope[PlanOut])
def get_plan(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="计划不存在")
    return ok(_to_out(plan))


@router.post("/{plan_id}/execute", response_model=Envelope[PlanExecuteResult])
def execute_plan(plan_id: int, db: Session = Depends(get_db)):
    """逐步执行。单步失败不中断，最后按成功数标 executed / partial / failed。"""
    expire_stale(db)
    plan = db.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="计划不存在")
    if plan.status != "pending":
        if plan.status == "expired":
            raise HTTPException(status_code=422, detail="这份计划放太久已经过期，重新让 Agent 拟一份")
        done = "执行" if plan.status == "executed" else "处理"
        raise HTTPException(status_code=422, detail=f"这个计划已经{done}过了")

    steps = [dict(s) for s in (plan.steps or [])]
    if not steps:
        raise HTTPException(status_code=422, detail="计划里没有步骤")

    executed = failed = 0
    created_goal_id: int | None = None
    for step in steps:
        tool_name = step.get("tool") or ""
        if tool_name not in TOOLS or TOOLS[tool_name].risk == "read":
            step["ok"] = False
            step["summary"] = f"跳过：{tool_name} 不是可执行的写工具"
            failed += 1
            continue
        args = dict(step.get("args") or {})
        # 目标反推里，任务要挂到本次刚建的目标下 —— 拟计划时目标还不存在，
        # 所以留一个占位标记，执行到这一步才填真实的 goal_id
        if args.pop("link_goal", False) and created_goal_id:
            args["goal_id"] = created_goal_id
        args["_agent"] = plan.agent_code
        result = run(db, tool_name, args)
        if tool_name == "create_goal" and result.get("ok"):
            created_goal_id = int((result.get("after") or {}).get("goal_id") or 0) or created_goal_id
        step["ok"] = bool(result.get("ok"))
        step["summary"] = result.get("summary", "")
        step["before"] = result.get("before")
        step["after"] = result.get("after")
        if result.get("ok"):
            executed += 1
        else:
            failed += 1

    plan.steps = steps
    plan.status = "executed" if failed == 0 else ("partial" if executed else "failed")
    plan.executed_at = datetime.now()

    # 整份计划落一条 AgentRun，actions.tool_calls 与对话动作同构，撤销接口可以直接复用
    record = AgentRun(
        agent_code=plan.agent_code,
        trigger_event="plan.execute",
        input_summary=f"执行计划：{plan.title}"[:250],
        output_text="；".join(s.get("summary", "") for s in steps)[:2000],
        actions={"tool_calls": [], "plan_id": plan.id},
        status="success" if failed == 0 else "partial",
        engine="plan",
        latency_ms=0,
    )
    llm.apply_usage(record)
    db.add(record)
    db.flush()
    record.actions = {
        "plan_id": plan.id,
        "tool_calls": [
            {
                "name": s.get("tool"),
                "label": s.get("label") or (TOOLS[s["tool"]].label if s.get("tool") in TOOLS else ""),
                "args": s.get("args") or {},
                "ok": bool(s.get("ok")),
                "summary": s.get("summary", ""),
                "before": s.get("before"),
                "after": s.get("after"),
            }
            for s in steps
        ],
    }
    flag_modified(record, "actions")
    db.commit()
    db.refresh(plan)
    db.refresh(record)

    # 决策闭环：用户点了执行 = 采纳了这份计划背后的判断，自动标记，不用他再手动点一遍
    _settle_decisions(db, plan, "accepted", note="计划已执行")
    dec.log(
        db,
        "plan",
        f"执行计划：{plan.title}（{executed} 步成功{f'，{failed} 步失败' if failed else ''}）",
        [
            f"共 {len(steps)} 步，全部走确认闸门后才动数据",
            f"成功 {executed} 步" + (f"，失败 {failed} 步" if failed else ""),
            "每一步都留了 before/after 快照，可整体撤销",
        ],
        {"plan_id": plan.id, "steps": len(steps), "failed": failed},
        0.9 if failed == 0 else 0.5,
        "plan",
        plan.agent_code,
        "plan",
        plan.id,
    )

    out = _to_out(plan)
    out.run_id = record.id
    return ok(
        PlanExecuteResult(plan=out, executed=executed, failed=failed, run_id=record.id),
        f"已执行 {executed} 步" + (f"，{failed} 步失败" if failed else ""),
    )


@router.post("/{plan_id}/cancel", response_model=Envelope[PlanOut])
def cancel_plan(plan_id: int, db: Session = Depends(get_db)):
    plan = db.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="计划不存在")
    if plan.status != "pending":
        raise HTTPException(status_code=422, detail="只有待确认的计划可以取消")
    plan.status = "cancelled"
    db.commit()
    db.refresh(plan)
    # 用户看过计划但没点执行 = 没采纳，记下来，拆解质量才有负样本
    _settle_decisions(db, plan, "rejected", note="用户取消了计划")
    return ok(_to_out(plan), "已取消，什么都没改")


@router.post("/{plan_id}/undo", response_model=Envelope[dict])
def undo_plan(plan_id: int, db: Session = Depends(get_db)):
    """逆序撤销整份计划。已经撤销过的步骤会跳过。"""
    records = db.scalars(
        select(AgentRun)
        .where(AgentRun.trigger_event == "plan.execute")
        .order_by(AgentRun.id.desc())
    ).all()
    record = next((r for r in records if (r.actions or {}).get("plan_id") == plan_id), None)
    if record is None:
        raise HTTPException(status_code=404, detail="这份计划还没有执行记录")
    payload = dict(record.actions or {})

    calls = list(payload.get("tool_calls") or [])
    undone = 0
    for index in range(len(calls) - 1, -1, -1):
        item = dict(calls[index])
        if item.get("undone") or not item.get("ok") or not can_undo(item.get("name", "")):
            continue
        result = undo(db, item.get("name", ""), item.get("args") or {}, item.get("before"), item.get("after"))
        if result.get("ok"):
            item["undone"] = True
            item["undo_summary"] = result.get("summary", "")
            calls[index] = item
            undone += 1

    payload["tool_calls"] = calls
    record.actions = payload
    flag_modified(record, "actions")
    db.commit()

    plan = db.get(Plan, plan_id)
    if plan is not None and undone:
        plan.status = "undone"
        db.commit()
        # 撤销 = 推翻，决策日志跟着改判，否则采纳率会一直虚高
        _settle_decisions(db, plan, "rejected", note="执行后被撤销", override=True)

    return ok({"plan_id": plan_id, "undone": undone}, f"已撤销 {undone} 步")
