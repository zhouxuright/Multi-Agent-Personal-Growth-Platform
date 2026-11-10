"""每轮回答后的追问按钮：3~5 条，必须和这一轮真的有关。

## 为什么不能每个 Agent 写死三条

改之前 `SUGGESTIONS` 是静态的：问「我这周状态怎么样」和问「帮我拆目标」，
下面推的追问一模一样。用户点「为什么是这个顺序？」时，上一轮根本没在讲顺序，
点下去就是答非所问——**比不给按钮更糟**，因为它浪费了一次点击，
还暴露了「按钮是假的」这件事。

追问必须由「这一轮到底发生了什么」决定，所以按四层取，而且分强弱：

| 层 | 强弱 | 触发条件 | 例子 |
|---|---|---|---|
| 动作后置 | 强 | 本轮真的调了工具 | 刚建了任务 → 「刚建的『写周报』排到今天几点？」 |
| 问题实体 | 强 | 问题里点了名 | 问 FastAPI 目标 → 「『30 天掌握 FastAPI』卡在哪一步？」 |
| 数据缺口 | 强 | `ctx` 里有真实的逾期 / 断签 / 低分 | 「这 3 个逾期任务，先砍哪个？」 |
| 通用数据 / 引用 / 兜底 | 弱 | 强层凑不满 3 条时补位 | 「这周已完成 6 项，排期是不是太松了？」 |

**为什么要分强弱**：一开始是平铺的，按顺序取前五条。结果强层只出 2 条时，
弱层就被顶进前五——planner 和 coach 问不同的事，五个按钮里三个一模一样。
用户一眼就看出按钮没读他的话。弱层只用来补到 3 条，强层够就一条不取。

## 三条约束

1. **每条都得能答**。带具体名字和数字，模型才给得出具体回答；
   泛泛的「怎么处理逾期任务」只能换回一段泛泛的建议，用户问一次就不点了。
2. **不推已经问过的**。本轮问题 + 最近几轮问题都要排除，否则用户点了原地转圈。
3. **3 到 5 条**。少于 3 条显得没想法，多于 5 条选择困难。

## 为什么不用 LLM 生成

无 Key 时要能用。而且追问质量的关键是「绑到真实数据上」而不是「措辞好听」——
规则能做到前者，模型反而容易生成「你还可以问我关于时间管理的问题」这类废话。
"""
from __future__ import annotations

import re

# 上限与下限。少于 3 条显得没想法，多于 5 条用户挑不过来。
MAX_N = 5
MIN_N = 3

# 兜底池。比「刚好 3 条」多写一条：被去重过滤掉之后还够 MIN_N。
FALLBACK: dict[str, tuple[str, ...]] = {
    "planner": (
        "为什么是这个顺序？",
        "只剩 2 小时怎么安排？",
        "帮我砍掉不重要的",
        "这些任务里哪些其实可以不做？",
    ),
    "coach": (
        "这个目标该怎么拆？",
        "我怎么检验自己学会了？",
        "最近学习效率为什么低？",
        "下一步最小的一步是什么？",
    ),
    "guardian": (
        "哪个习惯最容易断？",
        "怎么降低启动摩擦？",
        "精力不够怎么办？",
        "断了两天怎么接回来？",
    ),
    "banker": (
        "这个月怎么提高储蓄率？",
        "哪些支出该砍？",
        "怎么避免冲动消费？",
        "这笔钱花得值吗？",
    ),
    "reviewer": (
        "我这周最大的问题是什么？",
        "下周该做什么实验？",
        "我的瓶颈在哪？",
        "哪个目标其实该放弃？",
    ),
}

