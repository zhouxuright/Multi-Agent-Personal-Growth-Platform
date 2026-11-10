"""Agent 推理引擎：规则引擎（确定性、永远可用）+ 可选 LLM 升级。"""
from __future__ import annotations

import json

import httpx

from ..config import settings
from . import llm
from .registry import AGENT_MAP

PRIORITY_LABEL = {1: "P1", 2: "P2", 3: "P3", 4: "P4"}
DOMAIN_CN = {
    "knowledge": "知识",
    "health": "健康",
    "efficiency": "效率",
    "finance": "财务",
    "mind": "心智",
}
BLOCKS = ["09:00–10:30", "10:45–12:00", "14:00–15:30", "16:00–17:00", "20:00–21:00"]


# ---------------------------------------------------------------- 规则引擎
def _rule_planner(ctx: dict) -> str:
    todo = ctx["tasks_todo"]
    lvl = ctx["level"]
    lines = [
        f"## 🗓️ 今日作战地图 · {ctx['today'][5:].replace('-', '月')}日 {ctx['weekday']}",
        "",
        f"**状态基线**：Lv{lvl['level']} {lvl['level_name']} · 连续活跃 {ctx['streak']} 天 · "
        f"待办 {len(todo)} 项（逾期 {ctx['overdue_count']} 项）",
        "",
    ]

    if not todo:
        lines += [
            "**结论**：待办已清空，今天适合做「重要但不紧急」的事。",
            "",
            "### 建议动作",
            "1. 从长期目标里挑一个 30 分钟能推进的最小切片，先写进任务列表",
            "2. 用 20 分钟做一次「清空大脑」：把脑子里悬着的事全部倒出来",
            "3. 给本周留一个空白时段，不安排任何事",
            "",
            "**一句话**：空档期不是休息期，是补系统漏洞的窗口。",
        ]
        return "\n".join(lines)

    lines.append("### 优先级排序")
    lines.append("")
    for idx, t in enumerate(todo[:5], start=1):
        flag = PRIORITY_LABEL.get(t["priority"], "P2")
        overdue = " · ⚠️ 已逾期" if t["overdue"] else ""
        goal = f"（目标：{t['goal']}）" if t["goal"] else ""
        block = BLOCKS[min(idx - 1, len(BLOCKS) - 1)]
        reason = (
            "逾期任务优先清偿，避免心理负债累积"
            if t["overdue"]
            else "第一优先级，今天不推进就会阻塞后续任务"
            if t["priority"] == 1
            else "重要但不紧急，趁精力高峰推进能减少返工"
            if t["priority"] == 2
            else "可以放在精力次高峰处理"
        )
        lines.append(f"{idx}. **{flag} · {t['title']}**{goal}{overdue}")
        lines.append(f"   - 判断依据：{reason}")
        lines.append(f"   - 建议时间块：{block}（深度模式，关闭通知）")
        lines.append("")

    lines.append("### 时间块分配")
    lines.append("")
    lines.append("| 时段 | 任务 | 模式 |")
    lines.append("| --- | --- | --- |")
    for idx, t in enumerate(todo[:4]):
        mode = "深度" if idx < 2 else "推进"
        lines.append(f"| {BLOCKS[idx]} | {t['title'][:24]} | {mode} |")
    lines.append("")
    lines.append("**反拖延策略**：先做 5 分钟版本——只打开文件、只写第一行，不要求完成。")
    lines.append("")
    lines.append("**一句话**：今天只要拿下第一项，剩下的都会跟着动起来。")
    return "\n".join(lines)


