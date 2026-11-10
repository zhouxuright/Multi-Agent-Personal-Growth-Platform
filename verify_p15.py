"""P15 验证：RAG 全流程（分块 → 向量 → 混合检索 → 多路召回 → 重排 → 评测）。

覆盖：
  A1. 空内容被拒
  A2. 短文本切成 1 块
  A3. 长文本多块，且每块不超过设定长度
  A4. 相邻块存在重叠（防止答案被切在边界）
  A5. Markdown 标题进入标题路径
  A6. 3000 字无标点不死循环
  A7. fixed 策略按字符窗口切
  A8. char_start/char_end 精确指回原文（前端高亮的依据）

  B1. 导入成功且落库块数正确
  B2. 同内容重复导入被拦住（返回已有文档）
  B3. allow_duplicate 可以强制再导入一份
  B4. 列表 / 详情 / 分块列表一致
  B5. 改标题不影响分块
  B6. 改正文自动重建分块
  B7. 删除后详情 404

  C1. 检索命中正确文档
  C2. 生成多路查询（>= 2 路）
  C3. 同义词路在口语查询上生效
  C4. RRF 融合分 > 0 且带命中明细
  C5. 重排给出六维特征
  C6. 最终证据 ref 从 1 连续
  C7. 完全无关的查询返回空（不硬凑证据）
  C8. 纯向量噪声被门槛过滤
  C9. limit 生效
  C10. stats 字段齐全

  D1. 评测用例增删查
  D2. 跑评测返回 full / baseline / delta
  D3. nDCG 不超过 1（去重后 DCG 不会超过 IDCG）
  D4. 完整链路不差于基线

  E1. 对话把知识库文档作为引用返回
  E2. 引用编号连续且 kind 正确

  F1. 单文档重建索引
  F2. 全量重建不报错
  F3. 重建后 stale_chunks 归零
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
DOC_IDS: list[int] = []
CASE_IDS: list[int] = []

STAMP = datetime.now().strftime("%H%M%S")
PREFIX = f"__p15{STAMP}"


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode() or "{}"
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {}


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'OK  ' if ok else 'FAIL'} {label}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILS.append(label)


DOC_A = """# 雪花算法笔记

## 为什么需要分布式 ID

自增主键在分库分表之后会撞号。雪花算法把 64 位切成时间戳、机器号、序列号三段，
同一毫秒内同一台机器最多生成 4096 个不重复的 ID。

## 时钟回拨怎么处理

机器对时的时候时间可能往回跳，这时候会生成重复 ID。
常见做法是检测到回拨就等待，或者直接切换到备用机器号。
生产环境必须做这个检测，否则半夜对时的时候会出现主键冲突。

## 机器号怎么分配

可以用配置中心下发，也可以用 IP 或 MAC 哈希。哈希的好处是不依赖外部服务，
坏处是扩容时可能撞号，需要预留足够的位数。
"""

DOC_B = """# 分块策略笔记

## 为什么要重叠

块与块之间留一点重叠，是为了防止答案正好被切在边界上。
如果一句话被切成两半，前半句在上一块、后半句在下一块，两块单独看都读不通。

## 块多大合适

中文一般 300 到 500 字。太短信息量不足，检索命中之后答不出东西；
太长会把多个主题混在一起，向量被平均成「什么都不像」。

## 按标题切还是按长度切