# 动作后置：用户刚看到数据被改了，最想知道的是「接下来呢」。
# 键是 tools.TOOLS 里的工具名，值里的 `{title}` 会用动作参数填。
_AFTER_ACTION: dict[str, tuple[str, ...]] = {
    "create_task": ("刚建的「{title}」排到今天几点？",),
    "create_goal": ("「{title}」先拆成哪三步？", "这个目标多久检验一次进度？"),
    "create_habit": ("「{title}」固定在哪天做？", "怎么保证第一周不断？"),
    "complete_task": ("今天还剩哪些没做？", "这波完成推进了哪个目标？"),
    "reschedule_task": ("改期之后还来得及吗？", "这条为什么一直往后拖？"),
    "set_priority": ("按新优先级今天先做哪件？", "剩下的还要调顺序吗？"),
    "checkin_habit": ("连续天数还能撑多久？", "断了之后怎么快速接回来？"),
    "create_journal": ("今天情绪偏低的原因是什么？", "明天最该改的一件事是什么？"),
    "handoff": ("接手的 Agent 会改哪些地方？", "需要我把背景再补一句吗？"),
    "propose_plan": ("这个计划哪一步风险最大？", "如果只做前两步，做哪两步？"),
    "weekly_stats": ("哪一项比上周退步了？", "下周最该先补哪块？"),
}

# 同一条动作，建了 1 个和建了好几个，问法不一样。
# 只建了一条还说「这几个新任务」是明显的穿帮——用户刚看着一条任务出现，
# 按钮却像在说别人的事，这条追问就废了。
_AFTER_ACTION_ONE: dict[str, tuple[str, ...]] = {
    "create_task": ("「{title}」要不要挂到某个目标上？",),
}
_AFTER_ACTION_MANY: dict[str, tuple[str, ...]] = {
    "create_task": ("这几个新任务哪个最该先做？",),
}

# 每个 Agent 关心哪类缺口。不按职责过滤的话，任何问题都会先冒出
# 「逾期任务 / 体重目标 / 健康分」这三条，换个 Agent 问也一模一样——
# 那就又变回静态追问了，只是换了个写法。
GAP_FOCUS: dict[str, tuple[str, ...]] = {
    "planner": ("overdue", "goal"),
    "coach": ("goal", "radar"),
    "guardian": ("habit", "mood"),
    "banker": ("goal", "radar"),
    "reviewer": ("mood", "radar", "goal"),
}
DEFAULT_FOCUS: tuple[str, ...] = ("overdue", "goal", "habit", "mood", "radar")

# 问题里没提到具体对象时，按 Agent 的本职领域挑缺口。
# 不然「储蓄率怎么样」会被推一条「体重目标还差 55%」，明显不对路。
# reviewer 刻意不设：复盘官看全局，只盯一个领域反而丢信息。
AGENT_DOMAIN: dict[str, str] = {
    "coach": "knowledge",
    "guardian": "health",
    "banker": "finance",
}

# 缺口层最多贡献几条。留位置给动作层和 Agent 兜底，
# 否则 5 条全是「你的数据有什么问题」，看起来像体检报告而不是追问。
MAX_GAPS = 2

# 强层不足 3 条时，弱层补到几条。补到 4 而不是 3：
# 3 条是下限，看起来像「勉强凑够」；4 条才像真想过一轮。5 条容易选择困难。
WEAK_FILL = 4

# 只用来去掉「措辞不同但其实是同一个问题」的差异，不改变语义
_NOISE = re.compile(r"[\s，。？！、,.?!「」『』\"'：:；;（）()]")


def _norm(s: str) -> str:
    return _NOISE.sub("", s or "")


def _title_of(action: dict) -> str:
    """从动作参数里取标题/名称，用来把追问钉到具体对象上。"""
    args = action.get("args") or {}
    for key in ("title", "name"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:24]
    return ""


def _after_actions(actions: list[dict]) -> list[str]:
    """本轮执行了动作 → 追问「接下来呢」。失败的动作不追问，先让用户看到错误。"""
    # 先数一遍同一种动作出现了几次，决定用单数还是复数问法
    counts: dict[str, int] = {}
    for action in actions:
        if action.get("ok"):
            name = action.get("name") or ""
            counts[name] = counts.get(name, 0) + 1

    out: list[str] = []
    for action in actions:
        if not action.get("ok"):
            continue
        name = action.get("name") or ""
        base = _AFTER_ACTION.get(name)
        if not base:
            continue
        title = _title_of(action)
        extra = _AFTER_ACTION_ONE.get(name, ()) if counts.get(name, 0) <= 1 else _AFTER_ACTION_MANY.get(name, ())
        for tmpl in list(base) + list(extra):
            # 模板里要标题但动作没带标题时跳过，否则会出现「刚建的「」排到几点」
            if "{title}" in tmpl and not title:
                continue
            out.append(tmpl.format(title=title))
    return out


