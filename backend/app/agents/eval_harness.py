"""Agent 端到端评测台：把「这个多 Agent 系统整体做对了吗」变成可回归的数字。

## 为什么已有的评测不够

之前有三套指标，全是单点的：

- `knowledge/eval` —— 检索准不准（recall / MRR / nDCG）
- `faithfulness` —— 回答实不实（逐句核验）
- `quality` —— 输出有没有被采纳

但没有一套回答「一句话进来，路由对不对、参数填对不对」。
而这恰恰是多 Agent 系统最容易坏的地方：检索满分、回答有据，
结果把「我最近总是熬夜」路由给了财务官——用户看到的是一段文不对题的建议。

## 三类评测

| 类型 | 在测什么 | 失败意味着 |
|---|---|---|
| `intent` | 这句话该交给哪个 Agent | 路由错了，后面再准也没用 |
| `parse` | 一句话能不能解析出结构化的任务 | 用户得手工再填一遍，等于没做 |
| `action` | 意图明确时该调哪个工具、动哪条数据 | 动错对象比不动更糟 |

## 三条设计约束

1. **固定夹具，不碰真实数据**。`action` 类用内置的任务/习惯清单，
   不查库、不写库。否则用户今天删了个任务，评测明天就红了——
   那测的是「用户有没有改数据」，不是「系统对不对」。
2. **不写库的端到端**。`action` 类断言的是 `args.task_id` 等于夹具里那个 id，
   也就是「如果真执行，改的是对的那条」。这等价于端到端正确性，且零副作用。
3. **歧义样例只记录不判分**。有些话人类都会分歧（「复盘一下我为什么总是拖延」
   既是复盘也是拖延问题）。把它们标 `strict=False`，计入 `cases` 但不进
   `accuracy` 的分母——否则准确率会被自己的期望值拖低，然后你会去改一个
   本来没坏的模块。
"""
from __future__ import annotations

import time
from datetime import date

from . import llm
from .action import detect_intent
from .intent import route_intent
from .parser import parse_by_rule, parse_task

# ---------------------------------------------------------------- 夹具
# 只放 `detect_intent` 真正会读的字段（tasks_todo / habits），
# 不复制整个 `build_context` 的输出——那样夹具会随上下文结构变化而失效。
FIXTURE_CTX = {
    "tasks_todo": [
        {"id": 9101, "title": "写周报", "priority": 1, "domain": "efficiency",
         "overdue": False, "goal": "提升效率"},
        {"id": 9102, "title": "背 50 个单词", "priority": 2, "domain": "knowledge",
         "overdue": False, "goal": None},
        {"id": 9103, "title": "整理上季度账单", "priority": 3, "domain": "finance",
         "overdue": True, "goal": None},
        {"id": 9104, "title": "跑步 3 公里", "priority": 2, "domain": "health",
         "overdue": False, "goal": None},
    ],
    "habits": [
        {"id": 9201, "name": "记账", "icon": "💰", "domain": "finance", "checked_today": False,
         "streak": 3, "best_streak": 12, "week_count": 2, "target_per_week": 7},
        {"id": 9202, "name": "早起", "icon": "🌅", "domain": "health", "checked_today": False,
         "streak": 1, "best_streak": 9, "week_count": 4, "target_per_week": 7},
    ],
}

# ---------------------------------------------------------------- 意图路由
INTENT_CASES: list[dict] = [
    {"id": "i1", "input": "我最近总是熬夜，第二天完全没精神",
     "expect": {"agent": "guardian"}, "strict": True, "note": "健康类关键词密集"},
    {"id": "i2", "input": "这个月钱花超了，怎么控制消费",
     "expect": {"agent": "banker"}, "strict": True, "note": "财务关键词明确"},
    {"id": "i3", "input": "这周感觉什么都没做成，问题到底在哪",
     "expect": {"agent": "reviewer"}, "strict": True, "note": "复盘类关键词"},
    {"id": "i4", "input": "今天该先做哪件事",
     "expect": {"agent": "planner"}, "strict": True, "note": "时间安排"},
    {"id": "i5", "input": "怎么才能记住看过的书",
     "expect": {"agent": "coach"}, "strict": True, "note": "学习吸收"},
    {"id": "i6", "input": "工资发了想存起来一部分",
     "expect": {"agent": "banker"}, "strict": True, "note": "含「工资」但「存起来」不在词表"},
    {"id": "i7", "input": "每天早上起不来，闹钟响了就按掉",
     "expect": {"agent": "guardian"}, "strict": True,
     "note": "规则词表里没有「起不来」，纯规则会 fallback —— 这是模型该赢的样例"},
    {"id": "i8", "input": "我想系统学一下分布式系统，但不知道从哪下手",
     "expect": {"agent": "coach"}, "strict": True, "note": "含「学」，规则能中"},
    {"id": "i9", "input": "复盘一下我为什么总是拖延",
     "expect": {"agent": "reviewer"}, "strict": False,
     "note": "「复盘」和「拖延」各命中一次，人类也会分歧，不计分"},
    {"id": "i10", "input": "帮我把运动计划转交给阿序重新排一下",
     "expect": {"agent": "guardian"}, "strict": False,
     "note": "「运动」指向健康，但真实动作是转交。领域路由只能判到 guardian，不计分"},
]

