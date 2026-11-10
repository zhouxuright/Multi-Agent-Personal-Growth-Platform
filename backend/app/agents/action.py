"""动作层：把对话里的「意图」翻译成真实的数据变更。

两条路径：
- 有 Key：LLM function calling，最多 3 轮（调用 → 看结果 → 再决定）
- 无 Key：关键词识别 + 复用任务解析器，同样能落地
"""
from __future__ import annotations

import json
import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Habit, Task
from . import llm
from .llm import available, chat_message
from .parser import _parse_date, parse_task
from .plan_store import pending_for
from .registry import AGENT_MAP
from .tools import TOOLS, run, to_openai_tools

MAX_ROUNDS = 3

# 计划是「终局动作」：提交后必须停下来等用户确认，模型不能顺手把步骤跑掉
PLAN_TOOL = "propose_plan"

# 这几个工具都需要「具体是哪一项」，模糊时应该让用户点选而不是猜
CHOICE_TOOLS = ("complete_task", "reschedule_task", "set_priority", "checkin_habit")

# 一句话里塞了三件以上要改数据的事，就不能让模型自己决定要不要先出计划。
# 光靠系统提示「3 件以上请先 propose_plan」实测会失效（模型觉得直接做完更贴心），
# 所以这里做一次结构化判断，命中就把写工具摘掉，让它只能提计划。
MULTI_STEP_SPLIT = re.compile(r"[，,；;、]|然后|接着|顺便|最后|再")
STEP_VERBS = (
    "改", "挪", "建", "删", "降", "升", "完成", "加", "调整", "创建",
    "设成", "设到", "推到", "提前", "降到", "换成", "排",
)


def looks_multi_step(message: str) -> bool:
    """粗略数一下这句话里有多少个「要动数据」的分句。"""
    parts = [p.strip() for p in MULTI_STEP_SPLIT.split(message or "") if p.strip()]
    return sum(1 for p in parts if any(v in p for v in STEP_VERBS)) >= 3

# 「记住：我膝盖有伤」这类前缀，落库前要剥掉
MEMORY_PREFIXES = ("记住：", "记住:", "记住,", "记住 ", "记一下：", "记一下:")


# ---------------------------------------------------------------- 规则识别
def _overlap(a: str, b: str) -> int:
    """最长公共子串长度，用来把「跑步」对上「跑步 5 公里」。"""
    best = 0
    for i in range(len(a)):
        for j in range(i + best + 1, len(a) + 1):
            if a[i:j] in b:
                best = j - i
            else:
                break
    return best


def find_target_agent(message: str) -> str | None:
    """从一句话里认出要转交给哪位 Agent（支持 code、花名、职位）。"""
    for code, spec in AGENT_MAP.items():
        if code in message:
            return code
        if spec["name"] in message or spec["role"] in message:
            return code
    return None


def _memory_text(message: str) -> str:
    text = message.strip()
    for prefix in MEMORY_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
            break
    return text[:200]


def best_task(message: str, ctx: dict) -> dict | None:
    todo = ctx.get("tasks_todo") or []
    scored = [(_overlap(t["title"], message), t) for t in todo]
    scored = [(s, t) for s, t in scored if s >= 2]
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    # 最高分并列时说明分不清是哪一项（「候选测试」对甲和乙得分一样），
    # 这种情况返回 None，交给下游列候选，别赌一个。
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        return None
    return scored[0][1]


def best_habit(message: str, ctx: dict) -> dict | None:
    habits = ctx.get("habits") or []
    scored = [(_overlap(h["name"], message), h) for h in habits]
    scored = [(s, h) for s, h in scored if s >= 2]
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        return None
    return scored[0][1]


_VERB_NOISE = (
    "帮我", "请", "把", "标记为完成", "标记完成", "完成", "做完", "搞定",
    "打勾", "做掉", "那个", "这个", "一下", "任务",
)


def _keyword_left(message: str) -> str:
    """把「完成任务 X」剥成「X」，留给工具做模糊匹配。"""
    text = message
    for word in _VERB_NOISE:
        text = text.replace(word, " ")
    return re.sub(r"\s+", " ", text).strip(" 的了，,。.！!？?")