def _mentions(question: str, title: str) -> bool:
    """问题里有没有提到这个对象。

    用标题的 3 字滑窗去问题里找：中文标题足够区分，英文名（FastAPI）本身就超过
    3 字也能命中。三字以内的短标题（「记账」）直接整串比。
    """
    if not title or not question:
        return False
    title = title.strip()
    if len(title) <= 3:
        return title in question
    return any(title[i : i + 3] in question for i in range(len(title) - 2))


def _from_question_entities(ctx: dict, question: str) -> list[str]:
    """问题里点了名 → 追问就钉在它身上，别再随便挑一个。

    问「我这个 FastAPI 目标进展如何」，推「体重目标还差 55%」是最刺眼的一种
    答非所问——用户会觉得按钮根本没读他的问题。
    """
    out: list[str] = []
    for goal in ctx.get("goals") or []:
        if _mentions(question, goal.get("title") or ""):
            out.append(f"「{goal['title']}」现在卡在哪一步？")
            break
    for habit in ctx.get("habits") or []:
        if _mentions(question, habit.get("name") or ""):
            out.append(f"「{habit['name']}」想固定在哪几天？")
            break
    return out


# 话题深挖。用户点了一条追问之后，下一轮该顺着这个话题往里走，
# 而不是把上一轮的兄弟选项再摆一遍——那正是「点了等于没点」。
#
# 键是「当前问题里出现的词」，值是更深一层的问题，按「为什么 → 怎么办 → 直接做」排。
# 每个话题给 4 条而不是 2 条：连点两轮就用完的话，第三轮会整段退回固定文案，
# 静态感又回来了。最后一条故意写成指令（「帮我把…」），点下去会真的调工具。
_TOPIC_DEEPER: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("逾期", "拖了", "过期"),
        (
            "这些逾期的当初为什么会被排进去？",
            "以后怎么避免越拖越多？",
            "帮我把逾期的都改到明天",
            "逾期几次之后该考虑直接放弃？",
        ),
    ),
    (
        ("习惯", "打卡", "断签", "断了"),
        (
            "断掉的那天通常发生了什么？",
            "门槛降到多低才容易坚持？",
            "帮我把这个习惯的目标降到每周两次",
            "断了两天之后怎么接回来才不内疚？",
        ),
    ),
    (
        ("维度", "分数", "低分"),
        (
            "这一维低是缺任务还是缺完成？",
            "下周给它排多少时间合适？",
            "给我排一个补这一维的任务",
            "这一维和哪个目标关系最大？",
        ),
    ),
    (
        ("目标", "还差", "进度"),
        (
            "按现在的速度，到截止日能完成多少？",
            "这个目标要不要往下调一档？",
            "把这个目标拆成这周能做的三步",
            "卡住的地方是能力不够还是时间不够？",
        ),
    ),
    (
        ("原文", "记录", "依据"),
        (
            "这条依据和我的情况对得上吗？",
            "还有别的材料支持这个结论吗？",
            "把这条依据对应的记录调出来看看",
            "这些依据里哪条最关键？",
        ),
    ),
)


def _deeper(question: str, shown: set[str] | None = None) -> list[str]:
    """顺着当前问题的话题再往下问一层，最多两条。

    最多两条是有意的：四条一起给会把这轮的五格全占满，看着像「只会聊逾期」。
    配合 `shown` 过滤，就能一轮往下走两步——第一次问「为什么」，下次问「怎么办」，
    再下次给出「直接帮你改」的指令型选项。
    """
    skip = shown or set()
    for keys, probes in _TOPIC_DEEPER:
        if any(k in question for k in keys):
            fresh = [p for p in probes if _norm(p) not in skip]
            return fresh[:2]
    return []


