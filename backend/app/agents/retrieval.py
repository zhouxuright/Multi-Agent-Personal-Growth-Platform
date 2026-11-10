"""检索层：把「你自己的数据」变成回答可以引用的证据。

为什么要有这一层：
以前的回答只有结论没有依据，用户没法判断它是真读过你的日志，还是编了一段很像的话。
模型在没有任何材料时不会说「我不知道」，它会顺着语气编——这是幻觉最主要的来源，
而不是模型「记错了」。

做法：
1. **先检索，再生成** —— 把相关的日志 / 目标 / 任务 / 判断 / 记忆 / 经验捞出来，
   编号后放进提示词，明确要求「引用时标 [n]，列表里没有的不许编」。
2. **回答后回填引用** —— 解析回答里的 [n]，只保留真的被用到的，连同原文片段一起返回，
   前端点开就能核对。
3. **检索不到就说检索不到** —— 返回空数组 + `retrieved_count=0`，
   前端显示「没有找到相关记录」，而不是让模型硬答。

打分不用向量：中文短查询用字符二元组覆盖率已经够准，而且零依赖、可解释、
不需要额外 API Key。真正拉开差距的不是相似度算法，而是「敢不敢在没材料时闭嘴」。
"""
from __future__ import annotations

import re
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Decision, Goal, Journal, Memory, Reflection, Task
from . import memory as mem

# 检索结果里最多给几条，太多会挤占提示词、也会让模型挑花眼
MAX_EVIDENCE = 6
# 覆盖率低于这个值就认为不相关。0.12 是实测出来的：
# 再低会把「我最近很累」匹配到任何提到「最近」的日志上
MIN_SCORE = 0.12
# 同一来源最多占几个引用名额，见 search() 里的说明
PER_KIND_CAP = 2

# 对话流水式记忆的前缀。这类记录是「用户问了什么」，不是「用户是什么样的人」，
# 不能当证据引用
SCAFFOLD_PREFIXES = ("用户曾问", "用户问：", "用户说：", "用户提到")

PUNCT = re.compile(r"[\s，。、；：！？,.;:!?~～\-—_（）()\[\]【】\"'“”‘’]")

STOP_BIGRAMS = {
    "什么", "怎么", "为什", "么样", "如何", "可以", "应该", "需要", "一个",
    "我的", "我们", "这个", "那个", "现在", "最近", "今天", "昨天", "帮我",
    "一下", "觉得", "是不", "不是", "有没", "没有", "还是", "就是", "因为",
    "所以", "但是", "然后", "如果", "的话", "了吗", "呢我", "你觉",
}

KIND_LABEL = {
    "journal": "日志",
    "goal": "目标",
    "task": "任务",
    "decision": "判断",
    "memory": "记忆",
    "reflection": "经验",
}

KIND_LINK = {
    "journal": "?page=review",
    "goal": "?page=goals",
    "task": "?page=goals",
    "decision": "?page=review",
    "memory": "?page=agents",
    "reflection": "?page=agents",
}

# 来源权重。用户亲手写的（日志 / 目标）比 Agent 自己沉淀的记忆更该被引用：
# 记忆里有相当一部分是 Agent 的输出转存的，引用它等于「用自己说过的话当证据」，
# 循环自证，反而更不可信。
KIND_WEIGHT = {
    "journal": 1.0,
    "goal": 1.0,
    "task": 0.95,
    "decision": 0.9,
    "memory": 0.82,
    "reflection": 0.78,
}


def _norm(text: str) -> str:
    return PUNCT.sub("", (text or "").lower())


# 用户提问里的指令性废话。不剥掉会稀释查询：「结合我自己的记录说」这七个字
# 贡献了一半的二元组，把真正的关键词「拖延」压到覆盖率算不出来。
FILLER = (
    "结合我自己的记录",
    "结合我自己的",
    "根据我的记录",
    "结合记录",
    "我的记录",
    "我自己的",
    "帮我看看",
    "帮我分析",
    "帮我",
    "请帮我",
    "告诉我",
    "分析一下",
    "看一下",
    "看看",
    "说说",
    "你说",
    "一下",
)