# ---------------------------------------------------------------- 任务解析
# 日期一律用「距今天数」表达，否则明天再跑这条就红了
PARSE_CASES: list[dict] = [
    {"id": "p1", "input": "明天下午把接口文档写完 P1",
     "expect": {"priority": 1, "due_offset_days": 1}, "strict": True, "note": "明天 + P1"},
    {"id": "p2", "input": "3 天后健身一次",
     "expect": {"domain": "health", "due_offset_days": 3}, "strict": True, "note": "N 天后"},
    {"id": "p3", "input": "今天必须搞定报税，很紧急",
     "expect": {"priority": 1, "due_offset_days": 0}, "strict": True, "note": "「很紧急」→ P1"},
    {"id": "p4", "input": "记账：本月支出盘点",
     "expect": {"domain": "finance"}, "strict": True, "note": "财务领域词"},
    {"id": "p5", "input": "下周一前交季度报表",
     "expect": {"due_weekday": 0}, "strict": True,
     "note": "「下周一」必须落在周一。用星期几表达而不是偏移天数——"
             "写成 +3 的话，评测只在周四跑才对，换个日子就红，那是日历在考我"},
    {"id": "p6", "input": "有空再做：整理书架，不急",
     "expect": {"priority": 4}, "strict": True, "note": "「不急」→ P4"},
    {"id": "p7", "input": "每天背 20 个单词",
     "expect": {"domain": "knowledge"}, "strict": True, "note": "知识领域词"},
    {"id": "p8", "input": "月底前存够 5000 块",
     "expect": {"domain": "finance"}, "strict": True,
     "note": "「月底前」规则不支持，只核领域，不核日期"},
]

# ---------------------------------------------------------------- 工具选择
ACTION_CASES: list[dict] = [
    {"id": "a1", "input": "完成写周报",
     "expect": {"tool": "complete_task", "args": {"task_id": 9101}}, "strict": True,
     "note": "按标题精确锁定"},
    {"id": "a2", "input": "把跑步任务标记完成",
     "expect": {"tool": "complete_task", "args": {"task_id": 9104}}, "strict": True,
     "note": "去掉动词后匹配「跑步」"},
    {"id": "a3", "input": "今天记账打卡",
     "expect": {"tool": "checkin_habit", "args": {"habit_id": 9201}}, "strict": True,
     "note": "习惯打卡"},
    {"id": "a4", "input": "早起打卡",
     "expect": {"tool": "checkin_habit", "args": {"habit_id": 9202}}, "strict": True,
     "note": "同名习惯不能串"},
    {"id": "a5", "input": "记住：我膝盖有伤不能跑步",
     "expect": {"tool": "remember", "args": {"scope": "global"}}, "strict": True,
     "note": "硬约束要进全局记忆，否则下次还会推荐跑步"},
    {"id": "a6", "input": "帮我建个任务：明天写接口文档 P1",
     "expect": {"tool": "create_task"}, "strict": True, "note": "建任务"},
    {"id": "a7", "input": "把整理账单推到后天",
     "expect": {"tool": "reschedule_task", "args": {"task_id": 9103}}, "strict": True,
     "note": "改期要落到正确的任务上"},
    {"id": "a8", "input": "今天天气不错",
     "expect": {"tool": None}, "strict": True,
     "note": "负例：不该触发任何动作。乱做比不做更糟"},
]

KINDS = ("intent", "parse", "action")


def _check_intent(case: dict, engine: str) -> dict:
    code, reason, method, conf = route_intent(case["input"], force=engine)
    want = case["expect"]["agent"]
    return {
        "got": {"agent": code, "method": method, "confidence": round(conf, 2)},
        "pass": code == want,
        "detail": f"{code}（{method}）· {reason}",
    }


def _check_parse(case: dict, engine: str) -> dict:
    text = case["input"]
    parsed = parse_by_rule(text) if engine == "rule" else parse_task(text)
    got = {
        "priority": parsed.get("priority"),
        "domain": parsed.get("domain"),
        "title": parsed.get("title"),
        "confidence": parsed.get("confidence"),
    }
    due = parsed.get("due_date")
    if due is not None:
        got["due_offset_days"] = (due - date.today()).days
        got["due_weekday"] = due.weekday()

    want = case["expect"]
    bad: list[str] = []
    for key, value in want.items():
        if got.get(key) != value:
            bad.append(f"{key}: 期望 {value} 实得 {got.get(key)}")
    return {
        "got": got,
        "pass": not bad,
        "detail": "；".join(bad) if bad else f"title=《{got['title']}》",
    }


def _check_action(case: dict) -> dict:
    hit = detect_intent(case["input"], FIXTURE_CTX)
    tool, args = hit if hit else (None, {})
    got = {"tool": tool, "args": args}
    want = case["expect"]
    bad: list[str] = []
    if got["tool"] != want.get("tool"):
        bad.append(f"tool: 期望 {want.get('tool')} 实得 {got['tool']}")
    for key, value in (want.get("args") or {}).items():
        if (args or {}).get(key) != value:
            bad.append(f"args.{key}: 期望 {value} 实得 {(args or {}).get(key)}")
    return {
        "got": got,
        "pass": not bad,
        "detail": "；".join(bad) if bad else f"{tool} {args or ''}".strip(),
    }