def _turn_domain(question: str, ctx: dict, actions: list[dict]) -> str:
    """这一轮到底在聊哪个领域。空串表示「判断不出来，别按领域过滤」。

    不加这层的话，用户问「帮我记一下明天写完接口文档」（学习），
    追问里会冒出「体重目标还差 55%」——因为缺口层只挑全局第一个目标。
    用户一眼就看出按钮没读他这句话。

    判断顺序：本轮动作的参数 → 问题里点名的任务 → 问题里点名的目标。
    动作排第一，因为「刚建了什么」最能代表当轮焦点。
    """
    for action in actions:
        if not action.get("ok"):
            continue
        # 先看模型传的参数，再看工具真正落库的结果——参数可能没带 domain，
        # 但 `after` 里一定带着默认值（create_task 会补成 efficiency）
        for src in (action.get("args") or {}, action.get("after") or {}):
            dom = src.get("domain")
            if isinstance(dom, str) and dom.strip():
                return dom.strip()
    for task in ctx.get("tasks_todo") or []:
        if _mentions(question, task.get("title") or ""):
            dom = task.get("domain")
            if isinstance(dom, str) and dom.strip():
                return dom.strip()
    for goal in ctx.get("goals") or []:
        if _mentions(question, goal.get("title") or ""):
            dom = goal.get("domain")
            if isinstance(dom, str) and dom.strip():
                return dom.strip()
    return ""


def _gap_overdue(ctx: dict, domain: str | None) -> str | None:
    overdue = int(ctx.get("overdue_count") or 0)
    if overdue >= 3:
        return f"这 {overdue} 个逾期任务，先砍哪个？"
    if overdue:
        return f"还有 {overdue} 个逾期的，改期还是直接删？"
    return None


def _gap_goal(ctx: dict, domain: str | None) -> str | None:
    goals = ctx.get("goals") or []
    if domain:
        goals = [g for g in goals if g.get("domain") == domain]
    # 只挑一个目标问：一次给三个「还差 X%」等于没重点
    for goal in goals[:3]:
        progress = float(goal.get("progress") or 0)
        if goal.get("target_date") and progress < 70:
            return f"「{goal['title']}」还差 {round(100 - progress)}%，接下来怎么排？"
    return None


def _gap_habit(ctx: dict, domain: str | None) -> str | None:
    for habit in (ctx.get("habits") or [])[:4]:
        streak = int(habit.get("streak") or 0)
        week = int(habit.get("week_count") or 0)
        target = int(habit.get("target_per_week") or 1)
        if streak == 0 and week < target:
            return f"「{habit['name']}」这周只打了 {week} 次，降到每周几次能保住？"
    return None


def _gap_mood(ctx: dict, domain: str | None) -> str | None:
    mood = float(ctx.get("mood_avg") or 0)
    if 0 < mood <= 2:
        return f"最近情绪均值只有 {mood:.1f}，今天该砍掉哪件事？"
    return None


def _gap_radar(ctx: dict, domain: str | None) -> str | None:
    radar = ctx.get("radar") or []
    if not radar:
        return None
    # 指定领域时只看这一维：财务维度好好的，不该拿健康维度的低分去问财务 Agent
    pool = [r for r in radar if r.get("domain") == domain] if domain else radar
    if not pool:
        return None
    low = min(pool, key=lambda r: float(r.get("score") or 0))
    if float(low.get("score") or 0) < 50:
        # 「健康维度只有 36 分」比「健康 只有 36 分」顺，也点明是在说五维之一
        return f"{low.get('label')}维度只有 {low.get('score')} 分，最该补哪一块？"
    return None


_GAP_BUILDERS = {
    "overdue": _gap_overdue,
    "goal": _gap_goal,
    "habit": _gap_habit,
    "mood": _gap_mood,
    "radar": _gap_radar,
}


