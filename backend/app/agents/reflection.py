"""Agent 自我反思：从自己的历史执行里提炼经验，下一轮生效。

为什么需要这一层：
前面已经有「执行留痕」（agent_runs）、「判断回看」（decisions）、「回答反馈」（messages），
但这些数据一直是给人看的——Agent 自己从来不看。于是它会年复一年地犯同一个错：
同一类任务匹配不上就反复问用户、日期参数老写成「明天」、判断错了一次也没有任何后果。

闭环应该是：**统计 → 归因 → 写进下一轮的提示词 → 版本化 → 可回滚**。

三个刻意的设计：
1. **先规则后 LLM** —— 指标全是确定性算出来的，经验文案才交给 LLM。
   没有 API Key 时照样能产出可用的经验，不会因为网络挂掉就整个功能不可用。
2. **样本不足就说样本不足** —— 3 次执行里失败 1 次是 33% 失败率，
   但不能据此写一条「你工具老出错」的经验。低于 MIN_SAMPLE 只报告，不提炼。
3. **经验必须可回滚** —— 经验是 Agent 自己写的，写歪了会越跑越自信。
   每次反思是一个新版本，旧版本降级为 superseded，随时能退回去。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import AgentRun, Conversation, Decision, Message, Reflection

WINDOW_DEFAULT = 14
# 少于这个样本量，比例没有统计意义，只报告数据不产出经验
MIN_SAMPLE = 5
MAX_LESSONS = 3

STATUS_ACTIVE = "active"
STATUS_SUPERSEDED = "superseded"
STATUS_ROLLED_BACK = "rolled_back"


def _ratio(part: int, total: int) -> float:
    return round(part / total, 4) if total else 0.0


def _pct(value: float) -> str:
    return f"{round(value * 100)}%"


def analyze(db: Session, code: str, days: int = WINDOW_DEFAULT) -> dict:
    """把这段时间的执行数据摊平成几个指标。全部确定性计算，不依赖 LLM。"""
    since = datetime.now() - timedelta(days=days)

    runs = list(
        db.scalars(
            select(AgentRun).where(AgentRun.agent_code == code, AgentRun.created_at >= since)
        ).all()
    )
    total_runs = len(runs)
    failed_runs = sum(1 for r in runs if (r.status or "success") != "success")

    tool_total = 0
    tool_failed = 0
    need_choice = 0
    for r in runs:
        calls = (r.actions or {}).get("tool_calls") or []
        for call in calls:
            if not isinstance(call, dict):
                continue
            tool_total += 1
            if call.get("ok") is False:
                tool_failed += 1
            if call.get("need_choice"):
                need_choice += 1

    conv_ids = list(
        db.scalars(select(Conversation.id).where(Conversation.agent_code == code)).all()
    )
    rated = 0
    bad = 0
    if conv_ids:
        msgs = db.scalars(
            select(Message).where(
                Message.conversation_id.in_(conv_ids),
                Message.role == "assistant",
                Message.created_at >= since,
            )
        ).all()
        for m in msgs:
            if m.feedback is None:
                continue
            rated += 1
            if m.feedback < 0:
                bad += 1

    decisions = list(
        db.scalars(
            select(Decision).where(
                Decision.agent_code == code,
                Decision.created_at >= since,
                Decision.verdict != "",
            )
        ).all()
    )
    right = sum(1 for d in decisions if d.verdict == "right")
    mixed = sum(1 for d in decisions if d.verdict == "mixed")
    wrong = sum(1 for d in decisions if d.verdict == "wrong")
    reviewed = len(decisions)
    accuracy = round((right + mixed * 0.5) / reviewed, 4) if reviewed else 0.0

    return {
        "runs": total_runs,
        "failed_runs": failed_runs,
        "fail_rate": _ratio(failed_runs, total_runs),
        "tool_calls": tool_total,
        "tool_failed": tool_failed,
        "tool_fail_rate": _ratio(tool_failed, tool_total),
        "need_choice": need_choice,
        "need_choice_rate": _ratio(need_choice, tool_total),
        "rated": rated,
        "bad": bad,
        "bad_rate": _ratio(bad, rated),
        "reviewed": reviewed,
        "right": right,
        "mixed": mixed,
        "wrong": wrong,
        "accuracy": accuracy,
        "sample": max(total_runs, reviewed),
    }


def findings_of(metrics: dict) -> list[dict]:
    """把指标翻译成「哪里有问题」。level 只用于前端配色，不参与逻辑。"""
    out: list[dict] = []

    if metrics["sample"] < MIN_SAMPLE:
        out.append(
            {
                "key": "sample",
                "label": "样本不足",
                "value": f"只有 {metrics['sample']} 条执行/回看记录，低于 {MIN_SAMPLE} 条",
                "level": "warn",
            }
        )

    if metrics["tool_calls"]:
        out.append(
            {
                "key": "tool_fail",
                "label": "工具失败率",
                "value": (
                    f"{_pct(metrics['tool_fail_rate'])}"
                    f"（{metrics['tool_failed']}/{metrics['tool_calls']} 次调用）"
                ),
                "level": "warn" if metrics["tool_fail_rate"] >= 0.2 else "good",
            }
        )
        out.append(
            {
                "key": "need_choice",
                "label": "需要用户澄清",
                "value": f"{_pct(metrics['need_choice_rate'])}（{metrics['need_choice']}/{metrics['tool_calls']} 次）",
                "level": "warn" if metrics["need_choice_rate"] >= 0.25 else "info",
            }
        )

    if metrics["rated"]:
        out.append(
            {
                "key": "bad_feedback",
                "label": "回答差评率",
                "value": f"{_pct(metrics['bad_rate'])}（{metrics['bad']}/{metrics['rated']} 条被评价）",
                "level": "warn" if metrics["bad_rate"] >= 0.2 else "good",
            }
        )

    if metrics["reviewed"]:
        out.append(
            {
                "key": "accuracy",
                "label": "判断准确率",
                "value": f"{_pct(metrics['accuracy'])}（{metrics['reviewed']} 条已回看）",
                "level": "warn" if metrics["accuracy"] < 0.6 else "good",
            }
        )

    if not out:
        out.append(
            {
                "key": "empty",
                "label": "还没有可用数据",
                "value": "这个 Agent 近期没有执行记录，先聊几轮再反思",
                "level": "info",
            }
        )
    return out


# 规则经验：每条都对应一个可观测的指标，不写「要更努力」这种正确的废话
RULE_LESSONS: dict[str, dict] = {
    "tool_fail": {
        "kind": "failure",
        "text": "调用工具前先自查必填参数是否齐全；日期一律写 YYYY-MM-DD，"
        "不要用「明天」「下周三」这类相对说法，工具不认。",
    },
    "need_choice": {
        "kind": "pattern",
        "text": "要改某条任务时优先用 task_id；只有关键词时先 list_tasks 缩小范围再动手，"
        "不要一上来就猜，猜错会让用户反复做选择。",
    },
    "bad_feedback": {
        "kind": "failure",
        "text": "回答先给结论再给依据，开头不要铺三段背景。"
        "被点「没用」的多是泛泛而谈的建议——每条建议都要能落到今天能做的具体动作上。",
    },
    "accuracy": {
        "kind": "pattern",
        "text": "排序类判断先清偿逾期，再按 P1/P2 排；不要把「重要但没截止」的任务"
        "排在已经逾期三天的任务前面。",
    },
    "sample": {
        "kind": "pattern",
        "text": "数据还少，先按既定规则做，不要自己发明新的判断标准。",
    },
}


def lessons_of(findings: list[dict], metrics: dict) -> list[dict]:
    """按 findings 里真正告警的项生成经验。正常的项不生成——经验只治毛病。"""
    out: list[dict] = []
    for f in findings:
        if f["level"] not in ("warn",):
            continue
        tpl = RULE_LESSONS.get(f["key"])
        if not tpl:
            continue
        out.append({"text": tpl["text"], "kind": tpl["kind"], "evidence": f"{f['label']} {f['value']}"})
        if len(out) >= MAX_LESSONS:
            break
    if not out:
        # 没有毛病也要留一条：告诉它保持什么，而不是空手而归
        out.append(
            {
                "text": "近期各项指标正常，保持当前做法：先查数据再下结论，动作要落到具体条目上。",
                "kind": "strength",
                "evidence": "各项指标均在阈值内",
            }
        )
    return out


def _llm_lessons(code: str, metrics: dict, findings: list[dict]) -> list[dict] | None:
    """让模型把指标写成更像人话的经验。失败就返回 None，由调用方退回规则版。"""
    if not settings.llm_enabled:
        return None
    try:
        import httpx

        lines = "\n".join(f"- {f['label']}：{f['value']}" for f in findings)
        resp = httpx.post(
            f"{settings.LLM_BASE_URL.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.LLM_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": settings.LLM_MODEL,
                "temperature": 0.4,
                "messages": [
                    {
                        "role": "system",
                        "content": "你在帮一个 AI 助手做自我复盘。根据它的执行指标，写出最多 3 条它下次该改的具体做法。"
                        "要求：每条一句话、必须可执行、不要复述指标数字、不要写「要更细心」这种空话。"
                        "只输出 JSON 数组，元素形如 {\"text\": \"...\"}，不要别的文字。",
                    },
                    {
                        "role": "user",
                        "content": f"Agent：{code}\n指标：\n{lines}",
                    },
                ],
            },
            timeout=30.0,
        )
        resp.raise_for_status()
        raw = resp.json()["choices"][0]["message"]["content"].strip()
        start, end = raw.find("["), raw.rfind("]")
        if start < 0 or end < 0:
            return None
        import json

        items = json.loads(raw[start : end + 1])
        out: list[dict] = []
        for item in items[:MAX_LESSONS]:
            text = str(item.get("text") if isinstance(item, dict) else item).strip()
            if len(text) < 6:
                continue
            out.append({"text": text[:200], "kind": "pattern", "evidence": "LLM 根据指标提炼"})
        return out or None
    except Exception:
        return None


def generate(
    db: Session,
    code: str,
    days: int = WINDOW_DEFAULT,
    use_llm: bool = True,
) -> Reflection:
    """跑一次反思，落库为新版本，并把上一版降级。"""
    metrics = analyze(db, code, days)
    findings = findings_of(metrics)
    # 引擎判定要看「这次真的用了 LLM 并拿到了结果」，不能靠反查文案里的标记
    llm_result = _llm_lessons(code, metrics, findings) if use_llm else None
    if llm_result:
        lessons, engine = llm_result, "llm"
    else:
        lessons, engine = lessons_of(findings, metrics), "rule"

    # 版本号必须按**这个 Agent 的全部历史**推算，不能只看生效中的那些：
    # 回滚之后没有任何版本是 active，如果只看 active 就会从 1 重新开始，
    # 造出两个 v1，历史面板上会同时出现「v1 生效中」和「v1 已回滚」。
    all_rows = db.scalars(select(Reflection).where(Reflection.agent_code == code)).all()
    version = max((r.version for r in all_rows), default=0) + 1
    for old in all_rows:
        if old.status == STATUS_ACTIVE:
            old.status = STATUS_SUPERSEDED

    item = Reflection(
        agent_code=code,
        window_days=days,
        sample_size=metrics["sample"],
        metrics=metrics,
        findings=findings,
        lessons=lessons,
        version=version,
        status=STATUS_ACTIVE,
        engine=engine,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def active(db: Session, code: str) -> Reflection | None:
    """当前生效的那一版。对话时注入它的 lessons。"""
    return db.scalar(
        select(Reflection)
        .where(Reflection.agent_code == code, Reflection.status == STATUS_ACTIVE)
        .order_by(Reflection.version.desc())
        .limit(1)
    )


def active_lessons(db: Session, code: str) -> list[str]:
    item = active(db, code)
    if item is None:
        return []
    return [str(x.get("text", "")) for x in (item.lessons or []) if isinstance(x, dict) and x.get("text")]


def history(db: Session, code: str | None = None, limit: int = 30) -> list[Reflection]:
    stmt = select(Reflection).order_by(Reflection.created_at.desc(), Reflection.id.desc()).limit(limit)
    if code:
        stmt = stmt.where(Reflection.agent_code == code)
    return list(db.scalars(stmt).all())


def rollback(db: Session, reflection_id: int) -> Reflection | None:
    """回滚到上一版。

    不是简单地把当前版标记掉——那样会变成「没有任何经验生效」。
    正确做法是：当前版标记 rolled_back，把同 Agent 上一版重新置为 active。
    """
    cur = db.get(Reflection, reflection_id)
    if cur is None:
        return None
    if cur.status != STATUS_ACTIVE:
        # 回滚一个本来就没生效的版本，等于把它撤掉，直接返回当前生效版
        return active(db, cur.agent_code)

    prev = db.scalar(
        select(Reflection)
        .where(
            Reflection.agent_code == cur.agent_code,
            Reflection.version < cur.version,
            Reflection.status.in_([STATUS_SUPERSEDED, STATUS_ROLLED_BACK]),
        )
        .order_by(Reflection.version.desc())
        .limit(1)
    )
    cur.status = STATUS_ROLLED_BACK
    if prev is not None:
        prev.status = STATUS_ACTIVE
    db.commit()
    db.refresh(cur)
    return prev or cur


def summary(db: Session) -> dict:
    """反思面板顶部：每个 Agent 当前生效的是第几版、有没有经验。

    注意不能简单取「最新一条」——回滚之后最新那条是 rolled_back，
    而真正在生效的是更早的版本。取错了会显示成「没有任何经验在生效」，
    和实际行为对不上。
    """
    rows = db.scalars(select(Reflection).order_by(Reflection.id.desc())).all()
    latest: dict[str, Reflection] = {}
    for r in rows:
        cur = latest.get(r.agent_code)
        # 优先保留正在生效的那一版：回滚之后最新一条是 rolled_back，
        # 直接取最新会把「其实有经验在生效」显示成没有
        if cur is None or (cur.status != STATUS_ACTIVE and r.status == STATUS_ACTIVE):
            latest[r.agent_code] = r
    agents = [
        {
            "agent_code": code,
            "version": item.version,
            "status": item.status,
            "lessons": len(item.lessons or []),
            "sample_size": item.sample_size,
            "engine": item.engine,
            "created_at": item.created_at.isoformat() if item.created_at else None,
        }
        for code, item in latest.items()
    ]
    agents.sort(key=lambda x: x["agent_code"])
    return {
        "agents": agents,
        "total": len(rows),
        "active": sum(1 for r in rows if r.status == STATUS_ACTIVE),
    }
