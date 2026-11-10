"""多轮对话：上下文构建 + LLM 推理 + 规则降级。"""
from __future__ import annotations

import re
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Agent, AgentRun, Conversation, Memory, Message
from ..rag import pipeline as rag_pipeline
from ..rag.faithfulness import check as faith_check
from . import followup, llm, retrieval
from . import memory as mem
from . import reflection as refl
from .action import (
    actions_text,
    looks_multi_step,
    needs_choice,
    run_llm_loop,
    run_llm_loop_stream,
    run_rule_action,
)
from .context import build_context
from .engine import RULE_ENGINE
from .llm import available
from .tools import TOOLS

MAX_HISTORY = 8

# 引用落库时保留的字段。和 `schemas.CitationOut` 对齐，
# 多出来的（text / context）只用于忠实度判定，不该进库也不该进响应。
CITE_STORE_FIELDS = (
    "ref",
    "kind",
    "kind_label",
    "id",
    "title",
    "snippet",
    "score",
    "link",
    "date",
    "cited",
)


def _snapshot(ctx: dict) -> str:
    """把数据快照压成紧凑文本，控制 token。"""
    lvl = ctx["level"]
    radar = " ".join(f"{r['label']}{r['score']}" for r in ctx["radar"])
    lines = [
        f"日期：{ctx['today']} {ctx['weekday']}",
        f"用户：{ctx['user']['name']} | Lv{lvl['level']} {lvl['level_name']} | XP {lvl['xp']} "
        f"({lvl['xp_in_level']}/{lvl['xp_for_next']}) | 连续活跃 {ctx['streak']} 天",
        f"五维：{radar}",
        f"今日：待办 {len(ctx['tasks_todo'])} 项（逾期 {ctx['overdue_count']}）| "
        f"习惯 {ctx['today_stats']['habits_done']}/{ctx['today_stats']['habits_total']} | "
        f"焦点分 {ctx['today_stats']['focus_score']}",
    ]
    if ctx["goals"]:
        lines.append("活跃目标：")
        for g in ctx["goals"][:4]:
            lines.append(f"- {g['title']}（{g['domain']}, {g['progress']}%, 截止 {g['target_date'] or '无'}）")
    if ctx["tasks_todo"]:
        lines.append("待办（按优先级）：")
        for t in ctx["tasks_todo"][:6]:
            lines.append(
                f"- [P{t['priority']}] {t['title']}"
                f"{'（逾期）' if t['overdue'] else ''}{'（今天截止）' if t['due_date'] == ctx['today'] else ''}"
            )
    if ctx["habits"]:
        lines.append("习惯：")
        for h in ctx["habits"][:5]:
            lines.append(
                f"- {h['name']} 连续{h['streak']}天 本周{h['week_count']}/{h['target_per_week']}"
                f"{'（今日已打卡）' if h['checked_today'] else ''}"
            )
    if ctx["journals"]:
        lines.append("最近日志：")
        for j in ctx["journals"][:3]:
            lines.append(f"- {j['date']} {j['title']}（情绪{j['mood']}/5 精力{j['energy']}/5）：{j['excerpt'][:40]}")
    return "\n".join(lines)