def _from_gaps(ctx: dict, code: str, question: str = "", actions: list[dict] | None = None) -> list[str]:
    """从数据里真实存在的缺口生成追问，按 Agent 职责挑最相关的最多两条。"""
    # 当轮话题的领域优先于 Agent 的默认领域：问接口文档就别推体重目标。
    # 两者都判断不出来时才退到 None（不过滤），此时只能靠 GAP_FOCUS 的职责顺序。
    domain = _turn_domain(question, ctx, actions or []) or AGENT_DOMAIN.get(code) or None
    out: list[str] = []
    for key in GAP_FOCUS.get(code, DEFAULT_FOCUS):
        text = _GAP_BUILDERS[key](ctx, domain)
        if text:
            out.append(text)
        if len(out) >= MAX_GAPS:
            break
    return out


# 通用探针也要按 Agent 换个说法。不换的话「这周已完成 6 项」会出现在每个
# Agent 的追问里，5 个按钮有 3 个是通用的，静态感又回来了。
_DONE_PROBE: dict[str, str] = {
    "planner": "这周已完成 {n} 项，排期是不是太松了？",
    "coach": "这周完成 {n} 项，学习产出对得起投入吗？",
    "guardian": "这周完成 {n} 项，身体这边跟上了吗？",
    "banker": "这周完成 {n} 项，财务那摊有没有落下？",
    "reviewer": "这周完成 {n} 项，比上周是多是少？",
}
_STREAK_PROBE: dict[str, str] = {
    "planner": "已经连续 {n} 天，明天要不要照这个强度排？",
    "coach": "连续 {n} 天在学，这个节奏能撑到目标日吗？",
    "guardian": "连续 {n} 天，哪个习惯最可能先断？",
    "banker": "连续 {n} 天记账，这个月能看出什么趋势？",
    "reviewer": "连续 {n} 天，这段状态是变好还是变差？",
}


def _generic_probes(ctx: dict, code: str = "") -> list[str]:
    """没有缺口可问时，从真实数据里挑一两个事实来问。

    不加这层的话，数据健康的时候追问会整段退回 `FALLBACK` 那四条固定文案，
    「静态感」就又回来了——用户换个问题问，看到的还是那四句。
    """
    out: list[str] = []
    done_week = int(ctx.get("done_week") or 0)
    if done_week:
        tmpl = _DONE_PROBE.get(code, "这周已完成 {n} 项，这个节奏算快还是慢？")
        out.append(tmpl.format(n=done_week))
    streak = int(ctx.get("streak") or 0)
    if streak >= 3:
        tmpl = _STREAK_PROBE.get(code, "已经连续 {n} 天，怎么保证明天不断？")
        out.append(tmpl.format(n=streak))
    return out


def _from_citations(citations: list[dict]) -> list[str]:
    """本轮引用了材料 → 追问「能给我看原文吗」。

    只给一条：这类追问比较通用，给多了会把动作层和 Agent 兜底挤掉，
    结果又是「问什么都差不多」。
    """
    if not citations:
        return []
    kinds = {c.get("kind") for c in citations}
    if "doc" in kinds:
        return ["这段在原文的哪个位置？"]
    # 只有任务/习惯/日志这类结构化记录时，说「原文」不成立
    return ["这几条记录分别是哪天的？"]


def _entity_of(text: str) -> str:
    """取追问里用「」括起来的实体名，用来保证同一个对象不被追问两次。"""
    match = re.search(r"「(.+?)」", text)
    return match.group(1) if match else ""


def _similar(a: str, b: str) -> bool:
    """两句话是不是在问同一件事（字符集重叠超过六成）。

    「这个月怎么提高储蓄率」和用户刚问的「这个月储蓄率怎么样」不是完全相同，
    但点下去等于原地转圈。精确去重抓不到这种情况。
    """
    if not a or not b:
        return False
    set_a, set_b = set(a), set(b)
    return len(set_a & set_b) / max(len(set_a), len(set_b)) > 0.6


