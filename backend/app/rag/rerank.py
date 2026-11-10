"""重排序：把融合后的候选按「真的能回答问题」重新排一遍。

融合分（RRF）回答的是「这个块被几路、排多前」，它不知道块里到底有没有答案。
典型翻车：一个块标题是「接口联调记录」，正文只有一句「今天没联调」——
BM25 因为标题命中给了高分，向量也不低，但拿它回答「联调卡在哪」毫无用处。

重排用六个可解释的特征重新打分，而不是再训一个模型：

| 特征 | 为什么算它 |
| --- | --- |
| `cover` | 查询的核心 token 有多少真的出现在块里。最硬的字面信号 |
| `bm25` | 归一化后的 BM25 分。保留词频与 IDF 的判断 |
| `vec` | 余弦。补「换了说法但意思接近」的情况 |
| `consensus` | 被几路召回。多路共识比单路高分可靠 |
| `title` | 命中文档标题或标题路径。标题是这块的主题声明 |
| `len_fit` | 长度是否落在 150~700 字。太短没内容，太长被稀释 |

权重是手调的，但**每一维都可解释、可单独关掉**——这比一个黑盒 cross-encoder
更适合这个项目：出问题时能立刻看出是哪一维把错误结果顶上来的。

LLM 重排作为可选项（`use_llm`），因为它是唯一能判断「这段到底答不答得上」的方法。
但模型返回的编号必须校验：它经常给出不存在的序号、重复序号、或者少给几个，
直接采信会让结果列表错位甚至丢块。
"""
from __future__ import annotations

from .bm25 import unique_tokens
from .llm_bridge import extract_json, llm_chat

WEIGHTS = {
    "cover": 0.28,
    "bm25": 0.24,
    "vec": 0.18,
    "consensus": 0.15,
    "title": 0.10,
    "len_fit": 0.05,
}

IDEAL_MIN = 150
IDEAL_MAX = 700


def _len_fit(length: int) -> float:
    if length <= 0:
        return 0.0
    if IDEAL_MIN <= length <= IDEAL_MAX:
        return 1.0
    if length < IDEAL_MIN:
        # 短块不是罪，但 40 字的块大概率答不上一个问题
        return max(0.35, length / IDEAL_MIN)
    return max(0.4, IDEAL_MAX / length)


def _cover(query_tokens: list[str], item_tokens: list[str], idf: dict[str, float] | None) -> float:
    """查询被覆盖的比例，按 IDF 加权。

    为什么不直接数个数：查询里的 2-gram 有一半是噪声——「为什」「么总」「是拖」
    这类跨词边界的组合不是任何真实词汇，但它们在计数时和「联调」「索引」同权。
    数个数会让 cover 永远停在 0.15 左右，六个特征里权重最高的那一维等于失效。

    按 IDF 加权之后，「联调」（全语料只出现在一篇里，idf 2.2）的命中
    抵得上十几个「为什」（idf 接近 0）。未知词给 1.0 作基准：它匹配不到任何块，
    但也说明不了这块不相关，不该被当成强负信号。
    """
    q = set(query_tokens)
    if not q:
        return 0.0
    d = set(item_tokens)
    weights = idf or {}
    total = sum(weights.get(t, 1.0) for t in q)
    if total <= 0:
        return 0.0
    got = sum(weights.get(t, 1.0) for t in q if t in d)
    return round(got / total, 4)


def features(
    query_tokens: list[str],
    item: dict,
    bm25_score: float,
    bm25_max: float,
    vec_score: float,
    route_count: int,
    route_total: int,
    idf: dict[str, float] | None = None,
) -> dict:
    q = set(query_tokens)
    cover = _cover(query_tokens, item.get("tokens") or [], idf)
    title_text = f"{item.get('title', '')} {item.get('heading', '')}"
    title_hit = 1.0 if (q & set(unique_tokens(title_text))) else 0.0
    return {
        "cover": cover,
        "bm25": round(min(1.0, bm25_score / bm25_max), 4) if bm25_max > 0 else 0.0,
        "vec": round(max(0.0, vec_score), 4),
        "consensus": round(route_count / route_total, 4) if route_total else 0.0,
        "title": title_hit,
        "len_fit": round(_len_fit(len(item.get("text") or "")), 4),
    }


def score_of(feat: dict) -> float:
    return round(sum(WEIGHTS[k] * feat.get(k, 0.0) for k in WEIGHTS), 4)


def rerank(
    query_tokens: list[str],
    candidates: list[dict],
    idf: dict[str, float] | None = None,
) -> list[dict]:
    """给每个候选补 `features` 与 `rerank_score`，按新分降序返回。

    `candidates` 每项需含：item、bm25、vec、route_count、route_total。
    """
    bm25_max = max((c["bm25"] for c in candidates), default=0.0)
    route_total = max((c["route_total"] for c in candidates), default=1)
    for c in candidates:
        feat = features(
            query_tokens,
            c["item"],
            c["bm25"],
            bm25_max,
            c["vec"],
            c["route_count"],
            route_total,
            idf=idf,
        )
        c["features"] = feat
        c["rerank_score"] = score_of(feat)
    out = sorted(candidates, key=lambda c: (-c["rerank_score"], c["item"]["chunk_id"]))
    for i, c in enumerate(out, start=1):
        c["final_rank"] = i
    return out


def llm_rerank(query: str, candidates: list[dict], top_n: int = 8) -> list[dict] | None:
    """让模型判断「哪几段真的能回答问题」。失败或返回不合法时返回 None，由调用方降级。

    只送标题 + 前 160 字：送全文会让 prompt 爆炸，而且模型看前两句就能判断
    这段是不是在讲这件事。排序结果只用于**重排已有候选**，不引入新块——
    模型不能凭空造出没检索到的内容。
    """
    if len(candidates) < 2:
        return None
    head = candidates[:top_n]
    lines = []
    for i, c in enumerate(head, start=1):
        it = c["item"]
        body = (it.get("text") or "").replace("\n", " ")[:160]
        lines.append(f"[{i}] {it.get('title', '')} / {it.get('heading', '')}：{body}")
    prompt = (
        "下面是从知识库里检索到的段落。请判断哪些段落真的能回答用户的问题，"
        "按相关度从高到低排序，只返回 JSON：{\"order\": [编号, ...]}。\n"
        "只排序，不要解释；不相关的段落可以排在最后，但必须全部列出。\n\n"
        f"用户问题：{query}\n\n段落：\n" + "\n".join(lines)
    )
    text = llm_chat([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=300, json_mode=True)
    if not text:
        return None
    data = extract_json(text) or {}
    order = data.get("order")
    if not isinstance(order, list):
        return None

    # 校验：编号必须是 1..len(head) 的整数，去重后必须覆盖全部候选。
    # 少一个就说明模型漏了块，直接用会导致结果列表里凭空少一段
    clean: list[int] = []
    for x in order:
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= len(head) and n not in clean:
            clean.append(n)
    if len(clean) != len(head):
        return None

    by_pos = {i: c for i, c in enumerate(head, start=1)}
    reordered = [by_pos[n] for n in clean] + candidates[top_n:]
    for i, c in enumerate(reordered, start=1):
        c["final_rank"] = i
        c["llm_ranked"] = True
    return reordered