def build_system_prompt(
    agent: Agent,
    ctx: dict,
    memories: list[Memory],
    evidence: list[dict] | None = None,
    lessons: list[str] | None = None,
) -> str:
    parts = [
        agent.system_prompt,
        "",
        "【用户实时数据快照】",
        _snapshot(ctx),
    ]
    globals_text, own_text = mem.render(memories)
    if globals_text:
        parts += ["", "【全局约束（所有 Agent 共享，必须遵守）】", globals_text]
    if own_text:
        parts += ["", "【你过去沉淀的记忆】", own_text]

    # 经验来自这个 Agent 自己的历史复盘，优先级高于通用话术：
    # 它是「我上次在这件事上栽过」的具体教训，不是泛泛的岗位说明
    if lessons:
        parts += ["", "【你自己复盘出来的经验（优先遵守）】"]
        parts += [f"- {text}" for text in lessons[:3]]

    if evidence:
        parts += ["", retrieval.render_evidence(evidence)]

    parts += [
        "",
        "【你可以直接操作数据】",
        "你手上有这些工具："
        + " / ".join(t.name for t in TOOLS.values())
        + "。规则如下：",
        "1. 用户明确要求执行动作时，**直接调用工具**，不要说「你可以去新建一个任务」这种废话。",
        "2. 不确定是哪个任务时，先调用 list_tasks 查，不要猜 id。",
        "3. 调用完成后用一句话确认改了什么，不要复述工具返回的原始 JSON。",
        "4. 用户只是在咨询、没有要求执行时，不要调用任何写工具。",
        "5. 工具返回 ok=false 时，如实告诉用户没成功以及原因，不要假装成功。",
        "6. 区分「描述」和「指令」：用户说「我昨天把接口跑通了」只是陈述，不要顺手把任务标记完成；"
        "只有出现「帮我记」「标记完成」「建个任务」「打卡」这类明确指令时才执行。",
        "7. 一条消息最多执行 2 个写动作，除非用户明确列了多件事。",
        "8. 用户给出身体限制、禁忌、稳定偏好时（如「膝盖有伤」「别排早上 7 点前」），"
        "用 remember 工具记下来；凡是所有 Agent 都该遵守的硬约束，scope 设为 global。",
        "9. 遇到明显超出你职责、且有更合适 Agent 的问题时，用 handoff 转交，"
        "reason 里写清楚为什么该由对方接。不要为了转交而转交。",
        "10. 用户一次要求做多件事（3 个及以上写操作，如「帮我把这周排好」「把不重要的都降级」）时，"
        "先调用 propose_plan 列出计划让用户确认，不要自己逐个直接执行；只有一两件小事才直接做。"
        "计划一旦提交就结束这一轮，等用户在卡片上确认；不要重复提交计划，也不要绕过它自己动手。",
        "11. 如果本轮有工具返回「计划还等着确认」，直接请用户去卡片上确认或取消，不要换个工具再试一次。",
        "",
        "【对话要求】",
        "1. 必须基于上面的真实数据回答，不要编造不存在的数据或事件。",
        "2. 回答控制在 250 字以内，具体、可执行，避免空话套话。",
        "3. 如果用户在追问上一轮建议，要承接上下文，不要重复整段建议。",
        "4. 用 Markdown 输出，可以用小标题和列表，但不要过长。",
        "5. 如果数据不足以回答，直接说明缺什么，并给出下一步建议。",
        "6. 上面给了【可引用的依据】时，用到哪条就在那句话末尾标 [编号]（如 [1]）；"
        "没用到的不要标，更不许编一个不存在的编号。一条依据都没用到就不用标。",
    ]
    return "\n".join(parts)


# ---------------------------------------------------------------- 规则降级
def _top_task_line(ctx: dict) -> str:
    if not ctx["tasks_todo"]:
        return "当前没有待办任务。"
    t = ctx["tasks_todo"][0]
    return f"第一项是「{t['title']}」（P{t['priority']}）"


_CN_NUM = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _ordinal(q: str) -> int | None:
    """从「第二个」「第 2 项」「第三条」里取出序号。"""
    m = re.search(r"第\s*([一二三四五六七八九十\d]+)\s*(?:个|项|条|件|步)", q)
    if not m:
        return None
    raw = m.group(1)
    return int(raw) if raw.isdigit() else _CN_NUM.get(raw)


def _last_assistant(history: list[Message]) -> str:
    for m in reversed(history):
        if m.role == "assistant" and m.content.strip():
            return m.content
    return ""


_FOLLOW_PHRASES = (
    "继续", "然后呢", "还有呢", "接着", "展开说说", "详细说说",
    "再说说", "具体怎么做", "具体点", "怎么落地",
)


