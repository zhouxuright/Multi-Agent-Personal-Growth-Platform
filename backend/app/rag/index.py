"""索引构建与语料缓存。

## 为什么要有进程内缓存

检索一次要算两件事：BM25（需要全语料的 df 和平均长度）和向量（需要全部向量）。
这两样都只跟语料有关，跟查询无关。每次对话都从 MySQL 拉几千行、重新分词、
重新建索引，等于把 O(语料) 的成本摊到每次提问上——本地单机看着还行，
一旦语料过万就明显卡。

所以索引常驻内存，用「语料指纹」判断失效。

## 指纹为什么是三元组

`(块数, 最大块 id, 文档最新更新时间)` 三个一起看：
- 只数块数 → 删一块加一块，数量没变但内容全变了，缓存会一直返回旧索引；
- 只比最大 id → 改文字不新增行，id 不变，同样失效不了；
- 加上文档的 `updated_at` → 任何重建都会刷新它，兜住前两种漏网情况。

宁可多失效一次（重建几百毫秒），也不能拿旧索引答新问题。

## 向量元信息为什么必须存

换了 embedding provider 或维度之后，旧向量和新向量在同一个空间里算余弦，
结果是**看起来很正常、实际毫无意义**的相似度。这种错不会报错，只会让检索
悄悄变差。所以每块都记 provider/model/dim，不匹配的一律不进向量召回，
并把数量报给前端提示「需要重建索引」。
"""
from __future__ import annotations

import hashlib
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import DocChunk, Document
from ..tenancy import current_user_id
from . import chunking
from .bm25 import BM25, tokenize
from .embedding import get_embedder
from .vector import to_sparse

# 按用户分桶。不同用户看到的是不同语料，共用一份缓存会互相覆盖——
# 两人交替提问时，每次都要重建索引（几百毫秒），等于永远在重建。
# 更糟的是如果指纹恰好撞上，A 的索引会被 B 的查询命中，直接泄露文档内容。
_CACHE: dict[int | None, dict] = {}
# 超过这个数量就整体清空。这里存的是几百 KB 到几 MB 的索引，
# 与其写 LRU，不如直接丢——重建成本远低于内存泄漏的排查成本。
_CACHE_LIMIT = 8