def detect_intent(message: str, ctx: dict) -> tuple[str, dict] | None:
    """无 LLM 时把一句话映射成一次工具调用。"""
    m = message.strip()
    if not m:
        return None

    # 0. 记住一条硬约束 —— 放在最前面，否则「记住：膝盖有伤不能跑步」会被当成建任务
    if any(k in m for k in ("记住", "以后别", "别再", "不许再")):
        content = _memory_text(m)
        if len(content) >= 4:
            hard = any(k in m for k in ("不能", "不许", "过敏", "禁止", "别再", "以后别", "有伤"))
            return "remember", {
                "content": content,
                "scope": "global" if hard else "agent",
                "importance": 0.9 if hard else 0.7,
            }

    # 1. 转交给其他 Agent
    if any(k in m for k in ("转交", "转给", "交给", "问问", "让谁")):
        target = find_target_agent(m)
        if target:
            return "handoff", {"target": target, "reason": m[:80]}

    # 2. 调整时间
    if any(k in m for k in ("推迟", "挪到", "改到", "延后", "往后挪", "推到")):
        target = best_task(m, ctx)
        due = _parse_date(m, date.today())
        if target and due:
            return "reschedule_task", {"task_id": target["id"], "due_date": due.isoformat()}
        if not target:
            return None

    # 3. 完成任务
    if any(k in m for k in ("完成", "做完", "搞定", "打勾", "标记完成", "做掉")):
        # 先剥掉「完成/帮我」这些动词再匹配：否则「完成写」会因为任务标题
        # 本身以「完成 FastAPI 接口联调」开头而误命中「完成」两个字。
        kw = _keyword_left(m)
        target = best_task(kw, ctx) if kw else None
        if target:
            return "complete_task", {"task_id": target["id"]}
        # 没锁定到具体一项，但意图明确：把关键词交给工具，让它列出候选让用户点
        if kw:
            return "complete_task", {"title": kw}

    # 4. 习惯打卡
    if any(k in m for k in ("打卡", "坚持了", "今天跑了", "今天练了")):
        habit = best_habit(m, ctx)
        if habit:
            return "checkin_habit", {"habit_id": habit["id"]}
        # 交给工具列出全部习惯，前端渲染成选项
        return "checkin_habit", {}

    # 5. 写日志
    if any(k in m for k in ("日记", "日志", "记录一下今天", "记录心情")):
        return "create_journal", {"content": m}

    # 6. 建任务
    if any(k in m for k in ("任务", "待办", "提醒我", "记一下", "记个", "安排")):
        if any(k in m for k in ("日志", "日记")):
            return None
        parsed = parse_task(m)
        if parsed.get("confidence", 0) >= 0.4:
            args = {
                "title": parsed["title"],
                "domain": parsed["domain"],
                "priority": parsed["priority"],
                "xp_reward": parsed["xp_reward"],
            }
            if parsed.get("due_date"):
                args["due_date"] = str(parsed["due_date"])
            return "create_task", args

    return None


def needs_choice(db: Session, message: str, ctx: dict) -> bool:
    """这句话是不是「意图明确、但不知道具体是哪一项」。

    是的话就不交给模型自由发挥——模型有完整任务列表，很容易自己挑一个顺眼的，
    挑错了用户还得撤销。让工具把候选摆出来，用户点一下最省事。
    """
    intent = detect_intent(message, ctx)
    if not intent:
        return False
    name, args = intent
    if name not in CHOICE_TOOLS:
        return False

    if name == "checkin_habit":
        if args.get("habit_id"):
            return False
        kw = (args.get("name") or "").strip()
        if not kw:
            return True
        rows = db.scalars(select(Habit).where(Habit.name.like(f"%{kw}%"))).all()
        return len(rows) != 1

    if args.get("task_id"):
        return False
    title = (args.get("title") or "").strip()
    if not title:
        return True
    if db.scalar(select(Task).where(Task.title == title)):
        return False
    rows = db.scalars(select(Task).where(Task.title.like(f"%{title}%"))).all()
    if name == "complete_task":
        # 已完成的不参与「该完成哪一个」的判断
        rows = [r for r in rows if r.status != "done"]
    return len(rows) != 1


# ---------------------------------------------------------------- LLM 循环
def _log_action(name: str, args: dict, result: dict) -> dict:
    tool = TOOLS.get(name)
    return {
        "name": name,
        "label": tool.label if tool else name,
        "args": {k: v for k, v in args.items() if not k.startswith("_")},
        "ok": bool(result.get("ok")),
        "summary": result.get("summary", ""),
        "before": result.get("before"),
        "after": result.get("after"),
        # 需要用户点一下才能继续：候选随执行记录一起回去
        "need_choice": bool(result.get("need_choice")),
        "options": result.get("options") or [],
    }