def _is_followup(q: str) -> bool:
    """只有明确的指代才接管，避免把「那存钱呢」这种新问题也当成追问。"""
    return _ordinal(q) is not None or any(p in q for p in _FOLLOW_PHRASES)


def _followup(ctx: dict, q: str, history: list[Message]) -> str | None:
    """承接上一轮。

    规则引擎以前完全没读 history（参数传进来了但没用），
    于是无 Key 时追问「那第二个呢」只能回一段和上文无关的通用建议。
    """
    if not _is_followup(q):
        return None
    prev = _last_assistant(history)
    if not prev:
        return None

    todo = ctx["tasks_todo"]
    n = _ordinal(q)
    if n is not None:
        if not todo:
            return "待办已经清空了，没有第几项可展开。要不要先建一个新任务？"
        if n > len(todo):
            return f"今天待办只有 {len(todo)} 项，没有第 {n} 项。"
        t = todo[n - 1]
        due = f"截止 {t['due_date']}" if t["due_date"] else "没有硬截止"
        lines = [
            f"### 第 {n} 项：{t['title']}",
            "",
            f"- 优先级 P{t['priority']}，{due}",
            f"- 领域：{t['domain']}",
            "",
            "**怎么切**：先做能独立交付的最小一块（30–50 分钟），剩下的排到下一段。",
            "**什么算做完**：先写一句验收标准，达成就打勾，别边做边扩范围。",
        ]
        if t["overdue"]:
            lines.insert(3, "- ⚠ 已逾期，建议今天优先清偿")
        return "\n".join(lines)

    # 其余指代式追问：接着上一轮的结论往下推一层，而不是重讲一遍
    head = next(
        (ln.strip().lstrip("#>-* ").strip() for ln in prev.splitlines() if len(ln.strip()) > 6),
        prev[:40],
    )
    lines = [f"接着刚才「{head[:36]}」往下说：", ""]
    if ctx["tasks_todo"]:
        top = ctx["tasks_todo"][0]
        lines.append(f"- 现在最该动的是「{top['title']}」（P{top['priority']}）")
    else:
        lines.append("- 待办已清空，可以从长期目标里挑一个最小切片")
    if ctx["overdue_count"]:
        lines.append(f"- 但有 {ctx['overdue_count']} 项逾期，先清逾期再谈优化")
    lowest = min(ctx["radar"], key=lambda r: r["score"])
    lines += [
        f"- 五维最低是「{lowest['label']}」{lowest['score']} 分，今天给它留 25 分钟就够",
        "",
        "想展开哪一条，直接说「第几个」或「具体怎么做」。",
    ]
    return "\n".join(lines)