def content_hash(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()


def _corpus_key(db: Session) -> tuple:
    # uid 必须进指纹。即使已经按桶存了，指纹里带上它也能兜住
    # 「同一个桶被两个身份先后复用」这种异常（比如上下文没复位干净）。
    row = db.execute(select(func.count(DocChunk.id), func.max(DocChunk.id))).one()
    updated = db.scalar(select(func.max(Document.updated_at)))
    return (
        current_user_id(),
        int(row[0] or 0),
        int(row[1] or 0),
        updated.isoformat() if updated else "",
    )


def invalidate() -> None:
    """清空所有用户的索引缓存。跨进程改了库（比如脚本直接写数据）时用。"""
    _CACHE.clear()


def _build(db: Session) -> dict:
    """从库里重建索引。只在缓存失效时调用。"""
    emb = get_embedder()
    rows = db.scalars(select(DocChunk).order_by(DocChunk.document_id, DocChunk.ordinal)).all()
    docs = db.scalars(select(Document)).all()
    meta = {
        d.id: {"title": d.title, "doc_type": d.doc_type, "tags": d.tags, "status": d.status}
        for d in docs
    }

    items: list[dict] = []
    vectors: list[list[float] | None] = []
    stale = 0
    for r in rows:
        # 文档被归档后，它的块不该再被检索到
        info = meta.get(r.document_id)
        if info is None or info["status"] != "active":
            continue
        toks = list(r.tokens or []) or tokenize(f"{r.heading or ''} {r.text}")
        vec = r.embedding
        # `emb.dim == 0` 表示 provider 没声明维度（比如接 OpenAI 兼容服务时没填
        # EMBEDDING_DIM）。这时候不能拿 0 去比，否则所有块都会被判成「向量过期」，
        # 界面上永远是「N 块待重建」，而重建多少次都没用。
        dim_ok = (not emb.dim) or (int(r.vec_dim or 0) == int(emb.dim))
        ok = (
            vec
            and r.vec_provider == emb.provider
            and r.vec_model == emb.model
            and dim_ok
        )
        if not ok:
            stale += 1
        items.append(
            {
                "chunk_id": r.id,
                "document_id": r.document_id,
                "ordinal": r.ordinal,
                "text": r.text,
                "heading": r.heading or "",
                "char_start": r.char_start,
                "char_end": r.char_end,
                "tokens": toks,
                "title": info["title"],
                "doc_type": info["doc_type"],
                "tags": info["tags"],
            }
        )
        vectors.append(to_sparse([float(x) for x in vec]) if ok else None)

    # 相邻块定位表：命中一个块之后要能 O(1) 找到它的邻居，做上下文扩展
    by_pos = {(it["document_id"], it["ordinal"]): i for i, it in enumerate(items)}

    return {
        "items": items,
        "vectors": vectors,
        "by_pos": by_pos,
        "bm25": BM25([it["tokens"] for it in items]),
        "meta": meta,
        "stale": stale,
        "provider": emb.provider,
        "model": emb.model,
        "dim": emb.dim,
    }


def corpus(db: Session) -> dict:
    uid = current_user_id()
    key = _corpus_key(db)
    slot = _CACHE.get(uid)
    if slot is None or slot["key"] != key:
        if len(_CACHE) >= _CACHE_LIMIT:
            _CACHE.clear()
        slot = {"key": key, "data": _build(db)}
        _CACHE[uid] = slot
    return slot["data"]


def _write_chunks(db: Session, doc: Document, chunks: list[dict]) -> None:
    """把切好的块写库，含分词与向量。调用方负责先删旧块。"""
    emb = get_embedder()
    texts = [c["text"] for c in chunks]
    vectors = emb.encode(texts) if texts else []
    for c, vec in zip(chunks, vectors):
        db.add(
            DocChunk(
                document_id=doc.id,
                ordinal=c["ordinal"],
                text=c["text"],
                heading=c["heading"][:255],
                char_start=c["char_start"],
                char_end=c["char_end"],
                # 分词要带上标题路径。标题是这块的「主题声明」，
                # 正文为了行文通顺经常用代词和简称——「## 跨域问题」下面写的是
                # 「浏览器直接报 CORS 错误」，用户搜「跨域」时正文一个词都对不上，
                # 只有把标题并进索引才能命中。实测漏掉这一步会让
                # 「跨域报错怎么办」在整库零召回。
                tokens=tokenize(f"{c['heading']} {c['text']}"),
                embedding=vec,
                vec_provider=emb.provider,
                vec_model=emb.model,
                vec_dim=len(vec),
            )
        )
    doc.chunk_count = len(chunks)


def index_document(
    db: Session,
    title: str,
    content: str,
    source: str = "manual",
    doc_type: str = "note",
    tags: str = "",
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    strategy: str = "structure",
    allow_duplicate: bool = False,
) -> tuple[Document | None, bool]:
    """导入或重建一份文档。返回 (文档, 是否新建)。

    内容完全相同（content_hash 一致）时默认直接返回已有文档，不重复入库：
    知识库里三份一样的笔记会让检索结果看起来「多条证据指向同一件事」，
    实际只有一条信息，还会挤掉别的来源。
    """
    body = (content or "").strip()
    if not body:
        return None, False
    digest = content_hash(body)
    if not allow_duplicate:
        existing = db.scalar(
            select(Document).where(Document.content_hash == digest, Document.status == "active").limit(1)
        )
        if existing is not None:
            return existing, False

    size = int(chunk_size or settings.RAG_CHUNK_SIZE)
    overlap = int(chunk_overlap if chunk_overlap is not None else settings.RAG_CHUNK_OVERLAP)
    pieces = chunking.chunk_text(body, size=size, overlap=overlap, strategy=strategy)
    if not pieces:
        return None, False

    doc = Document(
        title=(title or body[:24]).strip()[:160],
        content=body,
        source=source,
        doc_type=doc_type,
        tags=tags[:255],
        char_count=len(body),
        content_hash=digest,
        chunk_count=len(pieces),
    )
    db.add(doc)
    db.flush()
    _write_chunks(db, doc, pieces)
    db.commit()
    db.refresh(doc)
    invalidate()
    return doc, True


def reindex_document(
    db: Session,
    doc_id: int,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    strategy: str = "structure",
) -> Document | None:
    """用新参数重新切一份已存在的文档。调分块参数后必须走这里。"""
    doc = db.get(Document, doc_id)
    if doc is None:
        return None
    size = int(chunk_size or settings.RAG_CHUNK_SIZE)
    overlap = int(chunk_overlap if chunk_overlap is not None else settings.RAG_CHUNK_OVERLAP)
    pieces = chunking.chunk_text(doc.content, size=size, overlap=overlap, strategy=strategy)
    if not pieces:
        return None
    db.execute(delete(DocChunk).where(DocChunk.document_id == doc.id))
    db.flush()
    _write_chunks(db, doc, pieces)
    doc.updated_at = datetime.now()
    db.commit()
    db.refresh(doc)
    invalidate()
    return doc


def reindex_all(db: Session) -> dict:
    """全量重建。换 embedding 模型后必须跑一次，否则旧向量全部作废。"""
    docs = db.scalars(select(Document)).all()
    ok, failed = 0, 0
    for d in docs:
        got = reindex_document(db, d.id)
        if got is None:
            failed += 1
        else:
            ok += 1
    return {"total": len(docs), "ok": ok, "failed": failed, "embedder": _embedder_brief()}


def _embedder_brief() -> dict:
    emb = get_embedder()
    return {"provider": emb.provider, "model": emb.model, "dim": emb.dim}


def stats(db: Session) -> dict:
    """知识库概况。检索调试台顶部要显示「多少块、有没有待重建的」。"""
    data = corpus(db)
    docs = db.scalars(select(Document).where(Document.status == "active")).all()
    by_type: dict[str, int] = {}
    for d in docs:
        by_type[d.doc_type] = by_type.get(d.doc_type, 0) + 1
    return {
        "documents": len(docs),
        "chunks": len(data["items"]),
        "stale_chunks": data["stale"],
        "chars": sum(d.char_count for d in docs),
        "by_type": by_type,
        "embedder": _embedder_brief(),
        "avg_chunk_chars": round(
            sum(len(it["text"]) for it in data["items"]) / len(data["items"]), 1
        )
        if data["items"]
        else 0.0,
    }
