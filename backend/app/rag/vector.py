"""向量召回：暴力扫描 + 稀疏点积。

为什么不上 ANN 索引（faiss / hnswlib）：
个人知识库的规模是几百到几千块，暴力扫描一次几十毫秒，装 ANN 库只是多一个
编译依赖和一堆版本兼容问题，换不来可感知的收益。等语料过十万块再考虑——
那时候瓶颈也不在算法，在「你有没有那么多值得检索的文档」。

## 稀疏点积为什么值得做

本地哈希向量是**稀疏**的：一段 200 字的文本大约产生 150 个特征，
384 维里真正非零的只有一百多个。稠密循环要跑满 384 次乘法，
稀疏只遍历非零项，快一倍以上。而且两个向量都归一化过，点积就是余弦，
不用再算模长——这是前面 encode 阶段做 L2 归一化的直接回报。
"""
from __future__ import annotations

import math


def to_sparse(vec: list[float] | None) -> dict[int, float]:
    if not vec:
        return {}
    return {i: float(v) for i, v in enumerate(vec) if v}


def cosine(a: list[float], b: list[float]) -> float:
    """通用余弦，给「没做归一化的向量」兜底用。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (na * nb)


def dot_sparse(q: dict[int, float], d: dict[int, float]) -> float:
    """两个已归一化稀疏向量的点积（= 余弦）。遍历较短的那个。"""
    if not q or not d:
        return 0.0
    if len(q) > len(d):
        q, d = d, q
    return sum(v * d.get(i, 0.0) for i, v in q.items())


def search(
    sparse_vectors: list[dict[int, float] | None],
    query: list[float],
    limit: int = 50,
    min_score: float = 0.05,
) -> list[tuple[int, float]]:
    """返回 [(chunk_idx, cosine)]，降序。

    `min_score` 不是可有可无的：哈希向量对任何中文文本都会给出 0.1~0.3 的
    背景相似度（共享的 2-gram 太多），不设下限的话，向量这一路会把
    一堆毫不相关的块以「看起来中等相关」的分数送进融合，污染候选集。
    """
    q = to_sparse(query)
    if not q:
        return []
    out: list[tuple[int, float]] = []
    for idx, vec in enumerate(sparse_vectors):
        if not vec:
            continue
        s = dot_sparse(q, vec)
        if s >= min_score:
            out.append((idx, round(s, 4)))
    out.sort(key=lambda x: -x[1])
    return out[:limit]