def rule_reply(code: str, ctx: dict, message: str, history: list[Message]) -> str:
    """无 Key 或 LLM 失败时的确定性回答，保证对话不会哑掉。"""
    q = message
    ts = ctx["today_stats"]
    lowest = min(ctx["radar"], key=lambda r: r["score"])

    if any(k in q for k in ("为什么", "依据", "原因", "顺序", "排序")):
        return "\n".join(
            [
                "### 排序依据",
                "",
                f"{_top_task_line(ctx)}，排序同时看三个变量：",
                "",
                "1. **截止压力**：逾期任务一律前置，避免心理负债累积",
                "2. **优先级标记**：P1 视为阻塞后续的关键路径",
                "3. **领域缺口**：当前最低维度是"
                f"「{lowest['label']}」{lowest['score']} 分，相关任务会被适当提权",
                "",
                f"今天逾期 {ctx['overdue_count']} 项，"
                + ("所以第一件事是清偿逾期。" if ctx["overdue_count"] else "没有逾期，所以可以按价值排序。"),
            ]
        )

    if any(k in q for k in ("小时", "来不及", "时间不够", "忙", "压缩", "只剩")):
        todo = ctx["tasks_todo"][:3]
        lines = ["### 压缩版方案（按 2 小时算）", ""]
        if not todo:
            lines.append("待办已清空，这 2 小时建议用来推进长期目标的最小切片。")
        else:
            lines.append(f"1. **0–50 分钟**：{todo[0]['title']}（只做核心部分，不做收尾）")
            if len(todo) > 1:
                lines.append(f"2. **60–100 分钟**：{todo[1]['title']}")
            if len(todo) > 2:
                lines.append(f"3. **100–120 分钟**：{todo[2]['title']}（能推多少算多少）")
            lines.append("")
            lines.append("**砍掉的**：所有非 P1/P2 的任务今天不做，明天再排。")
        lines.append("")
        lines.append(f"**提醒**：今日焦点分 {ts['focus_score']}/100，先完成一项就能明显抬升。")
        return "\n".join(lines)

    if any(k in q for k in ("瓶颈", "问题", "最大", "改进", "短板")):
        return "\n".join(
            [
                "### 当前瓶颈判断",
                "",
                f"- 最低维度：**{lowest['label']} {lowest['score']} 分**",
                f"- 今日焦点分：{ts['focus_score']}/100（习惯 {ts['habits_done']}/{ts['habits_total']}，"
                f"任务完成 {ts['tasks_done']}）",
                f"- 连续活跃：{ctx['streak']} 天",
                "",
                "**结论**：短板集中在「"
                + lowest["label"]
                + "」，而不是整体执行力。建议本周只针对这一个维度设计一个最小动作，不要全面铺开。",
            ]
        )

    if any(k in q for k in ("习惯", "坚持", "断", "打卡")):
        habits = ctx["habits"]
        if not habits:
            return "### 习惯\n\n还没有建立习惯。先选一个 2 分钟能完成的动作，绑定在固定时间点之后。"
        weakest = min(habits, key=lambda h: h["week_count"] / max(h["target_per_week"], 1))
        return "\n".join(
            [
                "### 习惯诊断",
                "",
                f"最薄弱的是 **{weakest['name']}**（本周 {weakest['week_count']}/{weakest['target_per_week']}，"
                f"连续 {weakest['streak']} 天）。",
                "",
                "**建议**：把它降到原目标的一半，先恢复连续性。断签两天以上才是系统崩坏的信号，一天不算。",
            ]
        )

    # 指代式追问（「那第二个呢」「继续」）：先承接上文，别答非所问
    follow = _followup(ctx, q, history)
    if follow:
        return follow

    # 默认：返回该 Agent 的完整规则建议（截断）
    rule = RULE_ENGINE.get(code)
    if rule:
        text = rule(ctx)
        lines = text.split("\n")
        return "\n".join(lines[:16]) + "\n\n> 想深入某一点，可以继续问我「为什么是这个顺序」或「只剩 2 小时怎么安排」。"
    return "我暂时无法回答这个问题。"


