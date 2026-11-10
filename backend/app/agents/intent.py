"""全局意图路由：把一句话分派给最合适的 Agent。"""
from __future__ import annotations

from .llm import available, chat_completion, extract_json
from .registry import AGENT_MAP

# (agent_code, 关键词, 命中后的解释)
INTENT_RULES: list[tuple[str, list[str], str]] = [
    (
        "coach",
        ["学习", "读书", "看书", "背单词", "课程", "考试", "复习", "论文", "笔记",
         "怎么学", "学不会", "记不住", "理解不了", "刷题"],
        "这是在问学习与知识吸收，交给学习教练",
    ),
    (
        "guardian",
        ["睡", "熬夜", "失眠", "运动", "健身", "跑步", "健康", "精力", "好累", "疲惫",
         "习惯", "坚持", "早起", "体重", "饮食"],
        "这涉及身体状态与习惯维持，交给健康管家",
    ),
    (
        "banker",
        ["钱", "记账", "存钱", "储蓄", "预算", "消费", "花销", "工资", "理财",
         "省钱", "冲动", "账单"],
        "这是财务与消费问题，交给财务官",
    ),
    (
        "reviewer",
        ["复盘", "总结", "这周", "本周", "回顾", "瓶颈", "反思", "问题在哪",
         "为什么总是", "情绪", "内耗"],
        "这需要归因与复盘，交给复盘官",
    ),
    (
        "planner",
        ["安排", "任务", "优先级", "时间", "计划", "先做", "怎么排", "今天做什么",
         "明天", "来不及", "待办", "拖延"],
        "这是时间与优先级问题，交给日程规划师",
    ),
]

ROUTE_SYSTEM = (
    "你是意图路由器。把用户这句话分派给最合适的一个 Agent，只输出 JSON：\n"
    '{"agent": "code", "reason": "一句话理由", "confidence": 0.0-1.0}\n'
    "可选 code：\n"
    "- planner：时间安排、任务优先级、拖延、今天做什么\n"
    "- coach：学习、知识吸收、考试、技能训练\n"
    "- guardian：健康、睡眠、运动、习惯坚持、精力\n"
    "- banker：金钱、记账、储蓄、消费\n"
    "- reviewer：复盘、归因、情绪、总结这周\n"
)


def _rule_route(message: str) -> tuple[str, str, float] | None:
    scores: dict[str, int] = {}
    for code, words, _ in INTENT_RULES:
        hits = sum(1 for w in words if w in message)
        if hits:
            scores[code] = hits
    if not scores:
        return None

    best = max(scores, key=lambda k: scores[k])
    top = scores[best]
    rivals = [v for k, v in scores.items() if k != best]
    runner_up = max(rivals) if rivals else 0

    if top >= 2 and top > runner_up:
        confidence = 0.85
    elif top == 1 and not rivals:
        confidence = 0.7
    elif top > runner_up:
        confidence = 0.62
    else:
        return None

    reason = next(r for c, _, r in INTENT_RULES if c == best)
    return best, reason, confidence


def _llm_route(message: str) -> tuple[str, str, float] | None:
    if not available():
        return None
    raw = chat_completion(
        [
            {"role": "system", "content": ROUTE_SYSTEM},
            {"role": "user", "content": message},
        ],
        temperature=0.1,
        max_tokens=200,
        json_mode=True,
    )
    data = extract_json(raw or "")
    if not data:
        return None
    code = str(data.get("agent", "")).strip()
    if code not in AGENT_MAP:
        return None
    reason = str(data.get("reason") or "由模型判断的最相关领域")
    try:
        confidence = float(data.get("confidence") or 0.6)
    except (TypeError, ValueError):
        confidence = 0.6
    return code, reason, min(max(confidence, 0.0), 1.0)


def route_intent(message: str, force: str = "auto") -> tuple[str, str, str, float]:
    """返回 (agent_code, reason, method, confidence)。

    `force` 给评测台用：
    - `auto`（默认）线上行为，规则置信度够就用规则，否则问模型；
    - `rule` 只跑规则，用来量「没有模型时这套系统还剩多少」；
    - `llm` 只跑模型，用来量「模型到底比规则强多少」。

    分开量是必要的：只看 `auto` 的准确率，永远说不清提升是模型带来的
    还是规则本来就够——而这恰好是「要不要为这个功能付 token 钱」的唯一依据。
    """
    rule = _rule_route(message)

    if force == "rule":
        if rule:
            code, reason, conf = rule
            return code, reason, "rule", conf
        return "planner", "没有识别到明确领域，默认交给日程规划师统筹", "fallback", 0.4

    if force == "llm":
        llm = _llm_route(message)
        if llm:
            code, reason, conf = llm
            return code, reason, "llm", conf
        if rule:
            code, reason, conf = rule
            return code, reason, "rule", conf
        return "planner", "模型不可用且没有命中关键词，默认交给日程规划师统筹", "fallback", 0.4

    if rule and rule[2] >= 0.7:
        code, reason, conf = rule
        return code, reason, "rule", conf

    llm = _llm_route(message)
    if llm:
        code, reason, conf = llm
        return code, reason, "llm", conf

    if rule:
        code, reason, conf = rule
        return code, reason, "rule", conf

    return "planner", "没有识别到明确领域，默认交给日程规划师统筹", "fallback", 0.4
