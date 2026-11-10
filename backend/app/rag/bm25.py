"""BM25：词面召回的主干。

为什么 RAG 必须有 BM25，即使已经有向量：
向量擅长「意思接近」，但对**精确词**极不敏感——用户搜「DeepSeek」或某个报错码，
哈希向量会把整个词揉进 384 维里，和任何提到「模型」的段落都算出中等相似度。
BM25 恰好相反：词对上了分就高，没对上就是 0。两者互补，缺一个都会漏。

中文没有分词器时用字符 2-gram 当 term。这比单字好：单字（「的」「了」「是」）
在几乎每块里都出现，IDF 接近 0，除了拖慢速度没有作用；2-gram 至少带局部顺序，
「上海」和「海上」不会混为一谈。

实现是标准 BM25（Lucene 的 IDF 平滑版），三个参数都不能省：
- `k1=1.5` 控制词频饱和。不设上限的话，一段反复出现某个词的块会霸榜。
- `b=0.75` 控制长度归一。不归一，长块天然占优，短而准的块永远排不上来。
- IDF 用 `ln(1 + (N-df+0.5)/(df+0.5))`，保证非负——原始 BM25 的 IDF 在
  df > N/2 时会变负数，导致「包含这个词反而扣分」的荒谬结果。
"""
from __future__ import annotations

import math
import re
from collections import Counter

from .stopwords import STOP_BIGRAMS

WORD = re.compile(r"[a-zA-Z]+|\d+(?:\.\d+)?")
CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")

# 中文高频虚词：作为 2-gram 的一部分出现时几乎不携带信息，
# 但会撑大查询长度、稀释真实关键词的权重
STOP_CHARS = set("的了是在和与也就都而及或被把让给对从到为之其这那些个我你他她它")


def tokenize(text: str) -> list[str]:
    """切 term：英文/数字按词，中文按 2-gram。返回保留重复的列表（BM25 需要词频）。

    停用 bigram 直接剔除而不是降权，理由见 stopwords.py 顶部：
    小语料下虚词的 IDF 会虚高，留在 term 集合里就会把无关文档顶上来。
    """
    body = (text or "").lower()
    out: list[str] = WORD.findall(body)
    for run in CJK_RUN.findall(body):
        if len(run) == 1:
            if run not in STOP_CHARS:
                out.append(run)
            continue
        for i in range(len(run) - 1):
            gram = run[i : i + 2]
            if gram in STOP_BIGRAMS:
                continue
            if gram[0] in STOP_CHARS and gram[1] in STOP_CHARS:
                continue
            out.append(gram)
    return out


def unique_tokens(text: str) -> list[str]:
    return list(dict.fromkeys(tokenize(text)))


class BM25:
    """一次构建、多次查询的索引。语料变化后由 index 层负责重建。"""

    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.n = len(docs)
        self.tf = [Counter(d) for d in docs]
        self.dl = [len(d) for d in docs]
        self.avgdl = (sum(self.dl) / self.n) if self.n else 0.0
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        self.idf: dict[str, float] = {
            t: math.log(1 + (self.n - c + 0.5) / (c + 0.5)) for t, c in df.items()
        }

    def search(self, query_tokens: list[str], limit: int = 50) -> list[tuple[int, float]]:
        """返回 [(doc_index, score)]，按分数降序。"""
        if not self.n or not query_tokens:
            return []
        # 同一 term 在查询里重复出现不该重复计分（那是查询端的事，不是文档相关度）
        q = list(dict.fromkeys(query_tokens))
        scores: list[float] = [0.0] * self.n
        avg = self.avgdl or 1.0
        for term in q:
            idf = self.idf.get(term)
            if idf is None:
                continue
            for i in range(self.n):
                f = self.tf[i].get(term)
                if not f:
                    continue
                denom = f + self.k1 * (1 - self.b + self.b * self.dl[i] / avg)
                scores[i] += idf * f * (self.k1 + 1) / denom
        ranked = [(i, round(s, 4)) for i, s in enumerate(scores) if s > 0]
        ranked.sort(key=lambda x: -x[1])
        return ranked[:limit]