# ---------------------------------------------------------------- 主流程
def _prepare(
    db: Session,
    code: str,
    message: str,
    conversation_id: int | None = None,
) -> dict:
    """会话准备：建会话、落用户消息、取历史、构建上下文与提示词。

    抽出来是因为流式和非流式必须走**同一套**上下文构建——历史条数、
    检索策略、记忆注入、系统提示词，任何一处不一致都会让「同一个问题
    在流式和非流式下得到不同回答」，那是最难查的一类 bug。
    """
    agent = db.scalar(select(Agent).where(Agent.code == code))
    if agent is None:
        raise ValueError(f"Agent 不存在: {code}")

    conv: Conversation | None = None
    if conversation_id:
        conv = db.get(Conversation, conversation_id)
    if conv is None:
        conv = Conversation(agent_code=code, title=(message.strip()[:28] or "新对话"))
        db.add(conv)
        db.commit()
        db.refresh(conv)

    db.add(Message(conversation_id=conv.id, role="user", content=message))
    db.commit()

    # 只取最近 MAX_HISTORY 条：再多也塞不进提示词预算，
    # 而「最近 4 轮」对指代消解已经够用（更早的靠 memories 承接）
    history = db.scalars(
        select(Message)
        .where(Message.conversation_id == conv.id)
        .order_by(Message.id.desc())
        .limit(MAX_HISTORY)
    ).all()
    history = list(reversed(history))

    ctx = build_context(db, message)
    memories = mem.pick(db, code)
    mem.touch(db, memories)

    started = time.perf_counter()
    mode = "rule"
    payload: list[dict] | None = None
    evidence: list[dict] = []
    retrieval_used = False

    if needs_choice(db, message, ctx):
        # 意图明确但对象模糊：先把候选摆出来，别让模型自己挑一个
        mode = "choice"
    elif available():
        mode = "llm"
        # 先检索再生成：把「你自己的记录」编号塞进提示词，回答才有据可依
        evidence = retrieval.search(db, message)
        # 知识库文档是另一类证据源（长文档，需要分块+向量+重排），单独走 RAG 链路。
        # 用 try 兜住：RAG 是新增能力，任何异常都不该让整个对话 500——
        # 降级成「只有结构化证据」比「用户问不了话」好得多。
        try:
            doc_hits = rag_pipeline.search(db, message)
        except Exception:
            doc_hits = []
        if doc_hits:
            evidence = retrieval.merge_evidence(evidence, doc_hits)
        retrieval_used = True
        lessons = refl.active_lessons(db, code)
        payload = [
            {"role": "system", "content": build_system_prompt(agent, ctx, list(memories), evidence, lessons)}
        ]
        payload += [{"role": m.role, "content": m.content} for m in history]

    return {
        "agent": agent,
        "conv": conv,
        "history": history,
        "ctx": ctx,
        "memories": memories,
        "started": started,
        "mode": mode,
        "payload": payload,
        "evidence": evidence,
        "retrieval_used": retrieval_used,
    }


def _shown_before(history: list, rounds: int = 2) -> list[str]:
    """最近几轮已经展示过的追问按钮。

    只取最近 2 轮：再往前用户早忘了，把它们也算进去会让追问池被慢慢掏空，
    最后退化成兜底文案——那比重复更糟。
    """
    out: list[str] = []
    for item in history or []:
        if getattr(item, "role", "") != "assistant":
            continue
        for text in getattr(item, "followups", None) or []:
            if isinstance(text, str):
                out.append(text)
    return out[-rounds * followup.MAX_N :]