def _rule_coach(ctx: dict) -> str:
    goals = [g for g in ctx["goals"] if g["domain"] == "knowledge"]
    tasks = [t for t in ctx["tasks_todo"] if t["domain"] == "knowledge"]
    lines = ["## 🎓 学习路径诊断", ""]

    if not goals:
        lines += [
            "**诊断**：当前没有活跃的知识类目标，学习处于「随缘状态」。",
            "",
            "### 建议",
            "1. 先立一个 30 天可验证的目标（例：能独立讲清一个主题）",
            "2. 把目标拆成 4 个周级里程碑，每个里程碑必须有产出物",
            "3. 产出物优先选「可被他人检验」的形式：文章、代码、讲解录音",
        ]
        return "\n".join(lines)

    main = max(goals, key=lambda g: g["progress"])
    lines.append(f"**当前主线**：{main['title']} · 进度 {main['progress']}%")
    if main["target_date"]:
        lines.append(f"**截止日**：{main['target_date']}")
    lines.append("")
    lines.append("### 缺口分析")
    if main["progress"] < 30:
        lines.append("- 处于启动期，最大的敌人是「准备过度」，先产出粗糙版本")
        unit = "用 25 分钟读完主题的第一章，并写下 3 句自己的话"
    elif main["progress"] < 70:
        lines.append("- 处于攻坚期，最大的敌人是「平台期挫败」，需要外部反馈")
        unit = "找一个具体问题做深挖，产出 1 页笔记并讲给一个人听"
    else:
        lines.append("- 处于收尾期，最大的敌人是「最后一公里放弃」，需要闭环")
        unit = "做一次完整复述测试：不看资料讲 5 分钟"
    lines.append("")
    lines.append("### 下一阶段最小单元")
    lines.append(f"1. **今天**：{unit}")
    lines.append("2. **明天**：把今天的内容用费曼技巧讲一遍（录音 3 分钟）")
    lines.append("3. **第 4 天**：回头做一次无提示自测，只测错题")
    lines.append("")
    if tasks:
        lines.append("### 待推进的学习任务")
        for t in tasks[:3]:
            lines.append(f"- {t['title']}（{PRIORITY_LABEL.get(t['priority'], 'P2')}）")
        lines.append("")
    lines.append("### 检验问题")
    lines.append("> 如果只能用一句话向完全不懂的人解释这个主题，你会怎么说？")
    lines.append("")
    lines.append("**间隔重复节奏**：今天 → 明天 → 第 4 天 → 第 7 天 → 第 15 天。")
    return "\n".join(lines)


def _rule_guardian(ctx: dict) -> str:
    habits = ctx["habits"]
    lines = ["## 💪 健康哨兵", ""]

    if not habits:
        lines += [
            "**诊断**：还没有建立任何健康习惯，系统缺少底座。",
            "",
            "### 从最小可执行开始",
            "1. 只选一个习惯，且小到不可能失败（例：每天喝第一杯水）",
            "2. 绑定在已有动作之后（起床→喝水），这叫习惯锚点",
            "3. 先追求「不中断」，再追求「加量」",
        ]
        return "\n".join(lines)

    checked = [h for h in habits if h["checked_today"]]
    risky = sorted(habits, key=lambda h: h["week_count"] / max(h["target_per_week"], 1))
    lines.append(
        f"**今日进度**：{len(checked)}/{len(habits)} 已完成 · "
        f"本周打卡 {ctx['week_checkins']} 次 · 连续活跃 {ctx['streak']} 天"
    )
    lines.append("")
    lines.append("### 习惯连续性")
    for h in habits:
        mark = "✅" if h["checked_today"] else "⬜"
        lines.append(
            f"- {mark} {h['icon']} **{h['name']}** · 🔥{h['streak']} 天"
            f"（本周 {h['week_count']}/{h['target_per_week']}，历史最佳 {h['best_streak']}）"
        )
    lines.append("")

    target = risky[0]
    rate = target["week_count"] / max(target["target_per_week"], 1)
    lines.append("### 今天最值得守住的一个动作")
    if rate < 0.5:
        lines.append(
            f"**{target['name']}** 本周只完成 {target['week_count']}/{target['target_per_week']}，"
            f"处于断签风险区。今天把它降级执行：只做原计划的一半，也算完成。"
        )
    else:
        lines.append(
            f"**{target['name']}** 是当前最薄弱的环节（完成率 {int(rate * 100)}%），"
            "今天优先补上，其余习惯按原节奏即可。"
        )
    lines.append("")
    lines.append("### 环境改造（降低摩擦）")
    lines.append("- 把要用的东西放在视线内、伸手可及的位置")
    lines.append("- 把不想要的行为增加一步操作（例：手机放另一个房间充电）")
    lines.append("")
    if ctx["energy_avg"] and ctx["energy_avg"] <= 2.5:
        lines.append(f"**风险预警**：近期平均精力值 {ctx['energy_avg']}/5，偏低。今天不要再加新习惯，先保睡眠。")
    else:
        lines.append("**风险预警**：当前精力水位正常，可以维持现有强度，暂不增加新习惯。")
    return "\n".join(lines)


