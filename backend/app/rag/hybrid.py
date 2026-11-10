"""多路召回：同一个问题，用几种不同的方式去问语料。

单路检索的问题不是「不准」，是**不稳**：换个说法结果就变了。
用户问「接口联调卡在哪」，BM25 能命中「联调」，但如果他写「前后端对接为什么老出问题」，
字面一个词都不重合，向量（哈希向量尤其）也救不回来。

多路的意义是**互补失败模式**：
- `origin` 原句：最贴近用户真实意图，权重最高；
- `keyword` 关键词：剥掉「为什么」「怎么办」这类虚词后，剩下的名词才是检索信号；
- `synonym` 同义扩展：把「拖延」扩成「内耗 纠结 焦虑」，救字面零重合的情况；
- `split` 子句拆分：用户常在一句话里问两件事，整句去检索会被平均掉。

四路各自排序，再用 RRF 融合。

## 为什么是 RRF 而不是加权求和

BM25 的分数是 0~20 的无界值，余弦是 0~1，量纲完全不同。直接加权必须先归一化，
而归一化系数依赖**当次查询的分数分布**——同一个块，换个问法分数就变了，
权重等于在跟着查询漂移，调出来的参数换个问题就失效。

RRF 只看排名：`score = Σ w / (k + rank)`。它天然免疫量纲，不需要调归一化，
也不怕某一路突然给出一个巨大分数。k=60 是原论文的经验值，作用是压平头部差异，
让「第 1 名和第 2 名」的差距不至于碾压「出现在多路里」这个更强的信号。
"""
from __future__ import annotations

import re

from ..agents import retrieval
from .bm25 import tokenize

RRF_K = 60

# 子句拆分符。问号、逗号、分号，以及口语里的并列连接词
CLAUSE_SPLIT = re.compile(r"[？?。！!；;，,]|(?:并且|而且|还有|顺便|另外|同时)")
MIN_CLAUSE = 4
MAX_CLAUSES = 3


def _core_keywords(text: str) -> str:
    """剥掉虚词，只留承载检索信号的词。

    中文没有分词器，这里用「2-gram 里至少有一个不是停用字」来近似筛词，
    再按出现顺序拼回去。目的是让 BM25 的查询变短——查询越长，
    每个 term 的 IDF 权重被摊得越薄，真正的关键词反而压不住噪声。
    """
    cleaned = retrieval.clean_query(text)
    if not cleaned:
        return ""
    toks = tokenize(cleaned)
    if not toks:
        return ""
    # 按原顺序去重，保留前 12 个：再多就不是「关键词」而是「原句」了
    seen: list[str] = []
    for t in toks:
        if t not in seen:
            seen.append(t)
    return " ".join(seen[:12])


def _split_clauses(text: str) -> list[str]:
    parts = [p.strip() for p in CLAUSE_SPLIT.split(text or "") if p and p.strip()]
    return [p for p in parts if len(p) >= MIN_CLAUSE][:MAX_CLAUSES]


def routes(query: str) -> list[dict]:
    """生成多路查询。返回 [{route, weight, text}]，route 名用于调试台展示。"""
    origin = retrieval.clean_query(query)
    if not origin:
        return []

    out: list[dict] = [{"route": "origin", "weight": 1.0, "text": origin}]

    kw = _core_keywords(query)
    if kw and kw != origin:
        out.append({"route": "keyword", "weight": 0.9, "text": kw})

    expanded: list[str] = []
    for word, syns in retrieval.SYNONYMS.items():
        if word in origin:
            expanded.extend(syns)
    if expanded:
        # 同义扩展权重低于原句：它是推测的相关，不能和「用户原话」等价
        out.append({"route": "synonym", "weight": 0.75, "text": f"{origin} {' '.join(expanded)}"})

    clauses = _split_clauses(origin)
    if len(clauses) > 1:
        for i, c in enumerate(clauses):
            out.append({"route": f"split{i + 1}", "weight": 0.7, "text": c})

    return out


def fuse(route_hits: list[tuple[str, float, list[int]]], k: int = RRF_K) -> list[dict]:
    """RRF 融合。输入 [(route, weight, [chunk_idx 按排名])]，输出按融合分降序的候选。

    返回每项都带 `routes` 明细（哪几路召回了它、各自第几名），
    这是调试台最有用的信息：一个块只被 synonym 一路召回到第 9 名，
    和它被三路都排进前 3，可信度完全不同。
    """
    acc: dict[int, float] = {}
    detail: dict[int, dict[str, int]] = {}
    for route, weight, ranked in route_hits:
        for rank, idx in enumerate(ranked, start=1):
            acc[idx] = acc.get(idx, 0.0) + weight / (k + rank)
            detail.setdefault(idx, {})[route] = rank

    out = [
        {"idx": idx, "score": round(score, 6), "routes": detail[idx], "route_count": len(detail[idx])}
        for idx, score in acc.items()
    ]
    # 同分时「被更多路召回」的排前面：多路共识比单路高分更可靠
    out.sort(key=lambda x: (-x["score"], -x["route_count"], x["idx"]))
    return out
