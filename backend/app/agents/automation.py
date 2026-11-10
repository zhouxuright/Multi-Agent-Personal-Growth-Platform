"""用户自定义自动化：把「每周日晚上 8 点帮我复盘」变成一条真会跑的规则。

内置的三条推送（早报 / 习惯提醒 / 周报）是写死在代码里的，
这里补的是「用户自己能加规则」——一句自然语言进来，解析成频率 + 时间 + 指令。

时间解析不追求覆盖所有说法，覆盖日常高频的几种就够：
  每天 8 点 / 每天早上 8:30 / 工作日 9 点 / 每周日晚上 8 点 / 每月 1 号 9 点
解析不出来的部分会退回默认值，并在返回里告诉用户实际存成了什么。
"""
from __future__ import annotations

import calendar
import re
from datetime import datetime

from sqlalchemy.orm import Session

from ..models import Automation

CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
WEEKDAY_CN = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
WEEKDAY_LABEL = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# 下午/晚上这类词要把小时加 12
PM_WORDS = ("下午", "晚上", "傍晚", "夜里", "晚")

# 整段时间表达：「频率 + 可选时段词 + 可选具体时间」
SCHEDULE_RE = re.compile(
    r"(?:每(?:天|日)|每(?:周|星期|礼拜)末|每(?:周|星期|礼拜)[一二三四五六日天]"
    r"|每(?:个)?月\s*\d{1,2}\s*[号日]|每(?:个)?工作日|工作日)"
    # 时段词与具体时间都只能是紧跟在频率后面的，不能跨过别的字，
    # 否则「每天 8 点帮我复盘」会在「每天」就结束匹配，把「8 点」漏给 prompt
    r"(?:\s*(?:上午|下午|中午|晚上|早上|早晨|凌晨|傍晚|夜里))?"
    r"(?:\s*(?:\d{1,2}\s*[:：]\s*\d{1,2}"
    r"|\d{1,2}\s*点(?:\s*半|\s*\d{1,2}\s*分?)?"
    r"|[一二三四五六七八九十两]{1,3}\s*点(?:\s*半)?))?"
)

DEFAULT_HOUR = 9


def _cn_int(raw: str) -> int | None:
    """把「八」「十二」「二十三」转成数字。"""
    raw = raw.strip()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    if raw == "十":
        return 10
    if "十" in raw:
        head, _, tail = raw.partition("十")
        tens = CN_DIGITS.get(head, 1) if head else 1
        ones = CN_DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return CN_DIGITS.get(raw[0])


def _parse_clock(fragment: str) -> tuple[int, int] | None:
    """从片段里取出 (小时, 分钟)，带时段修正。"""
    m = re.search(r"(\d{1,2})\s*[:：]\s*(\d{1,2})", fragment)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"(\d{1,2}|[一二三四五六七八九十两]{1,3})\s*点\s*(半|\d{1,2}\s*分?)?", fragment)
        if not m:
            return None
        hour = _cn_int(m.group(1)) or 0
        tail = (m.group(2) or "").strip()
        minute = 30 if tail == "半" else (_cn_int(tail.replace("分", "")) or 0)

    # 时段修正：晚上 8 点 → 20 点；中午 12 点保持；凌晨 2 点保持
    if (any(w in fragment for w in PM_WORDS) and hour < 12) or ("中午" in fragment and hour < 11):
        hour += 12

    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def parse_schedule(text: str) -> dict:
    """把一句话解析成调度规则。解析不到频率时抛 ValueError。"""
    source = (text or "").strip()
    if not source:
        raise ValueError("规则内容不能为空")

    m = SCHEDULE_RE.search(source)
    if not m:
        raise ValueError("没听出什么时候执行，试试「每天 8 点」「每周日晚上 8 点」「每月 1 号 9 点」")

    fragment = m.group(0)
    rule: dict = {"freq": "daily", "weekday": None, "day_of_month": None}

    wd = re.search(r"(?:周|星期|礼拜)([一二三四五六日天])", fragment)
    dom = re.search(r"月\s*(\d{1,2})\s*[号日]", fragment)
    if "周末" in fragment:
        rule["freq"] = "weekend"
    elif wd:
        rule["freq"] = "weekly"
        rule["weekday"] = WEEKDAY_CN[wd.group(1)]
    elif dom:
        rule["freq"] = "monthly"
        rule["day_of_month"] = min(31, max(1, int(dom.group(1))))
    elif "工作日" in fragment:
        rule["freq"] = "workday"

    clock = _parse_clock(fragment)
    rule["hour"], rule["minute"] = clock if clock else (DEFAULT_HOUR, 0)

    # 指令 = 原文去掉时间表达；去掉后太短就留空，由调用方按 Agent 补默认
    prompt = (source[: m.start()] + source[m.end():]).strip(" ，,。.、")
    prompt = re.sub(r"^(帮我|请|记得|你|给我)", "", prompt).strip()
    rule["prompt"] = prompt
    rule["label"] = describe(rule)
    rule["matched"] = fragment
    return rule