# 同义词扩展。这是中文短查询的关键补丁：
# 用户嘴上说「拖延」，写日志时用的却是「内耗」「纠结」「焦虑」——
# 字面零重合，纯词面检索永远捞不到。不做词向量就得靠这张表，
# 而且这张表是可解释的：命中哪一组，调试时一眼能看出来。
SYNONYMS: dict[str, tuple[str, ...]] = {
    "拖延": ("内耗", "纠结", "焦虑", "不想动", "回避", "拖"),
    "焦虑": ("内耗", "压力", "烦", "睡不着", "紧张"),
    "内耗": ("纠结", "焦虑", "累", "想太多"),
    "累": ("疲惫", "没劲", "精力低", "倦"),
    "睡眠": ("睡", "入睡", "醒", "作息"),
    "储蓄": ("存钱", "记账", "攒钱", "预算", "消费"),
    "学习": ("读书", "看书", "课程", "笔记", "学"),
    "运动": ("跑步", "健身", "锻炼", "步"),
    "专注": ("分心", "效率", "打断", "走神"),
    # 口语 → 书面语。用户嘴上说的和笔记里写的经常不是一个词，
    # 这一组是「同一个意思的两种说法」，不是语义联想。
    "往后拖": ("拖延", "回避", "不想动"),
    "拖着": ("拖延", "积压", "没动"),
    "第一屏": ("首屏", "加载", "白屏", "打开慢"),
    "连不上": ("超时", "连接池", "timeout"),
    "重新渲染": ("重渲染", "渲染", "卡顿"),
    "读到不一样": ("隔离级别", "幻读", "脏读"),
    "越来越慢": ("慢查询", "索引", "全表扫描", "性能"),
    # 技术领域词。这些是受控的领域词表，覆盖面有限但完全可解释，
    # 和向量召回的「黑盒相似度」是两回事。
    "跨域": ("cors", "跨源", "调不通", "调不了"),
    "索引": ("慢查询", "explain", "全表扫描", "最左前缀"),
    "慢查询": ("查得慢", "变慢", "卡顿", "全表扫描"),
    "连接池": ("连不上", "超时", "timeout", "排队"),
    "超时": ("连不上", "timeout", "卡住", "没响应"),
    "首屏": ("第一屏", "加载", "白屏", "打开慢"),
    "重渲染": ("重新渲染", "卡顿", "掉帧"),
    "隔离级别": ("幻读", "脏读", "并发", "读到不一样"),
}

# 同义词命中的权重。低于 1 是因为它终究是推测的相关，
# 不能和「用户原话就出现在这条记录里」等价。
SYNONYM_WEIGHT = 0.5


def clean_query(query: str) -> str:
    q = (query or "").strip()
    for phrase in FILLER:
        q = q.replace(phrase, " ")
    return re.sub(r"\s+", " ", q).strip() or (query or "").strip()


def bigrams(text: str) -> set[str]:
    s = _norm(text)
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)} - STOP_BIGRAMS


def score(query: str, text: str) -> float:
    """查询有多少比例被这条记录覆盖。用覆盖率而不是 Jaccard：

    日志往往很长、查询很短，Jaccard 会被长文本稀释到接近 0，
    导致「明明提到了这件事」却检索不出来。覆盖率只看查询被覆盖了多少。
    """
    q, d = bigrams(query), bigrams(text)
    if not q or not d:
        return 0.0
    base = len(q & d) / len(q)

    expanded: list[str] = []
    for word, syns in SYNONYMS.items():
        if word in query:
            expanded.extend(syns)
    if not expanded:
        return round(base, 4)

    # 每个同义词单独取二元组再合并，不能先拼成一个长串：
    # 拼接会在词与词的交界处造出「耗纠」「结焦」这种不存在的组合，
    # 把分母撑大一倍，本来命中的两个词被稀释到阈值以下。
    e: set[str] = set()
    for term in expanded:
        e |= bigrams(term)
    if not e:
        return round(base, 4)
    return round(min(1.0, base + len(e & d) / len(e) * SYNONYM_WEIGHT), 4)


def _overlap(a: str, b: str) -> float:
    """两条记录的包含度：短的那条有多少被长的覆盖。用来判「是不是同一件事的两种说法」。"""
    ba, bb = bigrams(a), bigrams(b)
    if not ba or not bb:
        return 0.0
    return len(ba & bb) / min(len(ba), len(bb))


