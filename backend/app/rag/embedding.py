"""向量化：把文本变成可比较的数字。

## 为什么默认不是「语义向量」

这个项目只有 DeepSeek 的 key，而 DeepSeek 没有 embeddings 接口。要在零依赖、
纯本地的条件下做出「向量入库 + 向量召回」，唯一诚实的方案是**特征哈希向量**：

- 把字符 n-gram 和词用确定性哈希映射到固定维度，带符号累加，再 L2 归一化。
- 它能捕捉的是**字面邻近**（「接口联调」和「联调接口」几乎同向），
  不是语义等价（「拖延」和「内耗」在向量空间里毫无关系）。

所以它必须和 BM25 混合使用，而且**不能假装它是语义检索**。真语义召回走
`OpenAIEmbedder`：只要配了 `EMBEDDING_BASE_URL` + `EMBEDDING_API_KEY`，
任何 OpenAI 兼容的 /embeddings 服务（云端或本地 ollama）都能接上。

## 两个必须踩对的细节

1. **不能用内置 `hash()`**。Python 对 str 的 hash 带随机盐（PYTHONHASHSEED），
   进程重启后同一段文本算出完全不同的向量——库里的向量全部作废，而且症状是
   「检索结果时好时坏」，极难排查。必须用 hashlib 的确定性摘要。
2. **换模型必须重建索引**。不同 provider / 维度的向量混在一起算余弦是没有意义的，
   所以每个块都记 `vec_provider` / `vec_model` / `vec_dim`，检索时只认同当前配置的，
   不一致的块直接跳过（并提示重建），而不是算出一个漂亮但错误的相似度。
"""
from __future__ import annotations

import hashlib
import math
import re

import httpx

from ..config import settings

DEFAULT_DIM = 384

WORD = re.compile(r"[a-zA-Z]+|\d+")
CJK = re.compile(r"[\u4e00-\u9fff]")

PROVIDER_HASH = "hash"
PROVIDER_OPENAI = "openai"


def _digest(token: str) -> int:
    """确定性哈希。用 md5 前 8 字节，跨进程、跨机器稳定。"""
    return int.from_bytes(hashlib.md5(token.encode("utf-8")).digest()[:8], "big")


def features(text: str) -> list[str]:
    """抽特征：英文/数字按词，中文按字符 2-gram + 单字。

    中文不加单字会漏掉「累」这种一字词；不加 2-gram 则完全没有局部顺序信息，
    「上海」和「海上」会变成同一个东西。
    """
    body = (text or "").lower()
    out: list[str] = list(WORD.findall(body))
    han = CJK.findall(body)
    out.extend(han)
    for i in range(len(han) - 1):
        out.append(han[i] + han[i + 1])
    return out


class HashEmbedder:
    """本地特征哈希向量。确定性、零依赖、无需联网。"""

    provider = PROVIDER_HASH

    def __init__(self, dim: int = DEFAULT_DIM) -> None:
        self.dim = max(64, int(dim))
        self.model = f"hash-{self.dim}"

    def encode(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for tok in features(text):
            h = _digest(tok)
            idx = h % self.dim
            # 带符号哈希：碰撞时一半相互抵消而不是全部叠加，
            # 避免高频字把某些维度无脑顶高，让所有文本都长得像
            vec[idx] += 1.0 if (h >> 8) & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec))
        if norm <= 0:
            return vec
        return [round(v / norm, 6) for v in vec]


class OpenAIEmbedder:
    """OpenAI 兼容的 /embeddings 服务。真语义向量走这条路。"""

    provider = PROVIDER_OPENAI

    def __init__(self, base_url: str, api_key: str, model: str, dim: int = 0, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.dim = int(dim or 0)
        self.timeout = timeout

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        resp = httpx.post(
            f"{self.base_url}/embeddings",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json={"model": self.model, "input": texts},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        rows = resp.json().get("data") or []
        # 按 index 排序：接口不保证返回顺序和输入一致，直接按返回顺序对齐会错位
        rows.sort(key=lambda r: r.get("index", 0))
        out: list[list[float]] = []
        for r in rows:
            vec = [float(x) for x in (r.get("embedding") or [])]
            norm = math.sqrt(sum(v * v for v in vec))
            out.append([v / norm for v in vec] if norm > 0 else vec)
        if out and not self.dim:
            self.dim = len(out[0])
        return out


def get_embedder() -> HashEmbedder | OpenAIEmbedder:
    """按配置选 provider。没配 API 就老老实实用本地哈希，不假装有语义能力。"""
    base = (settings.EMBEDDING_BASE_URL or "").strip()
    key = (settings.EMBEDDING_API_KEY or "").strip()
    model = (settings.EMBEDDING_MODEL or "").strip()
    if base and key and model:
        return OpenAIEmbedder(base, key, model, dim=settings.EMBEDDING_DIM)
    return HashEmbedder(dim=settings.EMBEDDING_DIM or DEFAULT_DIM)


def describe() -> dict:
    """给前端展示「现在用的是哪种向量」，避免用户以为自己在用语义检索。"""
    emb = get_embedder()
    semantic = isinstance(emb, OpenAIEmbedder)
    dim = int(emb.dim or 0)
    if not semantic:
        note = "本地特征哈希向量：只捕捉字面邻近，语义等价（拖延/内耗）需要接 embeddings 接口"
    elif dim:
        note = f"语义向量（{emb.model}，{dim} 维）"
    else:
        # 接第三方 embeddings 时维度往往不写死，由模型决定。
        # 这时候显示「0 维」会让人以为配置错了
        note = f"语义向量（{emb.model}）：维度由模型决定，首次建索引后确定"
    return {
        "provider": emb.provider,
        "model": emb.model,
        "dim": dim,
        "semantic": semantic,
        "note": note,
    }