def _rule_banker(ctx: dict) -> str:
    goals = [g for g in ctx["goals"] if g["domain"] == "finance"]
    tasks = [t for t in ctx["tasks_todo"] if t["domain"] == "finance"]
    lines = ["## 💰 财务体检", ""]

    if not goals and not tasks:
        lines += [
            "**诊断**：财务维度暂无目标与任务，是五维里最容易塌陷的一角。",
            "",
            "### 今天就做三件事",
            "1. 拉出近 30 天账单，只做一件事：按「固定/弹性/情绪」三类打标",
            "2. 设定一个储蓄率目标（建议从 20% 起步，先跑起来再优化）",
            "3. 建一个「24 小时冷静清单」，超过 300 元的非必需品先写进去",
        ]
        return "\n".join(lines)

    if goals:
        g = goals[0]
        lines.append(f"**当前财务目标**：{g['title']} · 进度 {g['progress']}%")
        lines.append("")
    lines.append("### 储蓄率改进方案")
    lines.append("- 采用「先付给自己」：收入到账当天，先转出目标储蓄额，再安排支出")
    lines.append("- 把弹性支出设为固定额度，用完即止，而不是月底看剩多少")
    lines.append("- 每月只调一个变量，避免一次性收紧导致反弹")
    lines.append("")
    lines.append("### 今日省钱动作")
    lines.append("- 取消一个 30 天内没用过的订阅（这是回报率最高的 5 分钟）")
    lines.append("")
    if tasks:
        lines.append("### 待推进的财务任务")
        for t in tasks[:3]:
            lines.append(f"- {t['title']}（{PRIORITY_LABEL.get(t['priority'], 'P2')}）")
        lines.append("")
    lines.append("### 情绪消费提醒")
    lines.append("> 下单前问一句：我是在买这个东西，还是在买下单那一刻的感觉？")
    return "\n".join(lines)