def prepare_tools(
    db: Session,
    payload: list[dict],
    conversation_id: int | None,
    force_plan: bool = False,
) -> tuple[list[dict], object | None]:
    """按会话状态裁剪工具集，并把约束写进 system 提示词。

    流式和非流式两条路径必须共用这一份：工具权限是「不许模型偷跑」的唯一闸门，
    复制一份出来迟早会漂移，那等于开了个后门。
    """
    tools = to_openai_tools()

    # 会话里还压着一份没确认的计划时，任何写操作都不许偷跑
    pending_plan = pending_for(db, conversation_id)

    if pending_plan:
        # 计划待确认期间：写工具和 propose_plan 都不给了 —— 模型既没法自己动手，
        # 也没法再堆一张重复的卡，只能老老实实请用户去点确认
        tools = [
            t
            for t in tools
            if t["function"]["name"] != PLAN_TOOL
            and TOOLS[t["function"]["name"]].risk != "write"
        ]
        if payload and payload[0].get("role") == "system":
            payload[0]["content"] += (
                f"\n\n【当前状态】会话里有一份计划 #{pending_plan.id}"
                f"「{pending_plan.title}」（{len(pending_plan.steps)} 步）还等着用户确认。"
                "用户确认或取消之前，你不要重复提交计划，也不要自己动手改数据；"
                "用户催你时，告诉他去计划卡上点「确认执行」，或者先点「取消」。"
            )
    elif force_plan:
        # 多步写操作：直接把写工具收走，模型只能提计划，绕不过去
        tools = [
            t
            for t in tools
            if t["function"]["name"] == PLAN_TOOL
            or TOOLS[t["function"]["name"]].risk != "write"
        ]
        if payload and payload[0].get("role") == "system":
            payload[0]["content"] += (
                "\n\n【本轮规则】用户这一句里要改 3 处以上数据。"
                "你必须先调用 propose_plan 把每一步列成计划等用户确认，"
                "这一轮不要直接改数据（写工具已经收走了，你调也调不动）。"
            )
    return tools, pending_plan


def run_llm_loop(
    db: Session,
    payload: list[dict],
    code: str = "",
    conversation_id: int | None = None,
    force_plan: bool = False,
) -> tuple[str | None, list[dict], str]:
    """带工具的推理循环，返回 (最终文本, 执行记录, engine)。"""
    actions: list[dict] = []
    tools, pending_plan = prepare_tools(db, payload, conversation_id, force_plan)

    for _ in range(MAX_ROUNDS):
        msg = chat_message(payload, temperature=0.7, max_tokens=800, tools=tools)
        if msg is None:
            return None, actions, "rule"

        calls = msg.get("tool_calls") or []
        if not calls:
            text = (msg.get("content") or "").strip()
            return (text or None), actions, "llm"

        payload.append(
            {
                "role": "assistant",
                "content": msg.get("content") or "",
                "tool_calls": calls,
            }
        )
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name") or ""
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            if code:
                args["_agent"] = code
            if conversation_id:
                args["_conversation_id"] = conversation_id
            blocked = (
                (pending_plan is not None or force_plan)
                and name != PLAN_TOOL
                and name in TOOLS
                and TOOLS[name].risk == "write"
            )
            if blocked:
                if pending_plan is not None:
                    hint = (
                        f"计划 #{pending_plan.id} 还等着你确认，我没动手。"
                        "在卡片上点「确认执行」，或者先取消它"
                    )
                else:
                    hint = "这一句要改好几处，先列成计划让你确认，我不能直接改"
                result = {"ok": False, "summary": hint}
            else:
                result = run(db, name, args)
            actions.append(_log_action(name, args, result))
            # 计划已经交给用户了，这一轮就到此为止：
            # 否则模型会「贴心」地自己把步骤执行掉，等于没让用户确认
            if name == PLAN_TOOL and result.get("ok"):
                return "计划已经列好了，确认后我一次性执行。", actions, "llm"
            tool_payload: dict = {
                "ok": result.get("ok"),
                "summary": result.get("summary"),
                "data": result.get("data"),
            }
            if result.get("need_choice"):
                # 让模型知道「不是失败，是等用户选」，别自己再猜一次
                tool_payload["need_choice"] = True
                tool_payload["options"] = [o["label"] for o in (result.get("options") or [])]
            payload.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": json.dumps(tool_payload, ensure_ascii=False),
                }
            )

    return None, actions, "llm"


