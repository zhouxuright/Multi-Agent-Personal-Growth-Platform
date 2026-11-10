"""统一响应工具。"""
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Agent, AgentRun
from ..schemas import AgentOut


def ok(data: Any = None, message: str = "ok") -> dict:
    return {"success": True, "code": 200, "message": message, "data": data}


def page(items: list, total: int, message: str = "ok") -> dict:
    return {"success": True, "code": 200, "message": message, "data": {"items": items, "total": total}}


def agent_outs(db: Session, agents: list[Agent]) -> list[AgentOut]:
    """序列化 Agent，并把 `total_runs` 换成本用户的执行次数。

    `agents` 是全局表（花名册本来就该全局共享），但 `total_runs` 这一列是全站累计——
    新注册用户打开首页会看到「已执行 739 次」，那是 1 号用户的履历，他自己一次都没跑过。
    这类数字不会报错，只是让人以为「系统在骗我」。

    `agent_runs` 带 `user_id`，自动套租户过滤，一次 GROUP BY 就能拿到自己的数。
    """
    counts = {
        str(code): int(n)
        for code, n in db.execute(
            select(AgentRun.agent_code, func.count(AgentRun.id)).group_by(AgentRun.agent_code)
        ).all()
    }
    out: list[AgentOut] = []
    for agent in agents:
        item = AgentOut.model_validate(agent)
        item.total_runs = counts.get(agent.code, 0)
        out.append(item)
    return out