def _rule_reviewer(ctx: dict) -> str:
    weekly = ctx["weekly"]
    total_xp = sum(w["xp"] for w in weekly)
    best_day = max(weekly, key=lambda w: w["xp"]) if weekly else None
    habits = ctx["habits"]
    habit_rate = (
        round(sum(min(h["week_count"] / max(h["target_per_week"], 1), 1) for h in habits) / len(habits) * 100)
        if habits
        else 0
    )
    lines = [
        "## 🔍 本周复盘",
        "",
        f"**数据快照**：完成任务 {ctx['done_week']} 个 · 本周 XP {total_xp} · "
        f"习惯达成率 {habit_rate}% · 情绪均值 {ctx['mood_avg'] or '—'}/5",
        "",
        "### 三个关键发现",
        "",
    ]

    f1 = (
        f"**产出节奏**：本周 XP {total_xp}，最高的一天是 {best_day['day']}（{best_day['xp']} XP）。"
        + (
            "产出集中度高，说明你依赖状态而非系统。"
            if best_day and best_day["xp"] > total_xp * 0.4
            else "产出分布较均衡，系统在起作用。"
        )
        if best_day
        else "**产出节奏**：本周暂无记录，先从一个小任务开始建立基线。"
    )
    lines.append(f"1. {f1}")

    if habits:
        weakest = min(habits, key=lambda h: h["week_count"] / max(h["target_per_week"], 1))
        f2 = (
            f"**习惯短板**：`{weakest['name']}` 完成率 "
            f"{int(weakest['week_count'] / max(weakest['target_per_week'], 1) * 100)}%，是五维里最薄的一环。"
        )
    else:
        f2 = "**习惯短板**：尚未建立习惯体系，健康维度缺少可量化抓手。"
    lines.append(f"2. {f2}")

    if ctx["mood_avg"]:
        trend = "情绪水位健康" if ctx["mood_avg"] >= 3.5 else "情绪水位偏低，需要主动恢复"
        f3 = f"**状态曲线**：情绪均值 {ctx['mood_avg']}/5、精力均值 {ctx['energy_avg']}/5，{trend}。"
    else:
        f3 = "**状态曲线**：本周没有日志记录，复盘缺少主观数据，建议至少隔天写三行。"
    lines.append(f"3. {f3}")
    lines.append("")

    lines.append("### 真正的瓶颈")
    if habit_rate < 50:
        bottleneck = "不是时间不够，是习惯的启动摩擦太高——你在每天重新做一次「要不要做」的决定。"
    elif ctx["overdue_count"] > 2:
        bottleneck = "不是执行力问题，是承诺过载——同时推进的事情超过了你的真实带宽。"
    elif ctx["done_week"] == 0:
        bottleneck = "不是能力问题，是缺少最小启动动作——任务颗粒度太大，大脑在回避。"
    else:
        bottleneck = "系统运转良好，瓶颈从「做不做」转向「做的是不是最重要的事」。"
    lines.append(f"> {bottleneck}")
    lines.append("")
    lines.append("### 下周一个可验证实验")
    if habit_rate < 50 and habits:
        # habits 里存的是整条 dict，取 name 才能写进句子
        weakest = min(habits, key=lambda h: h["week_count"])["name"]
        lines.append(f"- **实验**：把 `{weakest}` 降到原目标的 50%，连续 7 天不断签。")
        lines.append("- **验证标准**：7 天后 streak ≥ 5，且没有产生抵触情绪。")
    elif ctx["overdue_count"] > 2:
        lines.append("- **实验**：本周同时只允许 3 个进行中任务，其余全部移到「下周」。")
        lines.append("- **验证标准**：逾期任务数降为 0，且完成数不低于本周。")
    else:
        lines.append("- **实验**：每天固定 25 分钟只做「最重要但不紧急」的一件事。")
        lines.append("- **验证标准**：7 天里至少完成 5 天，并留下 5 条记录。")
    lines.append("")
    lines.append("**一句话**：复盘的价值不在于解释过去，而在于让下周少犯一次同样的错。")
    return "\n".join(lines)


RULE_ENGINE = {
    "planner": _rule_planner,
    "coach": _rule_coach,
    "guardian": _rule_guardian,
    "banker": _rule_banker,
    "reviewer": _rule_reviewer,
}


# ---------------------------------------------------------------- LLM 引擎
def _llm_generate(agent_code: str, ctx: dict, message: str) -> str | None:
    if not settings.llm_enabled:
        return None
    spec = AGENT_MAP.get(agent_code)
    if not spec:
        return None
    try:
        payload_ctx = {k: v for k, v in ctx.items() if k != "message"}
        resp = httpx.post(
            f"{settings.LLM_BASE_URL.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.LLM_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": settings.LLM_MODEL,
                "temperature": 0.6,
                "messages": [
                    {"role": "system", "content": spec["system_prompt"]},
                    {
                        "role": "user",
                        "content": (
                            "以下是用户当前的真实数据快照（JSON）：\n"
                            f"{json.dumps(payload_ctx, ensure_ascii=False)}\n\n"
                            f"用户补充说明：{message or '（无）'}\n"
                            "请直接输出建议正文，使用 Markdown，控制在 400 字以内。"
                        ),
                    },
                ],
            },
            timeout=40.0,
        )
        resp.raise_for_status()
        data = resp.json()
        # 这里没走 llm.py 的封装（历史原因，动它要改超时和 payload 结构），
        # 但用量必须照样上报，否则这条链路的成本在看板上永远是 0。
        llm.record_usage(data)
        content = data["choices"][0]["message"]["content"]
        return content.strip() or None
    except Exception as exc:
        llm.record_failure(f"engine: {type(exc).__name__}")
        return None


