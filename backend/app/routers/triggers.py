"""条件触发规则：指标过线才推送，而不是到点就推送。

和 `/automations` 的分工：
- automations 管「什么时候说」（时间驱动）
- triggers    管「什么情况下说」（状态驱动）

两个都要，因为「每周日复盘」和「连续三天没运动就提醒我」是两件事。
"""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents import trigger as tg
from ..agents.registry import AGENT_MAP
from ..database import get_db
from ..models import Trigger
from ..schemas import (
    ConditionEvalOut,
    Envelope,
    MetricMeta,
    TriggerCreate,
    TriggerEvalOut,
    TriggerOut,
    TriggerUpdate,
)
from .common import ok

router = APIRouter(prefix="/triggers", tags=["triggers"])


def _condition_label(spec: dict) -> str:
    """一条条件的人话描述，组合规则里逐条拼接用。"""
    meta = tg.METRICS.get(spec.get("metric", ""), {})
    label = meta.get("label", spec.get("metric", ""))
    unit = meta.get("unit", "")
    subject = f"「{spec['target']}」" if spec.get("target") and spec.get("metric") == "habit_gap" else ""
    threshold = float(spec.get("threshold", 0))
    return f"{subject}{label} {spec.get('op', '>=')} {threshold:g}{unit}"


def _to_out(rule: Trigger) -> TriggerOut:
    out = TriggerOut.model_validate(rule)
    meta = tg.METRICS.get(rule.metric, {})
    out.metric_label = meta.get("label", rule.metric)
    out.agent_name = AGENT_MAP.get(rule.agent_code, {}).get("name", rule.agent_code)
    out.cooling_hours = tg.cooling_left(rule, datetime.now())
    out.combo = bool(rule.conditions)

    if out.combo:
        specs = tg.specs_of(rule)
        joiner = " 且 " if rule.logic != "or" else " 或 "
        out.condition_label = joiner.join(_condition_label(s) for s in specs)
    else:
        unit = meta.get("unit", "")
        subject = f"「{rule.target}」" if rule.target and rule.metric == "habit_gap" else ""
        out.condition_label = f"{subject}{out.metric_label} {rule.op} {rule.threshold:g}{unit}"
    return out


def _normalize_conditions(raw: list | None) -> list[dict] | None:
    """校验组合条件并转成纯 dict（存 JSON 列）。

    `[]` 或 `None` 都表示「不启用组合模式」，退回扁平的单指标字段。
    单条也允许用组合模式提交——前端统一走这条路径更省事，
    后端内部会把它当单条件处理（`specs_of` 只有一个元素）。
    """
    if not raw:
        return None
    specs: list[dict] = []
    for item in raw:
        spec = item.model_dump() if hasattr(item, "model_dump") else dict(item)
        if spec.get("metric") not in tg.METRICS:
            raise HTTPException(400, f"未知指标 {spec.get('metric')}")
        if spec.get("op") not in tg.OPS:
            raise HTTPException(400, f"不支持的比较符 {spec.get('op')}")
        specs.append(
            {
                "metric": spec["metric"],
                "op": spec["op"],
                "threshold": float(spec.get("threshold", 0)),
                "window_days": int(spec.get("window_days") or 7),
                "target": (spec.get("target") or "")[:64],
            }
        )
    return specs[:4]  # 最多 4 条，再多用户自己也说不清


@router.get("/metrics", response_model=Envelope[list[MetricMeta]])
def list_metrics():
    """可用指标清单，前端做下拉用。"""
    items = [
        MetricMeta(
            key=k,
            label=v["label"],
            unit=v.get("unit", ""),
            hint=v.get("hint", ""),
            op=v.get("default", {}).get("op", ">="),
            threshold=v.get("default", {}).get("threshold", 3),
        )
        for k, v in tg.METRICS.items()
    ]
    return ok(items)


@router.get("", response_model=Envelope[list[TriggerOut]])
def list_triggers(db: Session = Depends(get_db)):
    rules = db.scalars(select(Trigger).order_by(Trigger.id.asc())).all()
    return ok([_to_out(r) for r in rules])


@router.get("/summary", response_model=Envelope[dict])
def trigger_summary(db: Session = Depends(get_db)):
    return ok(tg.summary(db))