def describe(rule: dict) -> str:
    """生成人话描述，前端和通知里都用这个。"""
    hh, mm = int(rule.get("hour") or 0), int(rule.get("minute") or 0)
    clock = f"{hh:02d}:{mm:02d}"
    freq = rule.get("freq") or "daily"
    if freq == "weekly":
        return f"每{WEEKDAY_LABEL[int(rule.get('weekday') or 0)]} {clock}"
    if freq == "monthly":
        return f"每月 {int(rule.get('day_of_month') or 1)} 号 {clock}"
    if freq == "workday":
        return f"每个工作日 {clock}"
    if freq == "weekend":
        return f"每个周末 {clock}"
    return f"每天 {clock}"


def is_due(rule: Automation, now: datetime | None = None) -> bool:
    """到点了吗？用「今天是否已经跑过」做幂等，服务重启也能补上。"""
    now = now or datetime.now()
    if not rule.enabled:
        return False
    if rule.last_run_at and rule.last_run_at.date() == now.date():
        return False

    # 还没到今天的执行时间
    if (now.hour, now.minute) < (rule.hour, rule.minute):
        return False

    if rule.freq == "weekly":
        return now.weekday() == int(rule.weekday if rule.weekday is not None else 0)
    if rule.freq == "workday":
        return now.weekday() < 5
    if rule.freq == "weekend":
        return now.weekday() >= 5
    if rule.freq == "monthly":
        # 「每月 31 号」在小月没有 31 号，夹到当月最后一天，
        # 否则 2 月、4 月、6 月、9 月、11 月永远不触发
        last_day = calendar.monthrange(now.year, now.month)[1]
        return now.day == min(int(rule.day_of_month or 1), last_day)
    return True


def run_now(db: Session, rule: Automation, trigger: str = "automation") -> dict:
    """立刻执行一条规则：让目标 Agent 按 prompt 干活，结果写回规则并推一条通知。"""
    from .orchestrator import run_agent
    from .proactive import push

    started = datetime.now()
    status, output = "success", ""
    try:
        run = run_agent(
            db,
            rule.agent_code,
            message=rule.prompt or "请根据当前数据给出一条具体建议",
            trigger=trigger,
            use_llm=True,
        )
        output = run.output_text or ""
    except Exception as exc:  # noqa: BLE001
        status, output = "failed", f"执行失败：{exc}"

    rule.last_run_at = datetime.now()
    rule.last_status = status
    rule.last_output = output[:2000]
    rule.run_count += 1
    db.commit()

    if output:
        push(
            db,
            f"automation_{rule.id}",
            f"{rule.name} · 自动执行完成",
            output,
            rule.agent_code,
            "info" if status == "success" else "warn",
            {
                "automation_id": rule.id,
                "elapsed_ms": int((datetime.now() - started).total_seconds() * 1000),
            },
        )
    return {"status": status, "output": output, "automation_id": rule.id}


def tick(db: Session) -> list[str]:
    """调度器心跳：把到点的规则全部跑一遍，返回执行过的规则名。"""
    from sqlalchemy import select

    ran: list[str] = []
    rules = db.scalars(select(Automation).where(Automation.enabled.is_(True))).all()
    now = datetime.now()
    for rule in rules:
        if not is_due(rule, now):
            continue
        try:
            run_now(db, rule)
            ran.append(rule.name)
        except Exception:  # noqa: BLE001
            continue
    return ran