def generate(agent_code: str, ctx: dict, message: str = "") -> tuple[str, str]:
    """返回 (输出文本, 使用的引擎)。LLM 失败自动降级，保证接口永不 500。"""
    text = _llm_generate(agent_code, ctx, message)
    if text:
        return text, "llm"
    rule = RULE_ENGINE.get(agent_code)
    if rule is None:
        return "该 Agent 暂未实现推理逻辑。", "rule"
    return rule(ctx), "rule"


# ---------------------------------------------------------------- 日志回应
JOURNAL_SYSTEM_PROMPT = (
    "你是一位温和但有洞察力的心理教练。用户刚写下一篇日记，请用 120 字以内回应："
    "先准确复述你听到的核心情绪（不要评判），再给一个具体的追问，最后给一个 5 分钟内可完成的小行动。"
    "用 Markdown 输出，不要用套话。"
)

_MOOD_HIGH = ["开心", "顺利", "兴奋", "有成就", "突破", "喜欢", "满足", "轻松"]
_MOOD_LOW = ["累", "焦虑", "烦躁", "拖延", "失败", "压力", "难过", "迷茫", "内耗", "睡不着"]


def _rule_journal(ctx: dict, content: str, mood: int, energy: int) -> str:
    hits_high = [w for w in _MOOD_HIGH if w in content]
    hits_low = [w for w in _MOOD_LOW if w in content]

    if mood >= 4:
        head = "听起来今天是往上走的一天，你把状态抓住了。"
    elif mood <= 2:
        head = "听起来今天不太好过，先允许自己不用马上振作。"
    else:
        head = "今天像是平缓的一天，没有大起大落，这本身也是一种稳定。"

    if hits_low:
        head += f"你提到了「{hits_low[0]}」，这个词值得多看一眼。"
    elif hits_high:
        head += f"你提到了「{hits_high[0]}」，把它记下来，这是可复用的能量来源。"

    if energy <= 2:
        action = "现在就做：关掉一个屏幕，喝一杯水，给自己 3 分钟什么都不做。"
    elif energy >= 4:
        action = "趁状态好：把今天最有价值的那件事再推进 15 分钟。"
    else:
        action = "现在就做：写下明天最重要的一件事，只写一件。"

    question = (
        "如果这件事再发生一次，你希望自己当时多做的一个动作是什么？"
        if mood <= 3
        else "今天哪个瞬间让你觉得「这才是我想要的状态」？"
    )

    return "\n".join(
        [
            "### 🔍 照见 · 日志回应",
            "",
            head,
            "",
            f"**一个追问**：{question}",
            "",
            f"**一个动作**：{action}",
        ]
    )


def generate_journal_reply(
    ctx: dict, content: str, mood: int, energy: int
) -> tuple[str, str]:
    if settings.llm_enabled:
        try:
            resp = httpx.post(
                f"{settings.LLM_BASE_URL.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.LLM_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": settings.LLM_MODEL,
                    "temperature": 0.7,
                    "messages": [
                        {"role": "system", "content": JOURNAL_SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": f"情绪自评 {mood}/5，精力 {energy}/5。日记内容：{content}",
                        },
                    ],
                },
                timeout=40.0,
            )
            resp.raise_for_status()
            data = resp.json()
            llm.record_usage(data)
            text = data["choices"][0]["message"]["content"].strip()
            if text:
                return text, "llm"
        except Exception as exc:
            llm.record_failure(f"journal: {type(exc).__name__}")
    return _rule_journal(ctx, content, mood, energy), "rule"
