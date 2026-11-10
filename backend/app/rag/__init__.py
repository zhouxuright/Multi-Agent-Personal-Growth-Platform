"""RAG 全流程包。

分层（下层不依赖上层）：
    chunking   分块：结构感知 + 句子边界 + 重叠 + 标题路径
    embedding  向量化：本地哈希 / OpenAI 兼容
    bm25       词面召回
    vector     向量召回
    index      入库与语料缓存
    hybrid     多路改写 + RRF 融合
    rerank     特征级重排 / LLM 重排
    pipeline   全流程编排（trace / search）
    eval       recall@k / MRR / nDCG@k
"""
from __future__ import annotations

from . import chunking, embedding, hybrid, index, pipeline, rerank, vector
from . import eval as rag_eval

__all__ = ["chunking", "embedding", "hybrid", "index", "pipeline", "rag_eval", "rerank", "vector"]
