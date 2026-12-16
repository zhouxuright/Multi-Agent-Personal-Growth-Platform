"""RAG 全流程：改写 → 多路召回 → 融合 → 重排 → 上下文扩展 → 组装证据。

## 一个关键的结构选择

BM25 和向量**各自作为独立一路**进入 RRF，而不是「先把两者合并成一路再融合」。

后者看起来很自然（每路查询产出一个混合列表），但合并必须解决量纲：
BM25 是 0~20 的无界分，余弦是 0~1。任何合并方式（加权求和、min-max 归一化）
都要引入一个随查询漂移的系数。而让它们各自作为一路，RRF 只看排名，
两个召回器天然可比，而且「BM25 排第 1、向量排第 8」这种分歧信息被完整保留下来——
这恰恰是最有价值的信号：分歧往往意味着这个块只在字面上像，语义上并不像。

4 路查询 × 2 种召回 = 最多 8 路，融合后取候选重排。

## 上下文扩展为什么必要

块切小了检索才准，但答不全。命中「报错是 Redis 连接超时」这一块，
答案可能在上一块「原因是容器内 DNS 没配」。所以命中之后要把同文档、
同标题路径的相邻块拼回来，再交给模型。这是 small-to-big 的简化版：
检索用小单元，生成用大上下文。
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from ..agents import retrieval
from ..config import settings
from . import hybrid, index, rerank, vector
from .bm25 import tokenize
from .embedding import get_embedder

PER_ROUTE = 30
CAND_LIMIT = 24
PER_DOC_CAP = 2
MAX_CTX_CHARS = 900
SNIPPET_WIDTH = 180

KIND = "doc"
KIND_LABEL = "知识库"


def _context_of(item: dict, data: dict, max_chars: int = MAX_CTX_CHARS) -> str:
    """命中块 + 同文档、同标题路径的相邻块。"""
    parts = [item["text"]]
    total = len(item["text"])
    for step in (-1, 1):
        cur = item
        while total < max_chars:
            pos = data["by_pos"].get((cur["document_id"], cur["ordinal"] + step))
            if pos is None:
                break
            nxt = data["items"][pos]
            # 跨标题不扩展：不同小节讲的是不同的事，拼进来只会稀释答案
            if nxt["heading"] != item["heading"]:
                break
            if step == -1:
                parts.insert(0, nxt["text"])
            else:
                parts.append(nxt["text"])
            total += len(nxt["text"])
            cur = nxt
    return "\n".join(parts)


def _is_evidence(c: dict, semantic: bool) -> bool:
    """这一条配不配进提示词。

    纯靠向量命中的块要过更高的门槛，原因是**哈希向量的背景相似度不可靠**：
    任何两段中文都会共享大量 2-gram，余弦稳定落在 0.1~0.2 之间。
    实测「做事总往后拖」这个查询，MySQL 笔记和 FastAPI 笔记都以 vec=0.13
    混进了前 4 条——它们和这个问题毫无关系，只是因为「都用了中文」。

    所以判据是：**至少有一个字面信号**（字面覆盖 / BM25 / 标题命中），
    或者向量分高到不可能是背景噪声。接了真语义向量（BGE-M3）之后门槛要调高，
    因为语义向量的分数分布整体更高：实测无关中文笔记的 cosine 落在 0.50~0.54，
    0.5 拦不住；0.55 能把它们挡在引用区外，同时保留相关块（≥0.6）。
    """
    f = c.get("features") or {}
    if f.get("cover", 0) > 0 or f.get("bm25", 0) > 0 or f.get("title", 0) > 0:
        return True
    return f.get("vec", 0) >= (0.55 if semantic else 0.25)


def trace(db: Session, query: str, use_llm_rerank: bool = False, limit: int | None = None) -> dict:
    """跑一遍完整链路并保留每一步的中间结果。检索调试台用它。

    生产路径（`search`）和调试路径共用同一个 `trace`，保证「调试台看到的过程」
    就是「真实回答用的过程」——另写一套只用于展示的流程，迟早会和真实链路走偏。
    """
    top_k = int(limit or settings.RAG_TOP_K)
    data = index.corpus(db)
    empty = {
        "query": query,
        "routes": [],
        "recall": [],
        "fused": [],
        "reranked": [],
        "final": [],
        "stats": {"documents": len(data["meta"]), "chunks": len(data["items"]), "stale_chunks": data["stale"]},
        "embedder": {"provider": data["provider"], "model": data["model"], "dim": data["dim"]},
        "engine": "rule",
    }
    if not data["items"]:
        return empty

    rs = hybrid.routes(query)
    if not rs:
        return empty

    emb = get_embedder()
    # 一次批量编码所有路：OpenAI provider 下 4 路就是 4 次计费调用，必须合并
    qvecs = emb.encode([r["text"] for r in rs])

    route_hits: list[tuple[str, float, list[int]]] = []
    recall_rows: list[dict] = []
    bm25_best: dict[int, float] = {}
    vec_best: dict[int, float] = {}
    for r, qvec in zip(rs, qvecs):
        bm = data["bm25"].search(tokenize(r["text"]), limit=PER_ROUTE)
        vc = vector.search(data["vectors"], qvec, limit=PER_ROUTE)
        for idx, s in bm:
            bm25_best[idx] = max(bm25_best.get(idx, 0.0), s)
        for idx, s in vc:
            vec_best[idx] = max(vec_best.get(idx, 0.0), s)
        route_hits.append((f"bm25:{r['route']}", r["weight"], [i for i, _ in bm]))
        route_hits.append((f"vec:{r['route']}", r["weight"], [i for i, _ in vc]))
        recall_rows.append(
            {
                "route": r["route"],
                "weight": r["weight"],
                "text": r["text"],
                "bm25": [{"chunk_id": data["items"][i]["chunk_id"], "score": s} for i, s in bm[:5]],
                "vec": [{"chunk_id": data["items"][i]["chunk_id"], "score": s} for i, s in vc[:5]],
            }
        )

    fused = hybrid.fuse(route_hits)
    cands: list[dict] = []
    for f in fused[:CAND_LIMIT]:
        cands.append(
            {
                "item": data["items"][f["idx"]],
                "bm25": bm25_best.get(f["idx"], 0.0),
                "vec": vec_best.get(f["idx"], 0.0),
                "route_count": f["route_count"],
                "route_total": len(route_hits),
                "rrf": f["score"],
                "routes": f["routes"],
            }
        )

    # 重排用的查询 token：取原句，不用扩展后的——扩展词是我们自己加的，
    # 拿它算覆盖率等于自己给自己打分
    q_tokens = tokenize(rs[0]["text"])
    ranked = rerank.rerank(q_tokens, cands, idf=data["bm25"].idf)
    engine = "rule"
    if use_llm_rerank:
        got = rerank.llm_rerank(query, ranked)
        if got is not None:
            ranked = got
            engine = "llm"

    # 同文档限流：一份文档最多贡献 2 块。
    # 不限的话，长文档会靠块多把引用区占满，用户点开三条发现是同一篇
    semantic = data["provider"] != "hash"
    usable = [c for c in ranked if _is_evidence(c, semantic)]
    filtered = len(ranked) - len(usable)
    # 全被拦下来时**返回空**，不兜底留一条。
    # 一度想「至少给一条弱证据，别让模型说没有」，但那是错的：
    # 一条纯背景噪声（vec=0.13）被塞进提示词，模型会顺着它编出「相关记录」，
    # 比老实回答「知识库里没有相关内容」坏得多。检索不到就该说检索不到。

    picked: list[dict] = []
    per_doc: dict[int, int] = {}
    for c in usable:
        did = c["item"]["document_id"]
        if per_doc.get(did, 0) >= PER_DOC_CAP:
            continue
        picked.append(c)
        per_doc[did] = per_doc.get(did, 0) + 1
        if len(picked) >= top_k:
            break

    final: list[dict] = []
    for i, c in enumerate(picked, start=1):
        it = c["item"]
        ctx = _context_of(it, data)
        # 标题路径常以文档标题开头（`# 文档标题` 本身就是第一节），
        # 直接拼会变成「接口联调记录 · 接口联调记录」。把重复的首段剔掉
        segs = [s for s in it["heading"].split(" > ") if s and s != it["title"]]
        title = f"{it['title']} · {' > '.join(segs)}" if segs else it["title"]
        final.append(
            {
                "ref": i,
                "kind": KIND,
                "kind_label": KIND_LABEL,
                "id": it["document_id"],
                "chunk_id": it["chunk_id"],
                "title": title[:60],
                "snippet": retrieval.snippet(rs[0]["text"], ctx, width=SNIPPET_WIDTH),
                # 真正会进提示词的完整上下文。调试台要能看见它，
                # 忠实度评测也要拿它当依据——只给 180 字片段会把
                # 「命中块之后那句话」判成编造。
                "context": ctx,
                "score": c["rerank_score"],
                "link": f"?page=knowledge&id={it['document_id']}",
                "date": "",
                "heading": it["heading"],
                "ordinal": it["ordinal"],
                "features": c.get("features", {}),
                "rrf": c.get("rrf", 0.0),
                "route_count": c.get("route_count", 0),
            }
        )

    return {
        "query": query,
        "routes": [{"route": r["route"], "weight": r["weight"], "text": r["text"]} for r in rs],
        "recall": recall_rows,
        "fused": [
            {
                "chunk_id": data["items"][f["idx"]]["chunk_id"],
                "document_id": data["items"][f["idx"]]["document_id"],
                "rrf": f["score"],
                "routes": f["routes"],
            }
            for f in fused[:10]
        ],
        "reranked": [
            {
                "chunk_id": c["item"]["chunk_id"],
                "document_id": c["item"]["document_id"],
                "title": c["item"]["title"],
                "heading": c["item"]["heading"],
                "rrf": c.get("rrf", 0.0),
                "rerank_score": c.get("rerank_score", 0.0),
                "features": c.get("features", {}),
                "final_rank": c.get("final_rank", 0),
            }
            for c in ranked[:12]
        ],
        "final": final,
        "stats": {
            "documents": len(data["meta"]),
            "chunks": len(data["items"]),
            "stale_chunks": data["stale"],
            "candidates": len(cands),
            "filtered": filtered,
        },
        "embedder": {"provider": data["provider"], "model": data["model"], "dim": data["dim"]},
        "engine": engine,
    }


def search(db: Session, query: str, limit: int | None = None, use_llm_rerank: bool = False) -> list[dict]:
    """给对话用的入口：只返回最终证据，格式与结构化检索一致，可直接合并引用编号。"""
    if not (query or "").strip():
        return []
    return trace(db, query, use_llm_rerank=use_llm_rerank, limit=limit)["final"]