优先按标题。标题是作者自己划的语义边界，比字符数可靠得多。
只有在单节过长时才需要再按句子往下切。
"""

print("=" * 72)
print("A. 分块")
print("=" * 72)

# A1 空内容
status, _ = call("POST", "/knowledge/preview-chunks", {"content": "", "chunk_size": 420, "chunk_overlap": 80})
check("A1 空内容被拒", status in (400, 422), f"status={status}")

# A2 短文本
short = "今天把接口联调跑通了。前端调后端的时候发现跨域没配，加上中间件就好了。"
r = call("POST", "/knowledge/preview-chunks", {"content": short, "chunk_size": 420, "chunk_overlap": 80})[1]["data"]
check("A2 短文本 1 块", r["count"] == 1, f"{r['count']} 块")
check("A2b 短块文本完整", r["chunks"][0]["text"] == short)

# A3 长文本
long_text = "".join(f"第{i}段内容，讲的是接口联调和数据库索引优化的问题。" for i in range(80))
r = call("POST", "/knowledge/preview-chunks", {"content": long_text, "chunk_size": 200, "chunk_overlap": 60})[1]["data"]
check("A3 长文本切成多块", r["count"] > 1, f"{r['count']} 块")
check("A3b 每块不超设定长度", r["max_chars"] <= 200, f"max={r['max_chars']}")

# A4 重叠
pieces = r["chunks"]
overlapped = sum(1 for a, b in zip(pieces, pieces[1:]) if a["char_end"] > b["char_start"])
check("A4 相邻块存在重叠", overlapped > 0, f"{overlapped}/{len(pieces) - 1}")

# A5 标题路径
md = "# 总览\n\n这是总览的内容，讲整体结构。\n\n## 数据流\n\n数据从前端流到后端，中间经过网关和缓存层。"
r = call("POST", "/knowledge/preview-chunks", {"content": md, "chunk_size": 400, "chunk_overlap": 40})[1]["data"]
heads = [c["heading"] for c in r["chunks"]]
check("A5 标题路径分级", "总览 > 数据流" in heads, str(heads))

# A6 无标点不死循环
t0 = time.time()
r = call("POST", "/knowledge/preview-chunks", {"content": "无" * 3000, "chunk_size": 200, "chunk_overlap": 60})[1]["data"]
cost = time.time() - t0
check("A6 无标点不死循环", cost < 5.0 and r["count"] > 1, f"{r['count']} 块 {cost:.2f}s")

# A7 fixed
r = call(
    "POST",
    "/knowledge/preview-chunks",
    {"content": long_text, "chunk_size": 150, "chunk_overlap": 0, "strategy": "fixed"},
)[1]["data"]
check("A7 fixed 策略块长合规", r["max_chars"] <= 150, f"max={r['max_chars']}")

# A8 偏移精确
ok_span = all(long_text[c["char_start"] : c["char_end"]].strip() == c["text"] for c in pieces)
check("A8 偏移精确指回原文", ok_span)

print()
print("=" * 72)
print("B. 文档入库")
print("=" * 72)

status, body = call("POST", "/knowledge/documents", {"title": f"{PREFIX} 雪花算法", "content": DOC_A, "doc_type": "note"})
doc_a = body["data"]
DOC_IDS.append(doc_a["id"])
check("B1 导入成功", status == 200 and doc_a["chunk_count"] > 0, f"id={doc_a['id']} chunks={doc_a['chunk_count']}")

status2, body2 = call("POST", "/knowledge/documents", {"title": f"{PREFIX} 雪花算法副本", "content": DOC_A})
check("B2 同内容重复导入被拦", body2["data"]["id"] == doc_a["id"], f"id={body2['data']['id']}")

status3, body3 = call(
    "POST", "/knowledge/documents", {"title": f"{PREFIX} 雪花算法二份", "content": DOC_A, "allow_duplicate": True}
)
dup_id = body3["data"]["id"]
DOC_IDS.append(dup_id)
check("B3 allow_duplicate 可强制导入", status3 == 200 and dup_id != doc_a["id"], f"id={dup_id}")

doc_b = call("POST", "/knowledge/documents", {"title": f"{PREFIX} 分块策略", "content": DOC_B, "doc_type": "spec"})[1]["data"]
DOC_IDS.append(doc_b["id"])

docs = call("GET", "/knowledge/documents?limit=200")[1]["data"]
check("B4 列表包含新文档", any(d["id"] == doc_a["id"] for d in docs), f"{len(docs)} 篇")

detail = call("GET", f"/knowledge/documents/{doc_a['id']}")[1]["data"]
check("B4b 详情正文一致", detail["content"] == DOC_A.strip())

chunks = call("GET", f"/knowledge/documents/{doc_a['id']}/chunks")[1]["data"]
check("B4c 分块数与 chunk_count 一致", len(chunks) == doc_a["chunk_count"], f"{len(chunks)} vs {doc_a['chunk_count']}")

r = call("PATCH", f"/knowledge/documents/{doc_a['id']}", {"title": f"{PREFIX} 雪花算法改名"})[1]["data"]
check("B5 改标题不影响分块", r["title"].endswith("改名") and r["chunk_count"] == doc_a["chunk_count"])

new_body = DOC_A + "\n## 补充\n\n机器号位数不够时，扩容前要先确认剩余可用号段。"
r = call("PATCH", f"/knowledge/documents/{doc_a['id']}", {"content": new_body})[1]["data"]
check("B6 改正文自动重建", r["char_count"] == len(new_body.strip()), f"{r['char_count']} 字")

# B7 先删副本，保留主文档给后面的检索用
call("DELETE", f"/knowledge/documents/{dup_id}")
status, _ = call("GET", f"/knowledge/documents/{dup_id}")
check("B7 删除后详情 404", status == 404, f"status={status}")
DOC_IDS.remove(dup_id)

print()
print("=" * 72)
print("C. 检索链路")
print("=" * 72)

tr = call("POST", "/knowledge/search", {"query": "雪花算法的机器号怎么分配", "limit": 3})[1]["data"]
ids = [f["id"] for f in tr["final"]]
check("C1 命中正确文档", doc_a["id"] in ids, f"got={ids}")
check("C1b Top-1 就是它", bool(ids) and ids[0] == doc_a["id"])

check("C2 生成多路查询", len(tr["routes"]) >= 2, str([r["route"] for r in tr["routes"]]))

tr2 = call("POST", "/knowledge/search", {"query": "做事总往后拖", "limit": 3})[1]["data"]
routes2 = [r["route"] for r in tr2["routes"]]
check("C3 口语查询触发同义词路", "synonym" in routes2, str(routes2))

check("C4 RRF 融合分 > 0", bool(tr["fused"]) and tr["fused"][0]["rrf"] > 0, f"{len(tr['fused'])} 条")
check("C4b 融合项带命中明细", bool(tr["fused"]) and isinstance(tr["fused"][0]["routes"], dict))

feat_keys = {"cover", "bm25", "vec", "consensus", "title", "len_fit"}
has_all = bool(tr["reranked"]) and feat_keys <= set(tr["reranked"][0]["features"])
check("C5 重排给出六维特征", has_all, str(sorted(tr["reranked"][0]["features"]) if tr["reranked"] else []))

refs = [f["ref"] for f in tr["final"]]
check("C6 最终证据 ref 连续", refs == list(range(1, len(refs) + 1)), str(refs))

tr3 = call("POST", "/knowledge/search", {"query": "量子纠缠退相干实验的低温恒温器选型", "limit": 3})[1]["data"]
check("C7 完全无关查询返回空", tr3["final"] == [], f"{len(tr3['final'])} 条")

check("C8 纯向量噪声被过滤", (tr3["stats"].get("filtered") or 0) > 0, f"filtered={tr3['stats'].get('filtered')}")

tr4 = call("POST", "/knowledge/search", {"query": "雪花算法", "limit": 1})[1]["data"]
check("C9 limit 生效", len(tr4["final"]) <= 1, f"{len(tr4['final'])} 条")

need = {"documents", "chunks", "stale_chunks", "candidates"}
check("C10 stats 字段齐全", need <= set(tr["stats"]), str(sorted(tr["stats"])))

print()
print("=" * 72)
print("D. 评测")
print("=" * 72)

c1 = call(
    "POST", "/knowledge/eval/cases", {"query": "雪花算法的机器号怎么分配", "expect_ids": [doc_a["id"]]}
)[1]["data"]
c2 = call("POST", "/knowledge/eval/cases", {"query": "分块为什么要留重叠", "expect_ids": [doc_b["id"]]})[1]["data"]
CASE_IDS += [c1["id"], c2["id"]]

cases = call("GET", "/knowledge/eval/cases")[1]["data"]
check("D1 用例已入库", {c1["id"], c2["id"]} <= {c["id"] for c in cases}, f"{len(cases)} 条")

res = call("POST", "/knowledge/eval/run", {"k": 3})[1]["data"]
check("D2 返回 full / baseline / delta", {"full", "baseline", "delta"} <= set(res), str(sorted(res)))
check("D2b 跑到了用例", res["full"].get("cases", 0) >= 2, f"cases={res['full'].get('cases')}")

check("D3 nDCG 不超过 1", 0.0 <= res["full"]["ndcg"] <= 1.0, f"ndcg={res['full']['ndcg']}")
check("D4 完整链路不差于基线", res["full"]["recall"] >= res["baseline"]["recall"] - 1e-9,
      f"full={res['full']['recall']} base={res['baseline']['recall']}")

for cid in CASE_IDS:
    call("DELETE", f"/knowledge/eval/cases/{cid}")
left = call("GET", "/knowledge/eval/cases")[1]["data"]
check("D5 用例可删除", not ({c1["id"], c2["id"]} & {c["id"] for c in left}))
CASE_IDS.clear()

print()
print("=" * 72)
print("E. 对话引用知识库")
print("=" * 72)

chat = call(
    "POST",
    "/agents/planner/chat",
    {"message": "雪花算法的机器号一般怎么分配？我笔记里写过吗"},
)[1]["data"]
cites = chat.get("citations") or []
doc_cites = [c for c in cites if c["kind"] == "doc"]
check("E1 对话引用知识库文档", len(doc_cites) > 0, f"{len(doc_cites)} 条知识库引用 / 共 {len(cites)} 条")
check("E1b 引用的正是雪花算法", any("雪花" in c["title"] for c in doc_cites),
      str([c["title"][:16] for c in doc_cites]))
check("E2 引用编号连续", [c["ref"] for c in cites] == list(range(1, len(cites) + 1)), str([c["ref"] for c in cites]))
call("DELETE", f"/conversations/{chat['conversation_id']}")

print()
print("=" * 72)
print("F. 索引维护")
print("=" * 72)

r = call("POST", "/knowledge/reindex", {"doc_id": doc_b["id"], "chunk_size": 200, "chunk_overlap": 40})[1]["data"]
check("F1 单文档重建", r.get("reindexed") == 1, str(r))

r = call("POST", "/knowledge/reindex", {})[1]["data"]
check("F2 全量重建", r.get("ok", 0) > 0, str(r))

st = call("GET", "/knowledge/stats")[1]["data"]
check("F3 重建后无待重建向量", st["stale_chunks"] == 0, f"stale={st['stale_chunks']}")

emb = call("GET", "/knowledge/embedder")[1]["data"]
check("F4 向量来源可查", emb.get("provider") and emb.get("dim", 0) > 0, str(emb))

# ---- 清理
print()
for did in DOC_IDS:
    call("DELETE", f"/knowledge/documents/{did}")
print(f"清理测试文档 {len(DOC_IDS)} 篇")

print()
print("=" * 72)
print(f"结果：{'全部通过' if not FAILS else str(len(FAILS)) + ' 项失败'}")
if FAILS:
    for f in FAILS:
        print("  ✗", f)
print("=" * 72)
sys.exit(1 if FAILS else 0)
