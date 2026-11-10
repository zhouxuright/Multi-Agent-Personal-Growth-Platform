"""检索评测：recall@k / MRR / nDCG@k。

## 为什么必须有这个

RAG 的调参全是「无痛改坏」：调了块大小、换了融合权重、加了重排，
每次都觉得「好像更准了」。但感觉不可证伪——它永远说更好。

固定一组「问题 → 应该命中哪份文档」，每次改动跑一遍，指标掉了就是掉了。
这是把 RAG 从「玄学调参」变成「工程」的唯一办法。

## 三个指标各自回答什么

- **recall@k**：该找到的文档，有几个真的进了前 k。答不全的主因就在这——
  文档根本没被召回，后面的重排和生成再强也救不回来。
- **MRR**：第一个正确结果排第几。用户/模型通常只看第一条，
  排第 3 和第 1 的差别比「多召回一条」大得多。
- **nDCG@k**：考虑排序位置和多个相关文档的增益。expect_ids 按重要性排列，
  第一个是「最该被召回」的，排前面的权重更高。

## baseline 是什么

`baseline` 是「最朴素的单路词面检索」：原句 → BM25 → 取前 k，不分块融合、
不多路、不重排。拿完整链路和它对比，才知道这一堆机制到底有没有用。
如果完整链路打不过 baseline，说明复杂化没有收益，应该老实退回去。
"""
from __future__ import annotations

import math

from sqlalchemy.orm import Session

from . import index, pipeline
from .bm25 import tokenize


def _dedup(seq: list[int]) -> list[int]:
    """按文档去重，保留首次出现的位置。

    同一份文档可能返回多个块（不同小节），这在检索里是对的，
    但评测是**文档级**的：把同一文档的 gain 加两次会让 DCG 超过 IDCG，
    算出一个大于 1 的 nDCG——指标自己先失真的话，后面所有对比都没有意义。
    """
    seen: set[int] = set()
    out: list[int] = []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _metrics(retrieved: list[int], expect: list[int], k: int) -> dict:
    top = _dedup(retrieved)[:k]
    expect_set = set(expect)
    hits = [i for i, d in enumerate(top) if d in expect_set]
    recall = len(set(top) & expect_set) / len(expect_set) if expect_set else 0.0
    mrr = 1.0 / (hits[0] + 1) if hits else 0.0

    gains = {d: len(expect) - i for i, d in enumerate(expect)}
    dcg = sum(gains.get(d, 0) / math.log2(i + 2) for i, d in enumerate(top))
    ideal = sorted(gains.values(), reverse=True)[:k]
    idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal))
    ndcg = dcg / idcg if idcg > 0 else 0.0
    return {
        "recall": round(recall, 4),
        "mrr": round(mrr, 4),
        # 去重 + 截断后 DCG 不可能超过 IDCG，夹一下是防御性的：
        # 万一以后改了打分方式引入负数 gain，指标也不会静默越界
        "ndcg": round(min(1.0, ndcg), 4),
        "hit": 1.0 if hits else 0.0,
    }


def _baseline(db: Session, query: str, k: int) -> list[int]:
    """最朴素的单路 BM25，用来证明完整链路确实更好（或确实没用）。"""
    data = index.corpus(db)
    if not data["items"]:
        return []
    hits = data["bm25"].search(tokenize(query), limit=k)
    return [data["items"][i]["document_id"] for i, _ in hits]


def _avg(rows: list[dict], key: str) -> float:
    if not rows:
        return 0.0
    return round(sum(r[key] for r in rows) / len(rows), 4)


def evaluate(
    db: Session,
    cases: list[dict],
    k: int = 5,
    use_llm_rerank: bool = False,
    with_baseline: bool = True,
) -> dict:
    """对每条 case 跑完整链路，聚合指标。

    `cases` 每项：{query, expect_ids: [document_id, ...]}，expect_ids 按重要性降序。
    """
    full_rows: list[dict] = []
    base_rows: list[dict] = []
    details: list[dict] = []

    for c in cases:
        q = (c.get("query") or "").strip()
        expect = [int(x) for x in (c.get("expect_ids") or [])]
        if not q or not expect:
            continue
        hits = pipeline.search(db, q, limit=k, use_llm_rerank=use_llm_rerank)
        got = [h["id"] for h in hits]
        m = _metrics(got, expect, k)
        full_rows.append(m)
        detail = {"query": q, "expect": expect, "got": got, **m}
        if with_baseline:
            b = _metrics(_baseline(db, q, k), expect, k)
            base_rows.append(b)
            detail["baseline"] = b
        details.append(detail)

    summary = {
        "recall": _avg(full_rows, "recall"),
        "mrr": _avg(full_rows, "mrr"),
        "ndcg": _avg(full_rows, "ndcg"),
        "hit": _avg(full_rows, "hit"),
        "cases": len(full_rows),
        "k": k,
    }
    out: dict = {"full": summary, "details": details, "engine": "llm" if use_llm_rerank else "rule"}
    if with_baseline:
        base = {
            "recall": _avg(base_rows, "recall"),
            "mrr": _avg(base_rows, "mrr"),
            "ndcg": _avg(base_rows, "ndcg"),
            "hit": _avg(base_rows, "hit"),
            "cases": len(base_rows),
            "k": k,
        }
        out["baseline"] = base
        out["delta"] = {
            key: round(summary[key] - base[key], 4) for key in ("recall", "mrr", "ndcg", "hit")
        }
    return out
