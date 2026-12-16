"""向量化：把文本变成可比较的数字。

## 为什么默认不是「语义向量」

这个项目只有 DeepSeek 的 key，而 DeepSeek 没有 embeddings 接口。要在零依赖、
纯本地的条件下做出「向量入库 + 向量召回」，唯一诚实的方案是**特征哈希向量**：

- 把字符 n-gram 和词用确定性哈希映射到固定维度，带符号累加，再 L2 归一化。
- 它能捕捉的是**字面邻近**（「接口联调」和「联调接口」几乎同向），
  不是语义等价（「拖延」和「内耗」在向量空间里毫无关系）。

所以它必须和 BM25 混合使用，而且**不能假装它是语义检索**。真语义召回走
`OpenAIEmbedder`：只要配了 `EMBEDDING_BASE_URL` + `EMBEDDING_MODEL`，
任何 OpenAI 兼容的 /embeddings 服务（云端或本地 ollama）都能接上。
本项目的目标模型是智源 BGE-M3（1024 维，魔搭 ModelScope 有 OpenAI 兼容端点）。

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
import logging
import math
import re
import time

import httpx

from ..config import settings

logger = logging.getLogger("lifeos.rag.embedding")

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
    """OpenAI 兼容的 /embeddings 服务。真语义向量走这条路（如 BGE-M3）。

    三个必须处理的现实问题：

    1. **批量上限**：云厂商对单次 `input` 条数有限制（BGE-M3 类服务常见 16~32 条），
       整篇文档几十个块一次发过去会直接 400。这里按 `batch_size` 分批，逐批累加。
    2. **维度以模型返回为准**：配置里写错维度（比如沿用哈希向量的 384 而模型是 1024）
       不会报错，但会让库里每块都被判成「向量过期」、语义召回永远为空。
       所以首次拿到响应后以实际维度覆盖 `self.dim`。
    3. **临时故障要重试**：429/5xx/超时重试两次（退避 0.8s、1.6s），
       仍然失败就抛错——索引宁可不写，也不能写进半截向量。
    """

    provider = PROVIDER_OPENAI

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        dim: int = 0,
        timeout: float = 60.0,
        batch_size: int = 16,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.dim = int(dim or 0)
        self.timeout = timeout
        self.batch_size = max(1, int(batch_size or 16))

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        out: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            out.extend(self._batch(texts[start : start + self.batch_size]))
        return out

    def _batch(self, texts: list[str]) -> list[list[float]]:
        headers = {"Content-Type": "application/json"}
        # 本地 ollama 之类的服务不校验 key，允许留空；云端填了才带 Authorization
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                resp = httpx.post(
                    f"{self.base_url}/embeddings",
                    headers=headers,
                    json={"model": self.model, "input": texts},
                    timeout=self.timeout,
                )
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(0.8 * (attempt + 1))
                    continue
                resp.raise_for_status()
                data = resp.json()
                rows = data.get("data") or []
                # 按 index 排序：接口不保证返回顺序和输入一致，直接按返回顺序对齐会错位
                rows.sort(key=lambda r: r.get("index", 0))
                if len(rows) != len(texts):
                    raise RuntimeError(
                        f"embedding 返回条数不符：期望 {len(texts)}，实际 {len(rows)}"
                    )
                out: list[list[float]] = []
                for r in rows:
                    vec = [float(x) for x in (r.get("embedding") or [])]
                    norm = math.sqrt(sum(v * v for v in vec))
                    if norm <= 0:
                        raise RuntimeError("embedding 返回了零向量")
                    out.append([v / norm for v in vec])
                got_dim = len(out[0])
                if self.dim and got_dim != self.dim:
                    logger.warning(
                        "embedding 维度不一致：配置 %s，模型 %s 实际返回 %s，以实际为准",
                        self.dim, self.model, got_dim,
                    )
                self.dim = got_dim
                return out
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < 2:
                    time.sleep(0.8 * (attempt + 1))
        raise RuntimeError(f"embedding 调用失败（{self.model}）：{last_exc}")


def get_embedder() -> HashEmbedder | OpenAIEmbedder:
    """按配置选 provider。没配就老老实实用本地哈希，不假装有语义能力。"""
    base = (settings.EMBEDDING_BASE_URL or "").strip()
    key = (settings.EMBEDDING_API_KEY or "").strip()
    model = (settings.EMBEDDING_MODEL or "").strip()
    if base and model:
        return OpenAIEmbedder(
            base,
            key,
            model,
            dim=settings.EMBEDDING_DIM,
            timeout=settings.EMBEDDING_TIMEOUT,
            batch_size=settings.EMBEDDING_BATCH_SIZE,
        )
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
