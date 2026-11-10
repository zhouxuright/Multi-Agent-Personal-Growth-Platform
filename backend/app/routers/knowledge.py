"""知识库与 RAG 接口：文档导入、分块预览、检索调试、评测。

和 `/memories` 的分工：
- memories 存「一句话的事实」，由 Agent 自己写；
- documents 存「要长期查阅的长文」，由用户导入，需要分块和向量。

两者都进对话的引用区，但走不同的检索路径：记忆走字符覆盖率，
文档走「分块 → BM25 + 向量 → RRF → 重排」。
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Conversation, DocChunk, Document, Message, RagEvalCase
from ..rag import chunking, embedding, faithfulness
from ..rag import eval as rag_eval
from ..rag import index as rag_index
from ..rag import pipeline as rag_pipeline
from ..schemas import (
    ChunkOut,
    ChunkPreviewIn,
    DocumentBrief,
    DocumentCreate,
    DocumentOut,
    DocumentUpdate,
    Envelope,
    EvalCaseCreate,
    EvalCaseOut,
    EvalRunIn,
    FaithCheckIn,
    FaithCheckOut,
    FaithRecentItem,
    FaithRecentOut,
    KnowledgeStats,
    RagSearchIn,
    RagTraceOut,
    ReindexIn,
)
from .common import ok

router = APIRouter(prefix="/knowledge", tags=["knowledge"])

DOC_TYPES = ("note", "spec", "journal", "reference", "other")


@router.get("/stats", response_model=Envelope[KnowledgeStats])
def stats(db: Session = Depends(get_db)):
    """知识库概况：多少篇、多少块、有没有待重建的向量。"""
    return ok(KnowledgeStats(**rag_index.stats(db)))


@router.get("/embedder", response_model=Envelope[dict])
def embedder():
    """当前用的是什么向量。前端要明确显示，避免用户以为自己在用语义检索。"""
    return ok(embedding.describe())


@router.get("/documents", response_model=Envelope[list[DocumentBrief]])
def list_documents(
    q: str = Query(default="", description="按标题或内容模糊搜"),
    doc_type: str | None = Query(default=None),
    status: str = Query(default="active"),
    limit: int = Query(default=100, ge=1, le=300),
    db: Session = Depends(get_db),
):
    stmt = select(Document).order_by(Document.id.desc()).limit(limit)
    if doc_type in DOC_TYPES:
        stmt = stmt.where(Document.doc_type == doc_type)
    if status in ("active", "archived"):
        stmt = stmt.where(Document.status == status)
    if q.strip():
        kw = f"%{q.strip()}%"
        stmt = stmt.where(or_(Document.title.like(kw), Document.content.like(kw)))
    return ok([DocumentBrief.model_validate(d) for d in db.scalars(stmt).all()])


@router.post("/documents", response_model=Envelope[DocumentOut])
def create_document(body: DocumentCreate, db: Session = Depends(get_db)):
    """导入一篇文档：分块 → 分词 → 向量 → 入库。"""
    doc, created = rag_index.index_document(
        db,
        title=body.title,
        content=body.content,
        source=body.source,
        doc_type=body.doc_type if body.doc_type in DOC_TYPES else "note",
        tags=body.tags,
        chunk_size=body.chunk_size or None,
        chunk_overlap=None if body.chunk_overlap < 0 else body.chunk_overlap,
        strategy=body.strategy,
        allow_duplicate=body.allow_duplicate,
    )
    if doc is None:
        raise HTTPException(status_code=400, detail="内容为空或无法分块")
    msg = "已导入" if created else "内容相同，已存在（未重复导入）"
    return ok(DocumentOut.model_validate(doc), msg)


@router.get("/documents/{doc_id}", response_model=Envelope[DocumentOut])
def get_document(doc_id: int, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    return ok(DocumentOut.model_validate(doc))


@router.patch("/documents/{doc_id}", response_model=Envelope[DocumentOut])
def update_document(doc_id: int, body: DocumentUpdate, db: Session = Depends(get_db)):
    """改元信息，或者改正文（改正文会自动重建分块与向量）。"""
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    content_changed = body.content is not None and body.content.strip() != doc.content
    for field in ("title", "doc_type", "tags", "status"):
        val = getattr(body, field)
        if val is not None:
            setattr(doc, field, val)
    if content_changed:
        doc.content = body.content.strip()
        doc.char_count = len(doc.content)
        doc.content_hash = rag_index.content_hash(doc.content)
        db.commit()
        got = rag_index.reindex_document(db, doc_id)
        if got is None:
            raise HTTPException(status_code=400, detail="新内容无法分块")
        doc = got
    else:
        db.commit()
        db.refresh(doc)
    rag_index.invalidate()
    return ok(DocumentOut.model_validate(doc))


@router.delete("/documents/{doc_id}", response_model=Envelope[dict])
def delete_document(doc_id: int, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    # 显式删块：SQLAlchemy 的 cascade 依赖 ORM 层，直接 delete 语句会漏
    db.execute(delete(DocChunk).where(DocChunk.document_id == doc_id))
    db.delete(doc)
    db.commit()
    rag_index.invalidate()
    return ok({"deleted": doc_id})


@router.get("/documents/{doc_id}/chunks", response_model=Envelope[list[ChunkOut]])
def document_chunks(doc_id: int, db: Session = Depends(get_db)):
    """看这篇文档到底被切成了什么样。调分块参数前应该先看一眼。"""
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    rows = db.scalars(
        select(DocChunk).where(DocChunk.document_id == doc_id).order_by(DocChunk.ordinal)
    ).all()
    return ok([ChunkOut.model_validate(r) for r in rows])


@router.post("/preview-chunks", response_model=Envelope[dict])
def preview_chunks(body: ChunkPreviewIn):
    """不落库的试切。调参数时先看效果，别反复导入删除。"""
    pieces = chunking.chunk_text(
        body.content,
        size=body.chunk_size,
        overlap=body.chunk_overlap,
        strategy=body.strategy,
    )
    lengths = [len(p["text"]) for p in pieces]
    return ok(
        {
            "chunks": pieces,
            "count": len(pieces),
            "avg_chars": round(sum(lengths) / len(lengths), 1) if lengths else 0.0,
            "min_chars": min(lengths) if lengths else 0,
            "max_chars": max(lengths) if lengths else 0,
            "total_chars": sum(lengths),
        }
    )


@router.post("/search", response_model=Envelope[RagTraceOut])
def search(body: RagSearchIn, db: Session = Depends(get_db)):
    """检索调试台：返回每一路召回了什么、融合后怎么排、重排后又怎么变。

    生产路径和调试路径共用同一个 `trace`，保证「看到的」就是「真实用的」。
    """
    data = rag_pipeline.trace(db, body.query, use_llm_rerank=body.use_llm_rerank, limit=body.limit)
    return ok(RagTraceOut(**data))


@router.post("/reindex", response_model=Envelope[dict])
def reindex(body: ReindexIn, db: Session = Depends(get_db)):
    """重建索引。换 embedding 模型、改分块参数之后必须跑。"""
    if body.doc_id is not None:
        got = rag_index.reindex_document(
            db,
            body.doc_id,
            chunk_size=body.chunk_size or None,
            chunk_overlap=None if body.chunk_overlap < 0 else body.chunk_overlap,
            strategy=body.strategy,
        )
        if got is None:
            raise HTTPException(status_code=404, detail="文档不存在或无法分块")
        return ok({"reindexed": 1, "doc_id": got.id, "chunks": got.chunk_count})
    return ok(rag_index.reindex_all(db))


# ---------------- 评测 ----------------
@router.get("/eval/cases", response_model=Envelope[list[EvalCaseOut]])
def list_cases(db: Session = Depends(get_db)):
    rows = db.scalars(select(RagEvalCase).order_by(RagEvalCase.id.desc())).all()
    return ok([EvalCaseOut.model_validate(r) for r in rows])


@router.post("/eval/cases", response_model=Envelope[EvalCaseOut])
def create_case(body: EvalCaseCreate, db: Session = Depends(get_db)):
    ids = [int(x) for x in body.expect_ids if str(x).isdigit()]
    case = RagEvalCase(query=body.query.strip(), expect_ids=ids, note=body.note[:255])
    db.add(case)
    db.commit()
    db.refresh(case)
    return ok(EvalCaseOut.model_validate(case))


@router.delete("/eval/cases/{case_id}", response_model=Envelope[dict])
def delete_case(case_id: int, db: Session = Depends(get_db)):
    case = db.get(RagEvalCase, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="评测用例不存在")
    db.delete(case)
    db.commit()
    return ok({"deleted": case_id})


@router.post("/eval/run", response_model=Envelope[dict])
def run_eval(body: EvalRunIn, db: Session = Depends(get_db)):
    """跑一遍评测集，同时给出朴素 BM25 的基线做对比。

    没有基线就没有说服力：只报「recall 0.93」读者无从判断这是好还是差，
    和「单路 BM25 的 0.82」放在一起才知道多出来的那部分值不值得。
    """
    rows = db.scalars(select(RagEvalCase)).all()
    cases = [{"query": r.query, "expect_ids": list(r.expect_ids or [])} for r in rows]
    if not cases:
        return ok({"full": {}, "baseline": {}, "delta": {}, "details": [], "engine": "rule"}, "评测集为空")
    total = db.scalar(select(func.count(Document.id)).where(Document.status == "active"))
    result = rag_eval.evaluate(
        db,
        cases,
        k=body.k,
        use_llm_rerank=body.use_llm_rerank,
        with_baseline=body.with_baseline,
    )
    result["documents"] = int(total or 0)
    return ok(result)


# ---------------- 回答忠实度 ----------------
@router.post("/faithfulness", response_model=Envelope[FaithCheckOut])
def check_faithfulness(body: FaithCheckIn):
    """离线评一段回答：每句话到底有没有被它引用的证据支撑。

    和 `/eval/run` 分工：那边评「检索找得准不准」，这边评「回答答得实不实」。
    检索全中的情况下模型照样能编，两个指标必须分开看。
    """
    return ok(FaithCheckOut(**faithfulness.check(body.answer, body.citations)))


@router.get("/faithfulness/recent", response_model=Envelope[FaithRecentOut])
def recent_faithfulness(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """最近若干条带评分的回答。

    只查 `faith_score is not null`：老消息没有这个字段，混进来会把平均值拉成 0，
    看起来像「最近质量崩了」，实际只是没评。
    """
    rows = db.execute(
        select(Message, Conversation.agent_code)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Message.role == "assistant", Message.faith_score.is_not(None))
        .order_by(Message.id.desc())
        .limit(limit)
    ).all()

    items: list[FaithRecentItem] = []
    for msg, code in rows:
        detail = msg.faith_detail or {}
        items.append(
            FaithRecentItem(
                id=msg.id,
                conversation_id=msg.conversation_id,
                agent_code=code or "",
                snippet=(msg.content or "")[:160],
                score=msg.faith_score,
                verdict=detail.get("verdict", ""),
                unsupported=list(detail.get("unsupported") or [])[:3],
                created_at=msg.created_at,
            )
        )
    return ok(FaithRecentOut(summary=faithfulness.summarize([m.faith_detail or {} for m, _ in rows]), items=items))


# 注意声明顺序：`/faithfulness/recent` 必须在 `/faithfulness/{message_id}` 之前，
# 否则 `recent` 会被当成 message_id 去解析，直接 422。
@router.get("/faithfulness/{message_id}", response_model=Envelope[dict])
def faith_detail(message_id: int, db: Session = Depends(get_db)):
    """某条回答的逐句判定明细。存的是当时算出来的结果，不是重算——
    重算会掩盖「换了模型之后变差了」这个事实。"""
    msg = db.get(Message, message_id)
    if msg is None or msg.role != "assistant":
        raise HTTPException(status_code=404, detail="消息不存在")
    return ok(
        {
            "id": msg.id,
            "conversation_id": msg.conversation_id,
            "content": msg.content,
            "citations": msg.citations or [],
            "faith": msg.faith_detail,
            "score": msg.faith_score,
        }
    )