def run_llm_loop_stream(
    db: Session,
    payload: list[dict],
    code: str = "",
    conversation_id: int | None = None,
    force_plan: bool = False,
):
    """流式版工具循环。yield 事件，最后 `return (文本, 执行记录, engine)`。

    事件类型：
    - `("delta", 文本片段)` —— 直接转给前端做打字机
    - `("action", 执行记录)` —— 某个工具刚跑完，前端可以先渲染卡片
    - `("status", 一句话)` —— 模型正在调工具，让用户知道没卡住

    和 `run_llm_loop` 的区别只在「文本怎么来」：这里逐块拿。工具裁剪、计划拦截、
    参数注入这些规则必须完全一致，所以两边都走 `prepare_tools`。
    """
    actions: list[dict] = []
    tools, pending_plan = prepare_tools(db, payload, conversation_id, force_plan)

    for _ in range(MAX_ROUNDS):
        text = ""
        calls: list[dict] = []
        try:
            for kind, payload_ in llm.stream_chat_message(
                payload, temperature=0.7, max_tokens=800, tools=tools
            ):
                if kind == "delta":
                    text += payload_
                    yield "delta", payload_
                elif kind == "tool_calls":
                    calls = payload_ or []
        except RuntimeError as exc:
            # 流已经开了一半，没法再「返回 None 让上层降级」——把错误推给前端，
            # 同时把已经吐出去的文字留下，上层可以决定要不要接一段规则兜底
            yield "status", f"模型调用中断（{exc}），改用本地规则继续"
            return (text.strip() or None), actions, "rule"

        if not calls:
            return (text.strip() or None), actions, "llm"

        payload.append(
            {"role": "assistant", "content": text, "tool_calls": calls}
        )
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name") or ""
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            if code:
                args["_agent"] = code
            if conversation_id:
                args["_conversation_id"] = conversation_id
            blocked = (
                (pending_plan is not None or force_plan)
                and name != PLAN_TOOL
                and name in TOOLS
                and TOOLS[name].risk == "write"
            )
            if blocked:
                if pending_plan is not None:
                    hint = (
                        f"计划 #{pending_plan.id} 还等着你确认，我没动手。"
                        "在卡片上点「确认执行」，或者先取消它"
                    )
                else:
                    hint = "这一句要改好几处，先列成计划让你确认，我不能直接改"
                result = {"ok": False, "summary": hint}
            else:
                yield "status", f"正在执行：{TOOLS[name].label if name in TOOLS else name}"
                result = run(db, name, args)
            record = _log_action(name, args, result)
            actions.append(record)
            yield "action", record

            if name == PLAN_TOOL and result.get("ok"):
                return "计划已经列好了，确认后我一次性执行。", actions, "llm"

            tool_payload: dict = {
                "ok": result.get("ok"),
                "summary": result.get("summary"),
                "data": result.get("data"),
            }
            if result.get("need_choice"):
                tool_payload["need_choice"] = True
                tool_payload["options"] = [o["label"] for o in (result.get("options") or [])]
            payload.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": json.dumps(tool_payload, ensure_ascii=False),
                }
            )

    return None, actions, "llm"


def actions_text(actions: list[dict]) -> str:
    """模型没给最终文本时，用执行结果拼一段人话。"""
    if not actions:
        return ""
    choices = [a for a in actions if a.get("need_choice")]
    ok = [a for a in actions if a["ok"]]
    bad = [a for a in actions if not a["ok"] and not a.get("need_choice")]

    lines: list[str] = []
    if ok:
        lines += ["### 已执行", ""] + [f"- {a['summary']}" for a in ok]
    for a in choices:
        if lines:
            lines.append("")
        lines += ["### 需要你确认", "", a["summary"], "点下面的选项就能继续，不用重新描述。"]
    if bad:
        if lines:
            lines.append("")
        lines += ["### 没能执行", ""] + [f"- {a['summary']}" for a in bad]
    return "\n".join(lines)


def run_rule_action(
    db: Session, message: str, ctx: dict, code: str = ""
) -> tuple[str | None, list[dict]]:
    """无 Key 时的动作路径。"""
    intent = detect_intent(message, ctx)
    if intent is None:
        return None, []
    name, args = intent
    if code:
        args["_agent"] = code
    result = run(db, name, args)
    return result.get("summary", ""), [_log_action(name, args, result)]


def has_llm() -> bool:
    return available()
