"""RAG 分块：把长文档切成「检索单元」。

分块是 RAG 里最容易被做坏的一步，而且坏得很隐蔽：
块切得太大，一个块里混着三个主题，向量被平均成「什么都不像」；
块切得太小，答案被切断在两块之间，检索命中哪一块都答不全；
在句子中间硬切，取出来的片段读起来是残句，喂给模型只会诱导它补全。

所以这里的顺序是「结构 → 句子 → 长度」，而不是「长度 → 随便截」：
1. 先按 Markdown 标题把文档切成**语义段**（同一标题下的内容本来就在讲一件事）；
2. 段内按句子边界切，**绝不从句中切**；
3. 只在句子装不下时才硬切，且硬切必须发生在超长单句上（比如一整段没有标点的流水账）。

三个必须处理的边界，漏一个就会死循环或产出垃圾：
- **超长单句**：一段 3000 字没有句号。不先硬切，贪心打包会永远装不下 → 死循环。
- **overlap 必须小于 size 的一半**：否则每次回退都退回到起点，i 不前进 → 死循环。
- **块间重叠要落在句子起点**：按字符数回退会切出半句话，等于白做句子对齐。
"""
from __future__ import annotations

import re

# 句子结束符。中文标点直接断句；英文句点要求后面是空白或结尾，
# 否则 "3.14" 和 "v1.2.0" 会被切成三句
SENT_END = re.compile(r"[。！？；!?;]+|\n+|\.(?=\s|$)")

# Markdown 标题。只认行首的 #，行内 # 不算
HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$", re.M)

DEFAULT_SIZE = 420
DEFAULT_OVERLAP = 80
DEFAULT_MIN_SIZE = 80
MAX_CHUNKS = 4000

STRATEGIES = ("structure", "sentence", "fixed")


def sentences(text: str) -> list[tuple[int, int]]:
    """返回每个句子的 [start, end)。区间首尾相接，覆盖全文。"""
    out: list[tuple[int, int]] = []
    start = 0
    for m in SENT_END.finditer(text):
        end = m.end()
        if end > start:
            out.append((start, end))
        start = end
    if start < len(text):
        out.append((start, len(text)))
    return out


def sections(text: str) -> list[tuple[str, int, int]]:
    """按 Markdown 标题切段，返回 (标题路径, start, end)。

    标题路径用 `>` 连接层级（"总览 > 数据流"），检索命中后前端能显示
    「这段话出自哪一节」，用户核对起来比看裸片段快得多。
    """
    marks = [(m.start(), m.end(), len(m.group(1)), m.group(2).strip()) for m in HEADING.finditer(text)]
    if not marks:
        return [("", 0, len(text))]

    out: list[tuple[str, int, int]] = []
    # 第一个标题之前的内容（前言）单独成段
    if marks[0][0] > 0:
        head = text[: marks[0][0]]
        if head.strip():
            out.append(("", 0, marks[0][0]))

    stack: list[tuple[int, str]] = []
    for idx, (line_start, line_end, level, title) in enumerate(marks):
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        path = " > ".join(t for _lv, t in stack)
        body_start = line_end
        body_end = marks[idx + 1][0] if idx + 1 < len(marks) else len(text)
        if body_end > body_start:
            out.append((path, body_start, body_end))
    return out


def _units(text: str, start: int, end: int, size: int) -> list[tuple[int, int]]:
    """段内最小切分单元：句子；超过 size 的单句先硬切成 size 的片。

    这一步是防死循环的关键——贪心打包假设「每个单元都装得进一个块」，
    超长单句打破这个前提，必须先拆掉。
    """
    out: list[tuple[int, int]] = []
    for s, e in sentences(text[start:end]):
        s, e = s + start, e + start
        if e - s <= size:
            out.append((s, e))
            continue
        p = s
        while p < e:
            out.append((p, min(p + size, e)))
            p += size
    return out