def snippet(query: str, text: str, width: int = 76) -> str:
    """截一段最能说明问题的原文：围绕命中位置开窗，而不是永远取开头。"""
    raw = (text or "").strip().replace("\n", " ")
    if len(raw) <= width:
        return raw
    q = bigrams(query)
    best_pos, best_hits = 0, -1
    step = max(1, width // 4)
    for start in range(0, max(1, len(raw) - width + 1), step):
        chunk = raw[start : start + width]
        hits = len(q & bigrams(chunk))
        if hits > best_hits:
            best_pos, best_hits = start, hits
    piece = raw[best_pos : best_pos + width]
    return ("…" if best_pos > 0 else "") + piece + ("…" if best_pos + width < len(raw) else "")


def _fmt_date(value: date | datetime | None) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%m-%d")
    return value.strftime("%m-%d")


def _candidates(db: Session, kinds: set[str] | None, limit_each: int = 80) -> list[dict]:
    """把各类记录统一成 {kind, id, title, text, date}，后面只按文本打分。"""
    out: list[dict] = []

    if kinds is None or "journal" in kinds:
        rows = db.scalars(select(Journal).order_by(Journal.id.desc()).limit(limit_each)).all()
        for r in rows:
            out.append(
                {
                    "kind": "journal",
                    "id": r.id,
                    "title": r.title or "日志",
                    "text": f"{r.title} {r.content}",
                    "body": r.content,
                    "date": _fmt_date(getattr(r, "log_date", None) or r.created_at),
                }
            )

    if kinds is None or "goal" in kinds:
        rows = db.scalars(select(Goal).order_by(Goal.id.desc()).limit(limit_each)).all()
        for r in rows:
            out.append(
                {
                    "kind": "goal",
                    "id": r.id,
                    "title": r.title,
                    "text": f"{r.title} {r.description or ''}",
                    "body": r.description or "",
                    "date": _fmt_date(r.target_date),
                }
            )

    if kinds is None or "task" in kinds:
        rows = db.scalars(select(Task).order_by(Task.id.desc()).limit(limit_each)).all()
        for r in rows:
            out.append(
                {
                    "kind": "task",
                    "id": r.id,
                    "title": r.title,
                    "text": f"{r.title} {r.notes or ''}",
                    "body": r.notes or "",
                    "date": _fmt_date(r.due_date),
                    "status": r.status,
                }
            )

    if kinds is None or "decision" in kinds:
        rows = db.scalars(select(Decision).order_by(Decision.id.desc()).limit(limit_each)).all()
        for r in rows:
            # rationale 是 JSON 数组（一条条理由），不是字符串，得先摊平
            raw = r.rationale or []
            if isinstance(raw, list):
                body = "；".join(str(x) for x in raw)
            else:
                body = str(raw)
            out.append(
                {
                    "kind": "decision",
                    "id": r.id,
                    "title": r.title or "判断",
                    "text": f"{r.title} {body}",
                    "body": body,
                    "date": _fmt_date(r.created_at),
                }
            )

    if kinds is None or "memory" in kinds:
        rows = db.scalars(
            select(Memory).where(Memory.status == mem.ACTIVE).order_by(Memory.id.desc()).limit(limit_each)
        ).all()
        for r in rows:
            # 「用户曾问：……」是对话流水，不是关于用户的事实。
            # 拿它当依据等于循环自证——用户问什么，就把这句话本身当成证据还给他，
            # 相似度还高得离谱（同一句话），会把真正的日志全挤掉。
            if r.content.startswith(SCAFFOLD_PREFIXES):
                continue
            out.append(
                {
                    "kind": "memory",
                    "id": r.id,
                    "title": r.content[:24],
                    "text": r.content,
                    "body": r.content,
                    "date": _fmt_date(r.created_at),
                }
            )

    if kinds is None or "reflection" in kinds:
        rows = db.scalars(
            select(Reflection).where(Reflection.status == "active").order_by(Reflection.id.desc()).limit(40)
        ).all()
        for r in rows:
            for i, lesson in enumerate(r.lessons or []):
                text = lesson.get("text") if isinstance(lesson, dict) else str(lesson)
                if not text:
                    continue
                out.append(
                    {
                        "kind": "reflection",
                        "id": r.id,
                        "title": f"{r.agent_code} 的经验 v{r.version}",
                        "text": text,
                        "body": text,
                        "date": _fmt_date(r.created_at),
                        "sub": i,
                    }
                )

    return out


def search(
    db: Session,
    query: str,
    limit: int = MAX_EVIDENCE,
    kinds: set[str] | None = None,
    min_score: float = MIN_SCORE,
) -> list[dict]:
    """按相关度返回证据。返回的 ref 从 1 开始，和回答里的 [1] 一一对应。"""
    q = clean_query(query)
    if not q:
        return []

    scored: list[tuple[float, dict]] = []
    seen: set[tuple[str, int, int]] = set()
    for item in _candidates(db, kinds):
        key = (item["kind"], item["id"], item.get("sub", 0))
        if key in seen:
            continue
        s = score(q, item["text"]) * KIND_WEIGHT.get(item["kind"], 1.0)
        # 标题命中额外加权：标题是这条记录的主题，命中它比命中正文更能说明相关
        if score(q, item["title"]) >= 0.3:
            s = min(1.0, s + 0.12)
        if s < min_score:
            continue
        seen.add(key)
        scored.append((s, item))

    scored.sort(key=lambda x: (-x[0], -x[1]["id"]))

    # 同源近似去重 + 名额上限。
    # 库里同一件事常有三四种说法（记忆尤其严重，实测「储蓄率」一个主题有 19 条），
    # 光靠相似度挡不住——它们的包含度在 0.35~0.86 之间散着，阈值调高会误伤不同的事。
    # 更可靠的是**按来源限名额**：同一类最多 2 条，剩下 4 个名额留给别的来源。
    # 这样即使某类数据很脏，也不会把引用区塞满同一件事。
    picked: list[tuple[float, dict]] = []
    per_kind: dict[str, int] = {}
    for s, item in scored:
        if per_kind.get(item["kind"], 0) >= PER_KIND_CAP:
            continue
        if any(
            kept["kind"] == item["kind"] and _overlap(item["text"], kept["text"]) >= 0.8
            for _ps, kept in picked
        ):
            continue
        picked.append((s, item))
        per_kind[item["kind"]] = per_kind.get(item["kind"], 0) + 1
        if len(picked) >= limit:
            break

    results: list[dict] = []
    for idx, (s, item) in enumerate(picked, start=1):
        results.append(
            {
                "ref": idx,
                "kind": item["kind"],
                "kind_label": KIND_LABEL.get(item["kind"], item["kind"]),
                "id": item["id"],
                "title": (item["title"] or "")[:60],
                "snippet": snippet(q, item.get("body") or item["text"]),
                "score": round(s, 3),
                "link": KIND_LINK.get(item["kind"], ""),
                "date": item.get("date", ""),
            }
        )
    return results


CITE_RE = re.compile(r"\[(\d{1,2})\]")


def extract_citations(reply: str, evidence: list[dict]) -> list[dict]:
    """从回答里解析 [n]，只保留真的被引用、且确实在证据列表里的那些。

    模型可能引用一个不存在的编号（比如 [9]），这种要丢掉——
    否则前端会展示一个点不开的死链接，比不展示更糟。
    """
    if not reply or not evidence:
        return []
    by_ref = {e["ref"]: e for e in evidence}
    used: list[int] = []
    for m in CITE_RE.finditer(reply):
        n = int(m.group(1))
        if n in by_ref and n not in used:
            used.append(n)
    return [{**by_ref[n], "cited": True} for n in used]


def merge_evidence(*groups: list[dict], limit: int = MAX_EVIDENCE) -> list[dict]:
    """把多组证据合并成一份，并重新编号成连续的 [1][2][3]。

    跨来源的分数**不可比**：知识库给的是重排分（六维加权，0~1），
    日志给的是字符覆盖率（0~1），两者数值范围撞在一起但含义完全不同，
    直接按分数排序等于拿「苹果的甜度」和「橘子的酸度」比大小。

    所以按**组内排名交替取**：每组的第一名都排在最前面，然后第二、第三……
    这是 RRF 的同一个思路——只比排名，不比原始分。好处是两边的头名
    都有机会被模型优先看到，不会因为某一类分数天然偏高就独占引用区。
    """
    buckets = [sorted(g, key=lambda x: -float(x.get("score") or 0)) for g in groups if g]
    out: list[dict] = []
    round_idx = 0
    while len(out) < limit and any(round_idx < len(b) for b in buckets):
        for b in buckets:
            if round_idx < len(b) and len(out) < limit:
                out.append(dict(b[round_idx]))
        round_idx += 1
    for i, e in enumerate(out, start=1):
        e["ref"] = i
    return out


def fallback_citations(evidence: list[dict], limit: int = 2) -> list[dict]:
    """模型一条都没标注时的兜底：把最相关的两条带上，但明确标记 `cited=False`。

    为什么不在正文里硬塞 [1]：那等于替模型伪造引用，用户点开会发现正文根本没提。
    标记成「检索到但没被引用」，既不撒谎，又能让用户看到「其实有这些材料」。
    """
    return [{**e, "cited": False} for e in evidence[:limit]]


def render_evidence(evidence: list[dict]) -> str:
    """渲染成提示词里的一段。编号必须和 extract_citations 对齐。"""
    if not evidence:
        return ""
    lines = ["【可引用的依据】", "下面是检索到的真实记录，回答时如果用到，在句末标注 [编号]。"]
    for e in evidence:
        when = f" {e['date']}" if e.get("date") else ""
        lines.append(f"[{e['ref']}]（{e['kind_label']}{when}）{e['title']}：{e['snippet']}")
    lines.append("规则：只能引用上面出现过的编号；列表里没有的内容不许编，宁可说「没有相关记录」。")
    return "\n".join(lines)