def build(
    code: str,
    question: str,
    ctx: dict | None = None,
    meta: dict | None = None,
    actions: list[dict] | None = None,
    history: list | None = None,
    shown: list[str] | None = None,
) -> list[str]:
    """生成本轮的追问按钮。返回 3~5 条，去重后不足 MIN_N 用兜底补齐。

    `shown` 是上一轮已经展示过的按钮。避开它们，否则用户点完一条追问，
    下一轮看到的是同一份菜单少一条——点两次就腻了。
    但只是「优先避开」，凑不够 3 条时允许复用：宁可重复也不能只剩一个按钮。
    """
    ctx = ctx or {}
    meta = meta or {}

    # 上一轮展示过、这一轮要避开的那批。先算出来，深挖层要用它挑「还没问过的」
    just_shown = {_norm(s) for s in (shown or []) if s}

    # 本轮真的改了数据时不做话题深挖：动作层已经在问「接下来呢」，
    # 再叠一句「按现在的速度到截止日能完成多少」会把刚建的东西当成老目标来盘。
    #
    # 判据是 before/after 有没有值，不是「有没有动作」——`list_tasks` 这类只读查询
    # 也会出现在 actions 里，按「有动作」判会把该深挖的轮次也误跳掉。
    wrote = any(a.get("ok") and (a.get("before") or a.get("after")) for a in (actions or []))
    deeper = [] if wrote else _deeper(question, just_shown)

    # 强层：直接由「这一轮发生了什么」决定。换个 Agent 问同一件事，这里也一定不同。
    strong = (
        _after_actions(actions or [])
        + _from_question_entities(ctx, question)
        + deeper
        + _from_gaps(ctx, code, question, actions or [])
    )
    # 弱层：通用兜底。换 Agent 问会长得像，所以只在强层不够时才补位。
    # 不分层的话，强层只出 2 条时弱层会被顶进前五，结果 5 个按钮有 3 个各 Agent 通用——
    # 用户一眼就看出「按钮没读我这句话」。
    weak = (
        _generic_probes(ctx, code)
        + _from_citations(meta.get("citations") or [])
        + list(FALLBACK.get(code, ()))
    )

    # 本轮问题和最近几轮问题都不再推。history 的最后一条就是本轮问题
    # （`conversation.chat` 先落用户消息再查历史），所以不用单独加 question，
    # 但保留一行兜底：万一调用方传的 history 不含本轮，也不该把自己推回去。
    asked: list[str] = [_norm(question)]
    for item in (history or [])[-8:]:
        if getattr(item, "role", "") == "user":
            asked.append(_norm(getattr(item, "content", "")))
    seen = set(asked)

    picked: list[str] = []
    entities: set[str] = set()

    def take(pool: list[str], limit: int, allow_shown: bool = False) -> None:
        for text in pool:
            if len(picked) >= limit:
                return
            key = _norm(text)
            if not key or key in seen:
                continue
            if not allow_shown and key in just_shown:
                continue
            # 同一个对象只追问一次：「卡在哪一步」和「还差 75%」都指着同一个目标时，
            # 留先出现的那个就够了，两条并列只会显得没想法
            entity = _entity_of(text)
            if entity and entity in entities:
                continue
            if any(_similar(key, prev) for prev in asked):
                continue
            seen.add(key)
            if entity:
                entities.add(entity)
            picked.append(text)

    take(strong, MAX_N)
    if len(picked) < MIN_N:
        take(weak, WEAK_FILL)
    # 池子被前几轮掏空了，就允许复用刚展示过的——宁可重复也不能塌到一两条
    if len(picked) < MIN_N:
        take(strong + weak, MIN_N, allow_shown=True)

    # 用户连着问了很多轮，把兜底池也问完了，去重后可能只剩一两条。
    # 这时宁可在极小范围内重复，也不返回 1 个按钮——数量塌了用户会以为功能坏了。
    if len(picked) < MIN_N:
        for text in FALLBACK.get(code, ()) + ("这条建议的依据是什么？", "换个角度再说一次？"):
            if text not in picked:
                picked.append(text)
            if len(picked) >= MIN_N:
                break
    return picked[:MAX_N]