def _finalize(
    db: Session,
    code: str,
    message: str,
    prep: dict,
    reply: str,
    actions: list[dict],
    engine: str,
) -> tuple[Message, dict]:
    """收尾：引用解析、忠实度、落库、追问。流式和非流式共用。"""
    conv: Conversation = prep["conv"]
    ctx: dict = prep["ctx"]
    evidence: list[dict] = prep["evidence"]

    # 引用只保留模型真的标注过的；一条都没标时退回「检索到但未引用」，
    # 前端要能区分这两种状态，否则等于替模型伪造依据
    citations = retrieval.extract_citations(reply, evidence)
    if not citations and evidence:
        citations = retrieval.fallback_citations(evidence)

    # 忠实度：回答里的每句断言是否被引用证据支撑。
    # 放在引用解析之后、落库之前——它要评的就是「带引用的这段回答」。
    # 用 try 兜住：这是新加的观测能力，算不出来不该让用户收不到回答。
    faith: dict | None = None
    try:
        faith = faith_check(reply, citations, evidence)
    except Exception:
        faith = None

    latency = int((time.perf_counter() - prep["started"]) * 1000)

    # 落库前只留展示字段。引用里可能带着整段上下文（最多 6 段 × 900 字），
    # 原样存进 messages.citations 等于每条回答多写 5KB 进库，
    # 而前端只用得到 snippet 和跳转链接。
    stored_citations = [
        {k: c.get(k) for k in CITE_STORE_FIELDS} for c in citations if c.get("ref")
    ]

    # 追问按钮：必须在这里算，因为要用到 ctx、history、actions、citations
    # 这四样都只有对话层拿得到，路由层拿不到。
    # 算在落库之前，才能跟着这条消息一起存下去，供下一轮避开。
    followups = followup.build(
        code=code,
        question=message,
        ctx=ctx,
        meta={"citations": citations},
        actions=actions,
        history=prep["history"],
        shown=_shown_before(prep["history"]),
    )

    asst = Message(
        conversation_id=conv.id,
        role="assistant",
        content=reply,
        engine=engine,
        latency_ms=latency,
        citations=stored_citations or None,
        faith_score=(faith or {}).get("score"),
        faith_detail=faith,
        followups=followups or None,
    )
    db.add(asst)
    run = AgentRun(
        agent_code=code,
        trigger_event="chat",
        input_summary=message[:250],
        output_text=reply,
        actions={},
        status="success",
        engine=engine,
        latency_ms=latency,
    )
    llm.apply_usage(run)
    db.add(run)
    db.flush()
    for i, item in enumerate(actions):
        item["run_id"] = run.id
        item["index"] = i
    run.actions = {
        "conversation_id": conv.id,
        "round": conv.message_count // 2 + 1,
        "tool_calls": actions,
        # 检索留痕：事后能查「这次回答到底基于什么材料」
        "evidence": [{"ref": e["ref"], "kind": e["kind"], "id": e["id"]} for e in evidence],
        "cited": [c["ref"] for c in citations if c.get("cited")],
    }
    conv.message_count = conv.message_count + 2
    prep["agent"].total_runs += 1
    db.commit()
    db.refresh(asst)
    db.refresh(conv)

    # 只把第一轮用户问题沉淀为记忆，避免多轮把噪音写进去
    if conv.message_count <= 2:
        # 走 mem.remember 而不是直接 db.add：同一个问题问两遍不该堆两条记忆
        mem.remember(
            db,
            code,
            f"用户曾问：{message[:100]}",
            scope=mem.AGENT,
            importance=0.5,
        )

    meta = {
        "citations": citations,
        "retrieval_used": prep["retrieval_used"],
        "evidence_count": len(evidence),
        "faith": faith,
        "faith_score": (faith or {}).get("score"),
        "faith_verdict": (faith or {}).get("verdict", ""),
        "faith_unsupported": (faith or {}).get("unsupported", []),
        # 已经算好并存进消息里了，这里直接带出去给前端
        "followups": followups,
    }
    return asst, meta


# 打字机的节奏。规则路径的回答是瞬间算完的，如果一次性推给前端，
# 用户看到的是「点了 → 空白 → 一大段」，和流式路径的体验完全割裂。
# 切块之后两条路径看起来一致，而 12ms × 约 100 块 ≈ 1.2 秒，不会让人觉得慢。
TYPE_DELAY = 0.012
TYPE_SIZE = 3


def _typewriter(text: str, size: int = TYPE_SIZE):
    """把算好的文本切成小块，模拟逐字输出。

    遇到标点就提前断开：按固定字数硬切会把「逾期，先」这种半句推出去，
    前端一渲染就是断句错乱。
    """
    buf = ""
    for ch in text:
        buf += ch
        if len(buf) >= size or ch in "。！？；，、\n":
            yield buf
            buf = ""
            time.sleep(TYPE_DELAY)
    if buf:
        yield buf


def _action_event(record: dict) -> dict:
    """推给前端的动作卡片。`run_id` / `index` 要等落库后才有，这里不给。"""
    return {
        "name": record.get("name", ""),
        "label": record.get("label", ""),
        "summary": record.get("summary", ""),
        "ok": bool(record.get("ok")),
        "need_choice": bool(record.get("need_choice")),
        "options": record.get("options") or [],
    }


