"""自然语言任务解析：正则优先，LLM 兜底。"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .llm import available, chat_completion, extract_json

WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "knowledge": [
        "学习", "读书", "看书", "阅读", "读完", "看完", "学完", "课程", "复习",
        "背单词", "背", "论文", "考试", "笔记", "刷题", "教程",
    ],
    "health": ["跑步", "运动", "健身", "锻炼", "早起", "睡觉", "喝水", "体检", "拉伸", "游泳", "骑车", "体重"],
    "finance": ["记账", "存钱", "预算", "账单", "理财", "报销", "工资", "储蓄", "消费", "投资"],
    "mind": ["冥想", "日记", "复盘", "反思", "情绪", "正念", "感恩", "心理"],
    "efficiency": ["开发", "写代码", "接口", "联调", "会议", "汇报", "方案", "文档", "上线", "部署", "设计"],
}

# 用于从标题中剥离的时间 / 优先级修饰
STRIP_PATTERNS = [
    r"今天|今日|明天|明日|后天|大后天",
    r"(?:下|本|这)?(?:周|星期|礼拜)[一二三四五六日天]前?",
    r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日号]?前?",
    r"\d{1,2}月\d{1,2}[日号]前?",
    r"\d{1,2}号前?",
    r"\d{1,2}\s*天后",
    r"每天|每周|每月|每年",
    r"(?:上午|下午|中午|晚上|早上|凌晨)?\s*\d{1,2}\s*[点:：]\s*\d{0,2}\s*分?前?",
    r"(?:上午|下午|中午|晚上|早上|凌晨)?\s*[一二三四五六七八九十两]{1,3}\s*点\s*(?:半|[一二三四五六七八九十]{1,3}\s*分)?\s*前?",
    r"(?:上午|下午|中午|晚上|早上|凌晨)(?![茶饭])",
    r"[Pp][1-4]",
    r"最高优先级|最优先级|最高优先|最优先|紧急|很紧急|非常重要|很重要|(?:很)?重要|不急|有空再做",
    r"帮我|记得|需要|安排一下|安排|要",
]

PRIORITY_PATTERNS = [
    (1, r"[Pp]1|最高优先级|最优先级|最优先|最高优先|紧急|很紧急|非常重要"),
    (2, r"[Pp]2|很重要|重要"),
    (3, r"[Pp]3"),
    (4, r"[Pp]4|不急|有空"),
]


def _parse_priority(text: str) -> int | None:
    for value, pattern in PRIORITY_PATTERNS:
        if re.search(pattern, text):
            return value
    return None


def _parse_domain(text: str) -> str | None:
    for domain, words in DOMAIN_KEYWORDS.items():
        if any(w in text for w in words):
            return domain
    return None


def _parse_date(text: str, today: date) -> date | None:
    if re.search(r"大后天", text):
        return today + timedelta(days=3)
    if re.search(r"后天", text):
        return today + timedelta(days=2)
    if re.search(r"明天|明日", text):
        return today + timedelta(days=1)
    if re.search(r"今天|今日", text):
        return today

    m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    m = re.search(r"(\d{1,2})月(\d{1,2})[日号]", text)
    if m:
        try:
            d = date(today.year, int(m.group(1)), int(m.group(2)))
            return d if d >= today else date(today.year + 1, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None

    m = re.search(r"(\d{1,2})\s*天后", text)
    if m:
        return today + timedelta(days=int(m.group(1)))

    m = re.search(r"(下|本|这)?(?:周|星期|礼拜)([一二三四五六日天])", text)
    if m:
        target = WEEKDAY_MAP[m.group(2)]
        if m.group(1) == "下":
            delta = 7 - today.weekday() + target
        else:
            delta = target - today.weekday()
            if delta < 0:
                delta += 7
        return today + timedelta(days=delta)

    # 只说了「下周」没说哪天：算到下周最后一天。
    # 排到下周一等于给它制造假紧急，宁可留到周末前。
    if re.search(r"下(?:周|星期|礼拜)(?![一二三四五六日天])", text):
        return today + timedelta(days=(7 - today.weekday()) + 6)

    return None


def _clean_title(text: str) -> str:
    title = text
    for pattern in STRIP_PATTERNS:
        title = re.sub(pattern, " ", title)
    # 只在句尾剥「下周 / 本周」：句中的「本周消费账单」是真的内容，不能动
    title = re.sub(r"\s*(?:下|本|这)(?:周|星期|礼拜)\s*$", " ", title)
    title = re.sub(r"\s+的", "的", title)
    title = re.sub(r"\s{2,}", " ", title).strip(" ，,。.、；;：:!！?？")
    return title[:120]


def parse_by_rule(text: str, today: date | None = None) -> dict:
    today = today or date.today()
    priority = _parse_priority(text)
    domain = _parse_domain(text)
    due = _parse_date(text, today)
    title = _clean_title(text) or text.strip()[:120]

    confidence = 0.2
    if due:
        confidence += 0.3
    if priority:
        confidence += 0.25
    if domain:
        confidence += 0.2
    if len(title) >= 4:
        confidence += 0.15

    final_priority = priority or 2
    xp = {1: 30, 2: 20, 3: 15, 4: 10}[final_priority]

    return {
        "title": title,
        "domain": domain or "efficiency",
        "priority": final_priority,
        "due_date": due,
        "xp_reward": xp,
        "confidence": round(min(confidence, 0.95), 2),
        "source": "rule",
        "matched": {
            "date": due.isoformat() if due else None,
            "priority": priority,
            "domain": domain,
        },
    }


def parse_by_llm(text: str, today: date) -> dict | None:
    if not available():
        return None
    prompt = (
        f"今天是 {today.isoformat()}（周{'一二三四五六日'[today.weekday()]}）。\n"
        f"把用户这句话解析成一个任务，只输出 JSON，不要解释：\n"
        '{"title": "简洁的任务标题", "domain": "knowledge|health|efficiency|finance|mind", '
        '"priority": 1, "due_date": "YYYY-MM-DD 或 null", "xp_reward": 20}\n'
        "规则：\n"
        "1. title 去掉时间和优先级修饰词，保留动作和对象\n"
        "2. 没提日期则 due_date 为 null；提到「周五前」「下周」要换算成具体日期\n"
        "3. 没提优先级则 priority 为 2；「紧急/最高」为 1，「有空」为 4\n"
        "4. xp_reward 在 10-50 之间，与优先级正相关\n"
        f"\n用户原句：{text}"
    )
    raw = chat_completion(
        [{"role": "user", "content": prompt}], temperature=0.1, max_tokens=300, json_mode=True
    )
    data = extract_json(raw or "")
    if not data or not data.get("title"):
        return None

    due = None
    if data.get("due_date"):
        try:
            due = date.fromisoformat(str(data["due_date"])[:10])
        except ValueError:
            due = None

    priority = int(data.get("priority") or 2)
    priority = min(4, max(1, priority))

    return {
        "title": str(data["title"])[:120],
        "domain": data.get("domain") if data.get("domain") in DOMAIN_KEYWORDS else "efficiency",
        "priority": priority,
        "due_date": due,
        "xp_reward": int(data.get("xp_reward") or {1: 30, 2: 20, 3: 15, 4: 10}[priority]),
        "confidence": 0.9,
        "source": "llm",
        "matched": {
            "date": due.isoformat() if due else None,
            "priority": priority,
            "domain": data.get("domain"),
        },
    }


def parse_task(text: str) -> dict:
    """解析策略：规则先跑，置信度低再交给 LLM 兜底。"""
    today = date.today()
    result = parse_by_rule(text, today)
    if result["confidence"] < 0.6 or len(result["title"]) < 3:
        llm_result = parse_by_llm(text, today)
        if llm_result:
            return llm_result
    return result
