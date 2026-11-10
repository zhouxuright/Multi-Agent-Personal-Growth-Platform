"""目标反推（F）：一句话目标 → 一份可确认的执行计划。

解决的问题：
现在建目标、拆任务、配习惯是三步手工活，而且大部分人拆不出来——
「三个月跑完半马」到底这周该做什么，才是真正卡住的地方。

做法：
不直接落库，而是生成一份 **计划卡**（复用 C 的计划-确认-执行）。
理由和 C 一样：一次建 1 个目标 + 5 个任务 + 2 个习惯，模型只要有一处理解偏了，
用户就得挨个删。先看再执行，一次撤销能全退掉。

两条路径：
- 有 Key：让模型按目标给出结构化拆解（领域、任务、习惯、时间点）
- 没 Key：按领域模板生成，保证任何情况下都有可用的骨架
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from sqlalchemy.orm import Session

from ..models import Plan
from . import decision as dec
from .llm import available, chat_message

# 领域 → 中文名。决策日志里要写人话，不能直接甩 health / knowledge
DOMAIN_LABEL = {
    "health": "身体",
    "knowledge": "学习",
    "finance": "财务",
    "efficiency": "效率",
    "mind": "心态",
}

# 关键词 → 领域。用于用户没说领域时自动判断
DOMAIN_HINTS: dict[str, tuple[str, ...]] = {
    # 「泳」单独列出来：「学会自由泳」里没有连续的「游泳」二字，
    # 只靠「游泳」会漏，结果被判成学习类
    "health": (
        "跑", "半马", "马拉松", "健身", "减脂", "瘦", "增肌", "睡", "运动",
        "体能", "游泳", "泳", "骑行", "拉伸", "体检",
        # 「体脂降到 18%」这类目标一个词都不命中上面，会掉进默认的学习类
        "体脂", "体重", "减重", "卡路里", "热量", "作息", "早睡", "饮食",
    ),
    "knowledge": ("学", "考试", "考研", "证书", "读书", "背", "英语", "编程", "课程", "掌握", "论文"),
    "finance": (
        "存", "攒", "预算", "理财", "还债", "省钱", "投资", "存款", "花销",
        "开销", "月薪", "钱", "账单", "开支", "消费",
    ),
    "efficiency": ("效率", "项目", "上线", "交付", "早起", "时间", "拖延", "产出", "复盘", "计划表"),
    "mind": ("焦虑", "内耗", "情绪", "冥想", "心态", "压力", "专注"),
}

# 每个领域的兜底拆解：任务是「有终点的」，习惯是「要重复的」
TEMPLATES: dict[str, dict] = {
    "health": {
        "description": "把体能拉到能稳定完成目标强度的水平",
        "tasks": [
            ("盘点当前体能基线并记录", 3, 2),
            ("定下每周训练安排与休息日", 5, 2),
            ("完成一次目标强度的测试", 10, 1),
        ],
        "habits": [("每周运动 3 次，每次 30 分钟", 3, "🏃"), ("每天睡够 7 小时", 7, "😴")],
    },
    "knowledge": {
        "description": "把目标知识拆成可验证的阶段，逐段过关",
        "tasks": [
            ("列出知识大纲与薄弱点", 3, 1),
            ("完成第一轮系统学习", 14, 2),
            ("做一次自测，标出没掌握的部分", 21, 2),
        ],
        "habits": [("每天专注学习 45 分钟", 7, "📚"), ("每周复盘一次学习笔记", 1, "📝")],
    },
    "finance": {
        "description": "先看清钱去哪了，再定一个能执行的上限",
        "tasks": [
            ("盘点近三个月支出结构", 3, 1),
            ("设定月度预算上限并写进习惯", 5, 2),
            ("找出三项可立刻砍掉的支出", 7, 2),
        ],
        "habits": [("每天记一笔账", 7, "💰")],
    },
    "efficiency": {
        "description": "减少并行承诺，把带宽集中在少数关键产出上",
        "tasks": [
            ("列出当前所有在推进的承诺", 2, 1),
            ("砍掉或推迟三项低价值事项", 4, 2),
            ("定义本周唯一的关键产出", 5, 1),
        ],
        "habits": [("每天开始前写下三件要事", 7, "🎯")],
    },
    "mind": {
        "description": "先识别内耗来源，再建立每天的情绪缓冲",
        "tasks": [
            ("写下当前最大的三个内耗来源", 2, 1),
            ("为每个来源写一条可执行的对策", 5, 2),
        ],
        "habits": [("每天 10 分钟冥想", 7, "🧘"), ("每天写三行情绪日志", 7, "🖊️")],
    },
}

DECOMPOSE_RULE = (
    "你是目标拆解器。把用户给的目标拆成「能立刻落地的任务」和「要重复的习惯」。\n"
    "只输出 JSON，不要解释，不要 Markdown 代码块。格式：\n"
    '{"domain":"health|knowledge|finance|efficiency|mind",'
    '"description":"一句话达成标准",'
    '"tasks":[{"title":"任务标题","offset_days":3,"priority":2}],'
    '"habits":[{"name":"习惯名称","target_per_week":3,"icon":"🏃"}]}\n'
    "要求：\n"
    "- 任务 3-5 条，必须有明确终点，offset_days 是距今天的天数，要落在目标日期之前\n"
    "- 习惯 1-2 条，动词开头，小到当天就能做\n"
    "- 优先级 1 最高 4 最低，只有真正卡住全局的才给 1\n"
    "- 不要写「制定计划」这类空动作，要写能直接开始的事"
)


def guess_domain(title: str) -> str:
    scores = {d: sum(1 for w in words if w in title) for d, words in DOMAIN_HINTS.items()}
    best = max(scores, key=lambda d: scores[d])
    return best if scores[best] else "knowledge"


def _as_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _llm_draft(title: str, target: date | None, domain: str) -> dict | None:
    """让模型给结构化拆解。任何一步不合规就返回 None，交给模板兜底。"""
    if not available():
        return None
    if target:
        horizon = f"目标日期 {target.isoformat()}（距今 {(target - date.today()).days} 天）"
    else:
        horizon = "未指定目标日期，按 8 周规划"
    payload = [
        {"role": "system", "content": DECOMPOSE_RULE},
        {"role": "user", "content": f"目标：{title}\n初步判断领域：{domain}\n{horizon}"},
    ]
    msg = chat_message(payload, temperature=0.4, max_tokens=700)
    if not msg:
        return None
    raw = (msg.get("content") or "").strip()
    raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not data.get("tasks"):
        return None

    tasks = []
    for item in (data.get("tasks") or [])[:5]:
        if not isinstance(item, dict) or not str(item.get("title") or "").strip():
            continue
        tasks.append(
            {
                "title": str(item["title"]).strip()[:120],
                "offset_days": max(1, min(120, int(item.get("offset_days") or 7))),
                "priority": max(1, min(4, int(item.get("priority") or 2))),
            }
        )
    if not tasks:
        return None

    habits = []
    for item in (data.get("habits") or [])[:2]:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            continue
        habits.append(
            {
                "name": str(item["name"]).strip()[:60],
                "target_per_week": max(1, min(7, int(item.get("target_per_week") or 7))),
                "icon": str(item.get("icon") or "✅")[:4],
            }
        )

    return {
        "domain": data.get("domain") if data.get("domain") in TEMPLATES else domain,
        "description": str(data.get("description") or "").strip()[:200],
        "tasks": tasks,
        "habits": habits,
        "source": "llm",
    }


def _template_draft(title: str, target: date | None, domain: str) -> dict:
    tpl = TEMPLATES[domain]
    span = (target - date.today()).days if target else 56
    tasks = []
    for text, offset, priority in tpl["tasks"]:
        # 目标日很短时按比例压缩，别把任务排到目标之后
        off = max(1, min(offset, max(2, int(span * 0.8))))
        tasks.append({"title": text, "offset_days": off, "priority": priority})
    habits = [
        {"name": name, "target_per_week": per_week, "icon": icon}
        for name, per_week, icon in tpl["habits"]
    ]
    return {
        "domain": domain,
        "description": tpl["description"],
        "tasks": tasks,
        "habits": habits,
        "source": "template",
    }


def decompose(
    db: Session,
    title: str,
    domain: str | None = None,
    target_date: str | None = None,
    agent_code: str = "planner",
    use_llm: bool = True,
) -> Plan:
    """生成一份待确认的目标拆解计划。不落任何目标/任务/习惯。"""
    title = (title or "").strip()
    if len(title) < 2:
        raise ValueError("目标说得太短了，比如「三个月跑完半马」")

    target = _as_date(target_date)
    picked_domain = domain if domain in TEMPLATES else guess_domain(title)

    draft = _llm_draft(title, target, picked_domain) if use_llm else None
    if draft is None:
        draft = _template_draft(title, target, picked_domain)

    today = date.today()
    steps: list[dict] = [
        {
            "tool": "create_goal",
            "label": "创建目标",
            "desc": f"建目标「{title}」" + (f"，目标日 {target.isoformat()}" if target else ""),
            "args": {
                "title": title[:128],
                "domain": draft["domain"],
                "description": draft["description"],
                "target_date": target.isoformat() if target else None,
            },
        }
    ]

    for task in draft["tasks"]:
        due = today + timedelta(days=int(task["offset_days"]))
        if target and due > target:
            due = target
        steps.append(
            {
                "tool": "create_task",
                "label": "创建任务",
                "desc": f"{task['title']}（{due.isoformat()} 前）",
                "args": {
                    "title": task["title"],
                    "domain": draft["domain"],
                    "priority": task["priority"],
                    "due_date": due.isoformat(),
                    # 执行时替换成上一步新建的目标 id
                    "link_goal": True,
                },
            }
        )

    for habit in draft["habits"]:
        steps.append(
            {
                "tool": "create_habit",
                "label": "创建习惯",
                "desc": f"{habit['name']}（每周 {habit['target_per_week']} 次）",
                "args": {
                    "name": habit["name"],
                    "domain": draft["domain"],
                    "target_per_week": habit["target_per_week"],
                    "icon": habit["icon"],
                },
            }
        )

    plan = Plan(
        agent_code=agent_code,
        title=f"目标反推：{title}"[:120],
        summary=(
            f"拆成 {len(draft['tasks'])} 个任务 + {len(draft['habits'])} 个习惯，"
            f"领域「{draft['domain']}」"
            + (f"，{target.isoformat()} 前完成" if target else "")
            + ("（模型拆解）" if draft["source"] == "llm" else "（模板拆解）")
        )[:400],
        steps=steps,
        status="pending",
    )
    db.add(plan)
    db.commit()
    db.refresh(plan)

    # 拆解决策留档：领域怎么判的、节奏怎么排的、为什么配这几个习惯
    hits = [w for w in DOMAIN_HINTS.get(picked_domain, ()) if w in title][:3]
    label = DOMAIN_LABEL.get(picked_domain, picked_domain)
    if hits:
        domain_why = f"领域判为「{label}」，因为目标里出现 {'、'.join(hits)}"
    elif domain:
        domain_why = f"领域用你指定的「{label}」"
    else:
        domain_why = f"目标里没命中任何领域关键词，按默认归到「{label}」"
    rationale = [
        domain_why,
        f"拆成 {len(draft['tasks'])} 个有终点的任务，截止日从近到远依次压到目标日之前",
        f"配 {len(draft['habits'])} 个要重复的习惯，负责日常执行面而不是结果",
    ]
    if target:
        rationale.append(f"按 {target.isoformat()} 倒推，最后一项任务不晚于该日")
    dec.log(
        db,
        "decompose",
        f"目标拆解：{title} → {len(draft['tasks'])} 任务 + {len(draft['habits'])} 习惯",
        rationale,
        {
            "goal": title[:80],
            "domain": picked_domain,
            "target_date": target.isoformat() if target else "",
            "source": draft["source"],
        },
        0.8 if draft["source"] == "llm" else 0.55,
        "llm" if draft["source"] == "llm" else "rule",
        agent_code,
        "plan",
        plan.id,
    )
    return plan