def _pack(units: list[tuple[int, int]], size: int, overlap: int) -> list[tuple[int, int]]:
    """把单元贪心装进不超过 size 的块，块间保留 overlap 字符的上下文。

    `i` 每轮至少前进 1，这是不死循环的保证：即使 overlap 设成 size，
    最坏也只是退到 i+1，不会原地打转。
    """
    if not units:
        return []
    chunks: list[tuple[int, int]] = []
    i = 0
    n = len(units)
    while i < n and len(chunks) < MAX_CHUNKS:
        start = units[i][0]
        end = units[i][1]
        j = i + 1
        while j < n and units[j][1] - start <= size:
            end = units[j][1]
            j += 1
        chunks.append((start, end))
        if j >= n:
            break
        if overlap <= 0:
            i = j
            continue
        # 回退到「最早的、起点不早于 end-overlap 的单元」，保证重叠落在句子边界上。
        # k 的下界是 i+1（while 条件 k-1 > i 保证），所以这里一定前进，不会死循环
        target = end - overlap
        k = j
        while k - 1 > i and units[k - 1][0] >= target:
            k -= 1
        i = max(k, i + 1)
    return chunks


def _fixed_units(text: str, size: int) -> list[tuple[int, int]]:
    """纯字符窗口，不管句子边界。给「没有标点的表格 / 代码 / 日志」兜底用。"""
    return [(p, min(p + size, len(text))) for p in range(0, len(text), size)]


def chunk_text(
    text: str,
    size: int = DEFAULT_SIZE,
    overlap: int = DEFAULT_OVERLAP,
    min_size: int = DEFAULT_MIN_SIZE,
    strategy: str = "structure",
) -> list[dict]:
    """切成块，返回 [{ordinal, text, heading, char_start, char_end}]。

    `char_start` / `char_end` 指向原文的真实偏移，前端可以据此高亮原句——
    这是「可核对」的前提：只给一段截断的文字，用户没法确认它是不是原文。
    """
    body = (text or "").strip()
    if not body:
        return []
    # 下限 80：再小就会切出大量碎片块，检索命中也没法用。
    # 注意这里是**静默抬高**，调用方传 50 会按 80 处理，接口层另有 ge=80 的校验
    size = max(80, int(size))
    # overlap 必须显著小于 size，否则相邻块几乎完全重复，去重后等于没切
    overlap = max(0, min(int(overlap), size // 2))
    # min_size 必须跟着 size 缩放。写死 80 的时候，块大小设成 100 就会出问题：
    # 切出来的每块都不到 80，末尾碎块合并逻辑会把它们一路并回去，
    # 最后只剩一块、长度远超设定值——「按 100 字切」变成了「根本不切」。
    min_size = max(0, min(int(min_size), size // 3))
    if strategy not in STRATEGIES:
        strategy = "structure"

    spans: list[tuple[str, int, int]] = []
    if strategy == "fixed":
        spans = [("", s, e) for s, e in _fixed_units(body, size)]
    elif strategy == "sentence":
        spans = [("", s, e) for s, e in _pack(_units(body, 0, len(body), size), size, overlap)]
    else:
        for heading, sec_start, sec_end in sections(body):
            for s, e in _pack(_units(body, sec_start, sec_end, size), size, overlap):
                spans.append((heading, s, e))

    out: list[dict] = []
    for heading, s, e in spans:
        piece = body[s:e].strip()
        if not piece:
            continue
        # strip 之后真实偏移要跟着修正，否则前端高亮会整体偏移
        lead = len(body[s:e]) - len(body[s:e].lstrip())
        start = s + lead
        out.append(
            {
                "ordinal": len(out),
                "text": piece,
                "heading": heading,
                "char_start": start,
                "char_end": start + len(piece),
            }
        )

    # 末尾碎块并回前一块：一个 20 字的尾巴单独成块，检索到了也答不出东西。
    # 但**只在同一标题下才合并**——跨标题合并会把「存储」小节的内容
    # 挂到「数据流」小节名下，前端显示出处时直接指错地方，
    # 而且用户核对时会发现原文里这句话根本不在那一节。
    if len(out) >= 2 and len(out[-1]["text"]) < min_size and out[-1]["heading"] == out[-2]["heading"]:
        tail = out.pop()
        prev = out[-1]
        prev["text"] = body[prev["char_start"] : tail["char_end"]].strip()
        prev["char_end"] = tail["char_end"]
    return out
