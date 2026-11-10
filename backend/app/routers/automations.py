"""用户自定义自动化：一句话建规则、开关、立即运行、删除。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.automation import describe, parse_schedule, run_now
from ..agents.intent import route_intent
from ..agents.registry import AGENT_MAP
from ..database import get_db
from ..models import Automation
from ..schemas import (
    AutomationCreate,
    AutomationOut,
    AutomationUpdate,
    Envelope,
)
from .common import ok

router = APIRouter(prefix="/automations", tags=["automations"])


def _to_out(rule: Automation) -> AutomationOut:
    out = AutomationOut.model_validate(rule)
    out.agent_name = AGENT_MAP.get(rule.agent_code, {}).get("name", rule.agent_code)
    out.schedule_label = describe(
        {
            "freq": rule.freq,
            "weekday": rule.weekday,
            "day_of_month": rule.day_of_month,
            "hour": rule.hour,
            "minute": rule.minute,
        }
    )
    return out


@router.get("", response_model=Envelope[list[AutomationOut]])
def list_automations(db: Session = Depends(get_db)):
    rules = db.scalars(select(Automation).order_by(Automation.created_at.desc())).all()
    return ok([_to_out(r) for r in rules])


@router.post("", response_model=Envelope[AutomationOut])
def create_automation(body: AutomationCreate, db: Session = Depends(get_db)):
    """支持两种建法：一句话（text）或结构化字段。

    一句话建的时候会自动做两件事：解析时间，按指令内容挑最合适的 Agent。
    """
    freq, weekday, day_of_month = body.freq, body.weekday, body.day_of_month
    hour, minute = body.hour, body.minute
    prompt = (body.prompt or "").strip()

    if body.text.strip():
        try:
            parsed = parse_schedule(body.text)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        freq = freq or parsed["freq"]
        weekday = weekday if weekday is not None else parsed["weekday"]
        day_of_month = day_of_month if day_of_month is not None else parsed["day_of_month"]
        hour = hour if hour is not None else parsed["hour"]
        minute = minute if minute is not None else parsed["minute"]
        prompt = prompt or parsed["prompt"]

    if not prompt:
        raise HTTPException(status_code=422, detail="得说清楚要做什么，例如「帮我复盘这周」")
    if freq not in ("daily", "workday", "weekly", "weekend", "monthly"):
        raise HTTPException(
            status_code=422, detail="freq 只能是 daily / workday / weekly / weekend / monthly"
        )

    agent_code = body.agent_code
    if not agent_code:
        # 没指定执行者就按指令内容自动选一个
        agent_code, _reason, _method, _conf = route_intent(prompt)
    if agent_code not in AGENT_MAP:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {agent_code}")

    rule = Automation(
        name=(body.name or prompt)[:80],
        agent_code=agent_code,
        prompt=prompt[:500],
        freq=freq,
        weekday=weekday if freq == "weekly" else None,
        day_of_month=day_of_month if freq == "monthly" else None,
        hour=9 if hour is None else min(23, max(0, int(hour))),
        minute=0 if minute is None else min(59, max(0, int(minute))),
        enabled=body.enabled,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return ok(_to_out(rule), f"已创建：{_to_out(rule).schedule_label}")


@router.patch("/{rule_id}", response_model=Envelope[AutomationOut])
def update_automation(rule_id: int, body: AutomationUpdate, db: Session = Depends(get_db)):
    rule = db.get(Automation, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="规则不存在")

    data = body.model_dump(exclude_unset=True)
    if "agent_code" in data and data["agent_code"] not in AGENT_MAP:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {data['agent_code']}")
    for key, value in data.items():
        setattr(rule, key, value)
    db.commit()
    db.refresh(rule)
    return ok(_to_out(rule), "已更新")


@router.delete("/{rule_id}", response_model=Envelope[dict])
def delete_automation(rule_id: int, db: Session = Depends(get_db)):
    rule = db.get(Automation, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="规则不存在")
    db.delete(rule)
    db.commit()
    return ok({"deleted": rule_id}, "规则已删除")


@router.post("/{rule_id}/run", response_model=Envelope[dict])
def run_automation_now(rule_id: int, db: Session = Depends(get_db)):
    """立即跑一次，不用等到点。用于验证规则写得对不对。"""
    rule = db.get(Automation, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="规则不存在")
    result = run_now(db, rule, trigger="automation.manual")
    return ok(result, "执行完成" if result["status"] == "success" else "执行失败")
