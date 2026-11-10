"""工具目录与手动执行。

Agent 在对话里可以自己调工具；这个路由把同一套能力暴露出来，用于：
- 前端展示「这个 Agent 能做什么」
- 调试与手动补一次动作
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from ..agents import llm
from ..agents.tools import TOOLS, can_undo, catalog, run, undo
from ..database import get_db
from ..models import AgentRun
from ..schemas import ActionOut, Envelope
from .common import ok

router = APIRouter(prefix="/tools", tags=["tools"])


class ToolRunRequest(BaseModel):
    args: dict = {}


@router.get("", response_model=Envelope[list[dict]])
def list_tools():
    """列出全部可用工具（只读，含风险等级与示例）。"""
    items = catalog()
    for item in items:
        item["undoable"] = can_undo(item["name"])
    return ok(items)


@router.post("/{name}/run", response_model=Envelope[ActionOut])
def run_tool(name: str, body: ToolRunRequest, db: Session = Depends(get_db)):
    """手动执行一次工具。用户点了澄清选项也走这里，所以同样留痕、同样可撤销。"""
    if name not in TOOLS:
        raise HTTPException(status_code=404, detail=f"没有这个工具：{name}")
    result = run(db, name, body.args)
    tool = TOOLS[name]
    clean_args = {k: v for k, v in body.args.items() if not k.startswith("_")}

    # 需要用户选一个：不执行、不落记录，只把候选带回去
    if result.get("need_choice"):
        out = ActionOut(
            name=name,
            label=tool.label,
            ok=False,
            summary=result.get("summary", ""),
            args=clean_args,
            need_choice=True,
            options=result.get("options") or [],
        )
        return ok(out, out.summary)

    # 手动执行也写一条 AgentRun，否则没有 run_id 就没法撤销
    record = AgentRun(
        agent_code=str(body.args.get("_agent") or "system"),
        trigger_event="tool.manual",
        input_summary=f"手动执行 {name}"[:250],
        output_text=str(result.get("summary", ""))[:500],
        actions={"tool_calls": []},
        status="success" if result.get("ok") else "failed",
        engine="manual",
        latency_ms=0,
    )
    llm.apply_usage(record)
    db.add(record)
    db.flush()
    record.actions = {
        "tool_calls": [
            {
                "name": name,
                "label": tool.label,
                "args": clean_args,
                "ok": bool(result.get("ok")),
                "summary": result.get("summary", ""),
                "before": result.get("before"),
                "after": result.get("after"),
            }
        ]
    }
    db.commit()
    db.refresh(record)

    out = ActionOut(
        name=name,
        label=tool.label,
        ok=bool(result.get("ok")),
        summary=result.get("summary", ""),
        args=clean_args,
        before=result.get("before"),
        after=result.get("after"),
        run_id=record.id,
        index=0,
        undoable=can_undo(name) and bool(result.get("ok")),
    )
    return ok(out, out.summary)


@router.post("/undo/{run_id}/{index}", response_model=Envelope[ActionOut])
def undo_action(run_id: int, index: int, db: Session = Depends(get_db)):
    """撤销某次对话里执行过的动作，按执行前快照回滚。"""
    record = db.get(AgentRun, run_id)
    if not record:
        raise HTTPException(status_code=404, detail="执行记录不存在")

    payload = dict(record.actions or {})
    calls = list(payload.get("tool_calls") or [])
    if index < 0 or index >= len(calls):
        raise HTTPException(status_code=404, detail="该动作不存在")

    item = dict(calls[index])
    if item.get("undone"):
        out = ActionOut(
            name=item.get("name", ""),
            label=item.get("label", ""),
            ok=True,
            summary=item.get("undo_summary") or "这个动作已经撤销过了",
            undone=True,
            undoable=False,
            run_id=run_id,
            index=index,
        )
        return ok(out, "已经撤销过了")

    result = undo(db, item.get("name", ""), item.get("args") or {}, item.get("before"), item.get("after"))
    if result.get("ok"):
        item["undone"] = True
        item["undo_summary"] = result.get("summary", "")
        calls[index] = item
        payload["tool_calls"] = calls
        record.actions = payload
        flag_modified(record, "actions")
        db.commit()

    out = ActionOut(
        name=item.get("name", ""),
        label=item.get("label", ""),
        ok=bool(result.get("ok")),
        summary=result.get("summary", ""),
        args=item.get("args") or {},
        before=item.get("before"),
        after=item.get("after"),
        run_id=run_id,
        index=index,
        undone=bool(result.get("ok")),
        undoable=False,
    )
    return ok(out, out.summary)