@router.post("", response_model=Envelope[TriggerOut])
def create_trigger(payload: TriggerCreate, db: Session = Depends(get_db)):
    specs = _normalize_conditions(payload.conditions)
    # 组合模式下 metric 可以不填，用第一条兜住扁平字段：
    # 用户哪天把条件删光了，这条规则还能退化成一条能跑的单条件规则。
    primary = specs[0] if specs else None
    metric = primary["metric"] if primary else payload.metric
    if metric not in tg.METRICS:
        raise HTTPException(400, f"未知指标 {metric}")
    op = primary["op"] if primary else payload.op
    if op not in tg.OPS:
        raise HTTPException(400, f"不支持的比较符 {op}")
    if payload.agent_code not in AGENT_MAP:
        raise HTTPException(400, f"未知 Agent {payload.agent_code}")

    name = payload.name.strip() or tg.METRICS[metric]["label"]
    rule = Trigger(
        name=name[:80],
        metric=metric,
        op=op,
        threshold=float(primary["threshold"]) if primary else payload.threshold,
        window_days=int(primary["window_days"]) if primary else payload.window_days,
        target=(primary["target"] if primary else payload.target) or "",
        conditions=specs,
        logic="or" if payload.logic == "or" else "and",
        agent_code=payload.agent_code,
        level=payload.level,
        cooldown_hours=payload.cooldown_hours,
        hint=payload.hint,
        enabled=payload.enabled,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return ok(_to_out(rule), "规则已创建")


@router.patch("/{trigger_id}", response_model=Envelope[TriggerOut])
def update_trigger(trigger_id: int, payload: TriggerUpdate, db: Session = Depends(get_db)):
    rule = db.get(Trigger, trigger_id)
    if rule is None:
        raise HTTPException(404, "规则不存在")

    data = payload.model_dump(exclude_unset=True)
    if "metric" in data and data["metric"] not in tg.METRICS:
        raise HTTPException(400, f"未知指标 {data['metric']}")
    if "op" in data and data["op"] not in tg.OPS:
        raise HTTPException(400, f"不支持的比较符 {data['op']}")
    if "agent_code" in data and data["agent_code"] not in AGENT_MAP:
        raise HTTPException(400, f"未知 Agent {data['agent_code']}")

    # 显式传 null 表示「不动条件」，传 [] 才是「退回单条件」
    if "conditions" in data:
        raw = data.pop("conditions")
        if raw is not None:
            specs = _normalize_conditions(raw)
            rule.conditions = specs
            if specs:
                # 扁平字段跟着第一条走，保证列表页的摘要不撒谎
                rule.metric = specs[0]["metric"]
                rule.op = specs[0]["op"]
                rule.threshold = float(specs[0]["threshold"])
                rule.window_days = int(specs[0]["window_days"])
                rule.target = specs[0]["target"]

    if "logic" in data:
        logic = data.pop("logic")
        rule.logic = "or" if logic == "or" else "and"

    for key, value in data.items():
        setattr(rule, key, value)
    db.commit()
    db.refresh(rule)
    return ok(_to_out(rule), "已更新")


@router.delete("/{trigger_id}", response_model=Envelope[dict])
def delete_trigger(trigger_id: int, db: Session = Depends(get_db)):
    rule = db.get(Trigger, trigger_id)
    if rule is None:
        raise HTTPException(404, "规则不存在")
    db.delete(rule)
    db.commit()
    return ok({"deleted": trigger_id}, "已删除")


@router.post("/{trigger_id}/test", response_model=Envelope[TriggerEvalOut])
def test_trigger(trigger_id: int, db: Session = Depends(get_db)):
    """试运行：只算指标、看会不会触发，不发通知也不消耗冷却。"""
    rule = db.get(Trigger, trigger_id)
    if rule is None:
        raise HTTPException(404, "规则不存在")
    result = tg.evaluate(db, rule)
    out = TriggerEvalOut(
        trigger_id=rule.id,
        name=rule.name,
        metric=result["metric"],
        label=result["label"],
        value=result["value"],
        unit=result.get("unit", ""),
        threshold=result.get("threshold", rule.threshold),
        op=result.get("op", rule.op),
        hit=result["hit"],
        detail=result["detail"],
        samples=result["samples"],
        comparable=result["comparable"],
        advice=result.get("advice", ""),
        cooling_hours=tg.cooling_left(rule, datetime.now()),
        combo=bool(result.get("combo")),
        logic=result.get("logic", "and"),
        parts=[ConditionEvalOut(**p) for p in result.get("parts", [])],
    )
    msg = "条件已满足，会触发推送" if out.hit else "当前条件不满足，不会触发"
    if not out.comparable:
        msg = "数据不足，暂时无法判断"
    return ok(out, msg)


@router.post("/run", response_model=Envelope[dict])
def run_triggers(force: bool = True, limit: int = 2, db: Session = Depends(get_db)):
    """手动跑一遍所有规则。默认忽略冷却期，方便验证。"""
    fired = tg.run_due(db, force=force, limit=max(1, min(limit, 5)))
    return ok(
        {"fired": fired, "count": len(fired)},
        f"触发了 {len(fired)} 条" if fired else "没有规则满足条件",
    )