def chat_stream(
    db: Session,
    code: str,
    message: str,
    conversation_id: int | None = None,
):
    """SSE 用的流式对话。yield `(event, data)`。

    事件序列：

        start   → 会话 id、本轮走哪条路（llm / rule / choice）
        status  → 一句进度（检索中 / 执行中），让用户知道没卡住
        delta   → 文本片段，前端追加到气泡里
        action  → 工具刚执行完，前端可以先渲染卡片
        done    → 完整消息 + 引用 + 忠实度 + 追问，前端用它对账
        error   → 出错了，附一句人话

    `done` 里的 `asst` 是 ORM 对象，由路由层序列化——这一层不依赖 schemas，
    否则 agent 层和接口层就绑死了。
    """
    try:
        prep = _prepare(db, code, message, conversation_id)
    except ValueError as exc:
        yield "error", {"message": str(exc)}
        return

    conv: Conversation = prep["conv"]
    yield "start", {
        "conversation_id": conv.id,
        "agent": code,
        "mode": prep["mode"],
        "retrieval_used": prep["retrieval_used"],
        "evidence_count": len(prep["evidence"]),
    }

    reply = ""
    actions: list[dict] = []
    engine = "rule"

    if prep["mode"] == "choice":
        yield "status", {"text": "正在确认你指的是哪一个"}
        _summary, rule_actions = run_rule_action(db, message, prep["ctx"], code)
        actions = rule_actions
        for piece in _typewriter(actions_text(rule_actions)):
            reply += piece
            yield "delta", {"text": piece}
        engine = "rule"

    elif prep["mode"] == "llm":
        yield "status", {"text": "正在读你的记录"}
        stream = run_llm_loop_stream(
            db, prep["payload"], code, conv.id, force_plan=looks_multi_step(message)
        )
        final_text = ""
        while True:
            try:
                kind, payload = next(stream)
            except StopIteration as stop:
                final_text, actions, engine = stop.value
                break
            if kind == "delta":
                reply += payload
                yield "delta", {"text": payload}
            elif kind == "action":
                actions.append(payload)
                yield "action", _action_event(payload)
            elif kind == "status":
                yield "status", {"text": payload}

        if not final_text and actions:
            # 模型只调了工具、没给总结：用执行结果拼一段，同样逐块推
            engine = "llm"
            for piece in _typewriter(actions_text(actions)):
                reply += piece
                yield "delta", {"text": piece}

    if not reply:
        # 走到这里说明模型不可用、或者只调了工具没给文本。
        # 兜底必须是「先决定文本、再分片推」，不能边算边推——规则函数是原子的。
        summary, rule_actions = run_rule_action(db, message, prep["ctx"], code)
        if rule_actions and summary:
            actions = rule_actions
            fallback = actions_text(rule_actions)
        else:
            fallback = rule_reply(code, prep["ctx"], message, prep["history"])
        engine = "rule"
        for piece in _typewriter(fallback):
            reply += piece
            yield "delta", {"text": piece}

    asst, meta = _finalize(db, code, message, prep, reply, actions, engine)
    yield "done", {
        "asst": asst,
        "actions": actions,
        "meta": meta,
    }


def chat(
    db: Session,
    code: str,
    message: str,
    conversation_id: int | None = None,
) -> tuple[Conversation, Message, list[dict], dict]:
    """一次性返回完整回答。SSE 那条路径见 `chat_stream`。"""
    prep = _prepare(db, code, message, conversation_id)
    reply: str | None = None
    engine = "rule"
    actions: list[dict] = []

    if prep["mode"] == "choice":
        _summary, rule_actions = run_rule_action(db, message, prep["ctx"], code)
        actions = rule_actions
        reply = actions_text(rule_actions)
        engine = "rule"
    elif prep["mode"] == "llm":
        reply, actions, engine = run_llm_loop(
            db, prep["payload"], code, prep["conv"].id, force_plan=looks_multi_step(message)
        )
        if not reply and actions:
            reply = actions_text(actions)
            engine = "llm"
        if not reply:
            actions = []

    if not reply:
        summary, rule_actions = run_rule_action(db, message, prep["ctx"], code)
        if rule_actions and summary:
            actions = rule_actions
            reply = actions_text(rule_actions)
        else:
            reply = rule_reply(code, prep["ctx"], message, prep["history"])
        engine = "rule"

    asst, meta = _finalize(db, code, message, prep, reply, actions, engine)
    return prep["conv"], asst, actions, meta