def run(engine: str = "auto", kinds: list[str] | None = None) -> dict:
    """跑一遍评测集。只读，不碰数据库。

    `engine`：
    - `auto` 线上真实行为（规则优先，置信度不够才问模型）
    - `rule` 只用规则，量「没有模型时还剩多少」
    - `llm`  只用模型，量「模型比规则强多少」

    `action` 类只有规则实现（模型版会真的写库），所以 `llm` 模式下跳过它，
    返回值的 `kinds_run` 会说清楚跑了哪几类——不说明的话，
    用户会以为「模型在工具选择上是 0 分」。
    """
    want = [k for k in (kinds or KINDS) if k in KINDS]
    if engine == "llm" and "action" in want:
        want = [k for k in want if k != "action"]

    started = time.perf_counter()
    before = llm.usage()["llm_calls"]
    cases: list[dict] = []

    if "intent" in want:
        for case in INTENT_CASES:
            cases.append({**case, "kind": "intent", **_check_intent(case, engine)})
    if "parse" in want:
        for case in PARSE_CASES:
            cases.append({**case, "kind": "parse", **_check_parse(case, engine)})
    if "action" in want:
        for case in ACTION_CASES:
            cases.append({**case, "kind": "action", **_check_action(case)})

    by_kind: dict[str, dict] = {}
    for c in cases:
        row = by_kind.setdefault(c["kind"], {"total": 0, "scored": 0, "passed": 0})
        row["total"] += 1
        if c["strict"]:
            row["scored"] += 1
            row["passed"] += 1 if c["pass"] else 0
    for row in by_kind.values():
        row["accuracy"] = round(row["passed"] / row["scored"], 4) if row["scored"] else 0.0

    scored = sum(1 for c in cases if c["strict"])
    passed = sum(1 for c in cases if c["strict"] and c["pass"])

    return {
        "engine": engine,
        "kinds_run": want,
        "total": len(cases),
        "scored": scored,
        "passed": passed,
        "failed": scored - passed,
        "accuracy": round(passed / scored, 4) if scored else 0.0,
        "by_kind": by_kind,
        "cases": [
            {
                "id": c["id"],
                "kind": c["kind"],
                "input": c["input"],
                "expect": c["expect"],
                "got": c["got"],
                "pass": c["pass"],
                "strict": c["strict"],
                "note": c["note"],
                "detail": c["detail"],
            }
            for c in cases
        ],
        "llm_calls": llm.usage()["llm_calls"] - before,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }


def compare() -> dict:
    """规则 vs 模型 vs 线上，并排跑一遍。

    这是整个模块存在的意义：只有把三条曲线放在一起，
    才说得清「为这个功能付 token 钱到底换来了多少准确率」。
    """
    auto = run("auto")
    rule = run("rule")
    has_llm = llm.available()
    model = run("llm") if has_llm else None

    rows = [
        {"engine": "rule", "label": "纯规则（零成本）", "accuracy": rule["accuracy"],
         "passed": rule["passed"], "scored": rule["scored"], "llm_calls": rule["llm_calls"]},
        {"engine": "auto", "label": "线上策略（规则优先）", "accuracy": auto["accuracy"],
         "passed": auto["passed"], "scored": auto["scored"], "llm_calls": auto["llm_calls"]},
    ]
    if model:
        rows.append(
            {"engine": "llm", "label": "纯模型（全量付费）", "accuracy": model["accuracy"],
             "passed": model["passed"], "scored": model["scored"], "llm_calls": model["llm_calls"]}
        )

    gain = round(auto["accuracy"] - rule["accuracy"], 4)
    return {
        "rows": rows,
        "rule": rule,
        "auto": auto,
        "llm": model,
        "llm_enabled": has_llm,
        "verdict": _verdict(rows, gain, has_llm),
    }


def _verdict(rows: list[dict], gain: float, has_llm: bool) -> str:
    """把三条曲线翻译成一句人话。

    不写这句话的话，用户看到三列数字还是不知道该关掉模型还是该全量开。
    """
    if not has_llm:
        return "没有配置 LLM_API_KEY，只能跑纯规则。当前准确率就是这套系统的下限。"
    if gain <= 0.02:
        return (
            f"线上策略只比纯规则高 {gain * 100:.1f} 个百分点。"
            "也就是说这个功能上，模型基本没帮上忙——除非它在「说法多样」的场景里"
            "表现更好，否则关掉更省。"
        )
    if gain >= 0.15:
        return (
            f"线上策略比纯规则高 {gain * 100:.1f} 个百分点，模型确实在补规则的盲区。"
            "但注意它只在规则置信度低时才被调用，所以 token 花在刀刃上。"
        )
    return f"线上策略比纯规则高 {gain * 100:.1f} 个百分点，属于「有提升但不值得依赖」的区间。"
