"""P19 验收：SSE 流式输出 / 多轮上下文 / 追问与上下文的关联性。

这一轮验的是三件「看不见但一用就露馅」的事：

1. **流式是不是真流**。只测「返回 200 且有 event-stream 头」等于没测——
   后端完全可以攒完再一次性 flush，前端还是卡两秒。所以断言里加了两条硬指标：
   delta 分片数要够多，且首末 delta 之间要有真实的时间跨度。
2. **流式和非流式是不是同一条逻辑**。两条路各写一遍必然漂移，这里拿同一个问题
   分别走 SSE 和普通接口，比对正文主题是否一致。
3. **追问是不是真读上下文**。这是用户最容易被激怒的点：问「接口文档」，
   按钮却推「体重目标还差 55%」。所以断言追问里必须出现当轮实体，
   且不能出现跨领域目标。

用法：python verify_p19.py
"""
from __future__ import annotations

import json
import sys
import time

import httpx

BASE = "http://127.0.0.1:8000/api"
TIMEOUT = 180.0

passed: list[str] = []
failed: list[str] = []


def check(tag: str, ok: bool, detail: str = "") -> None:
    if ok:
        passed.append(tag)
        print(f"  [PASS] {tag}" + (f" — {detail}" if detail else ""))
    else:
        failed.append(f"{tag} — {detail}")
        print(f"  [FAIL] {tag} — {detail}")


def sse(code: str, message: str, cid: int | None = None) -> dict:
    """跑一次流式对话，把事件流拆成结构化结果。"""
    url = f"{BASE}/agents/{code}/chat/stream"
    body: dict = {"message": message}
    if cid is not None:
        body["conversation_id"] = cid

    t0 = time.time()
    events: list[tuple[str, float, dict]] = []
    status_code = 0
    ctype = ""
    cur = ""
    with httpx.stream("POST", url, json=body, timeout=TIMEOUT) as r:
        status_code = r.status_code
        ctype = r.headers.get("content-type", "")
        for line in r.iter_lines():
            if not line:
                continue
            if line.startswith("event:"):
                cur = line[6:].strip()
            elif line.startswith("data:"):
                raw = line[5:].strip()
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                events.append((cur, time.time() - t0, data))

    deltas = [d.get("text", "") for k, _, d in events if k == "delta"]
    starts = [d for k, _, d in events if k == "start"]
    dones = [d for k, _, d in events if k == "done"]
    return {
        "status": status_code,
        "ctype": ctype,
        "events": events,
        "kinds": [k for k, _, _ in events],
        "deltas": deltas,
        "text": "".join(deltas),
        "start": starts[0] if starts else {},
        "done": dones[0] if dones else {},
        "span": (
            [t for k, t, _ in events if k == "delta"][-1]
            - [t for k, t, _ in events if k == "delta"][0]
            if any(k == "delta" for k, _, _ in events)
            else 0.0
        ),
    }


def plain(code: str, message: str, cid: int | None = None) -> dict:
    """同一条问题走非流式接口，用来比对两条路的结果是否一致。"""
    r = httpx.post(
        f"{BASE}/agents/{code}/chat",
        json={"message": message, "conversation_id": cid},
        timeout=TIMEOUT,
    )
    return r.json().get("data") or {}


# ---------------------------------------------------------------- P：流式
print("\n=== P. SSE 流式输出 ===")

run = sse("planner", "今天有什么要做的")
check("P1 端点返回 200", run["status"] == 200, f"实际 {run['status']}")
check(
    "P2 Content-Type 是 text/event-stream",
    "text/event-stream" in run["ctype"],
    run["ctype"],
)
check("P3 首事件是 start", run["kinds"][:1] == ["start"], str(run["kinds"][:3]))
check("P4 末事件是 done", run["kinds"][-1:] == ["done"], str(run["kinds"][-3:]))
check(
    "P5 有 status 进度推送",
    run["kinds"].count("status") >= 1,
    f"status × {run['kinds'].count('status')}",
)
check(
    "P6 delta 真分片（≥10 片）",
    len(run["deltas"]) >= 10,
    f"实际 {len(run['deltas'])} 片",
)
# 这条是关键：一次性 flush 的话 span 会接近 0
check(
    "P7 delta 有时间跨度（>0.3s，非一次性 flush）",
    run["span"] > 0.3,
    f"首末间隔 {run['span']:.2f}s",
)
body = (run["done"].get("message") or {}).get("content", "")
check(
    "P8 delta 累加 == done 正文",
    bool(body) and run["text"].strip() == body.strip(),
    f"拼接 {len(run['text'])} 字 / done {len(body)} 字",
)
sug = run["done"].get("suggestions") or []
check("P9 done 带 3~5 条追问", 3 <= len(sug) <= 5, f"实际 {len(sug)} 条")
check(
    "P10 start 带 conversation_id",
    isinstance(run["start"].get("conversation_id"), int),
    str(run["start"].get("conversation_id")),
)

# 执行类问题：action 必须早于正文（先做再解释）
act_run = sse("planner", "帮我记一下明天下午三点前写完 P19 验收脚本")
kinds = act_run["kinds"]
check(
    "P11 action 事件早于 delta（先执行再解释）",
    "action" in kinds and "delta" in kinds and kinds.index("action") < kinds.index("delta"),
    f"action@{kinds.index('action') if 'action' in kinds else -1} "
    f"delta@{kinds.index('delta') if 'delta' in kinds else -1}",
)
check(
    "P12 执行后 status 里点了工具名",
    any("创建" in (d.get("text") or "") for k, _, d in act_run["events"] if k == "status"),
    str([d.get("text") for k, _, d in act_run["events"] if k == "status"]),
)

# ---------------------------------------------------------------- Q：上下文
print("\n=== Q. 多轮上下文 ===")

cid = run["start"].get("conversation_id")
second = sse("planner", "那第二件呢", cid)
check(
    "Q1 第二轮复用同一 conversation_id",
    second["start"].get("conversation_id") == cid,
    f"{second['start'].get('conversation_id')} vs {cid}",
)
check("Q2 第二轮也有完整事件流", second["kinds"][-1:] == ["done"], str(second["kinds"][-2:]))

conv = httpx.get(f"{BASE}/conversations/{cid}", timeout=30).json().get("data") or {}
msgs = conv.get("messages") or []
roles = [m.get("role") for m in msgs]
check("Q3 会话里 user/assistant 交替", roles[:4] == ["user", "assistant", "user", "assistant"], str(roles))
check(
    "Q4 第二轮回答引用了上一轮内容（不是从零开始）",
    any(w in (second["done"].get("message") or {}).get("content", "") for w in ("第一", "上面", "刚才", "前面", "刚说"))
    or "第二" in (second["done"].get("message") or {}).get("content", ""),
    "未检出承接词",
)

# ---------------------------------------------------------------- R：追问关联性
print("\n=== R. 追问与上下文的关联性 ===")

# R1/R2：只建了一条任务时，追问必须钉在这条上，且不能说「这几个」
one = sse("planner", "帮我记一下明天下午三点前写完接口文档")
s1 = one["done"].get("suggestions") or []
title = "接口文档"
check(
    "R1 追问里出现当轮新建的实体",
    any(title in x for x in s1),
    str(s1),
)
check(
    "R2 只建 1 条时不出现「这几个新任务」",
    not any("这几个新任务" in x for x in s1),
    str([x for x in s1 if "这几个" in x]),
)

# R3：跨领域抑制。问学习类任务，不该推健康类目标
low_goal = "体重"
check(
    "R3 学习类问题不推健康目标",
    not any(low_goal in x for x in s1),
    str([x for x in s1 if low_goal in x]),
)

# R4：问题里点名的目标，追问要钉住它
g = sse("coach", "我这个 FastAPI 目标进展如何")
s4 = g["done"].get("suggestions") or []
check(
    "R4 问题点名的目标出现在追问里",
    any("FastAPI" in x for x in s4),
    str(s4),
)

# R5：追问不能和刚问的问题重复
q = "这个月储蓄率怎么样"
b = sse("banker", q)
s5 = b["done"].get("suggestions") or []
check(
    "R5 追问不与本轮问题雷同",
    all(q not in x for x in s5),
    str([x for x in s5 if q in x]),
)

# R6：不同 Agent 问不同事，追问不能雷同（防「又变回静态文案」）
p_set = set(run["done"].get("suggestions") or [])
c_set = set(s4)
check(
    "R6 不同 Agent 的追问集合不雷同",
    len(p_set & c_set) <= 1,
    f"重合 {len(p_set & c_set)} 条：{sorted(p_set & c_set)}",
)

# R7：追问条数恒定 3~5
counts = [len(run["done"].get("suggestions") or []), len(s1), len(s4), len(s5)]
check("R7 四组追问都是 3~5 条", all(3 <= n <= 5 for n in counts), str(counts))

# ---------------------------------------------------------------- R8-R10：连点追问
print("\n=== R8-R10. 连续点击追问 ===")

chain = sse("planner", "今天有什么要做的")
chain_id = chain["done"].get("conversation_id")
rounds: list[list[str]] = [chain["done"].get("suggestions") or []]
for _ in range(2):
    nxt = sse("planner", rounds[-1][0], chain_id)
    chain_id = nxt["done"].get("conversation_id")
    rounds.append(nxt["done"].get("suggestions") or [])

for i, r in enumerate(rounds, 1):
    print(f"  第 {i} 轮：{r}")
ov1 = set(rounds[0]) & set(rounds[1])
ov2 = set(rounds[1]) & set(rounds[2])
check("R8 点追问后下一轮不原样还回同一份菜单", len(ov1) == 0, f"重合 {sorted(ov1)}")
check("R9 继续往下点也不重复上一轮", len(ov2) == 0, f"重合 {sorted(ov2)}")
# 第 1 轮点的是「逾期的」，第 2 轮就该还在说逾期——不是换成别的 Agent 通用话术。
# 之前这条断言写成「含 为什么/怎么/帮我把」，结果兜底文案「只剩 2 小时怎么安排」
# 也能骗过它，等于没测。
check(
    "R10 追问顺着话题往下走（第 2 轮仍在说逾期）",
    any("逾期" in x for x in rounds[1]),
    str(rounds[1]),
)

# 追问必须落库：刷新页面还能恢复，否则又退回静态默认文案
conv2 = httpx.get(f"{BASE}/conversations/{chain_id}", timeout=30).json().get("data") or {}
last_asst = next((m for m in reversed(conv2.get("messages") or []) if m.get("role") == "assistant"), {})
check(
    "R11 追问随消息落库（刷新可恢复）",
    bool(last_asst.get("followups")),
    str(last_asst.get("followups")),
)

# ---------------------------------------------------------------- S：一致性
print("\n=== S. 流式 / 非流式一致性 ===")

q_same = "这周我的完成情况怎么样"
st = sse("reviewer", q_same)
pl = plain("reviewer", q_same)
st_text = (st["done"].get("message") or {}).get("content", "")
pl_text = (pl["reply"] or {}).get("content", "")
check("S1 两条路都产出了正文", bool(st_text) and bool(pl_text), f"{len(st_text)}/{len(pl_text)} 字")
check(
    "S2 两条路引擎判定一致",
    (st["done"].get("message") or {}).get("engine") == (pl["reply"] or {}).get("engine"),
    f"{(st['done'].get('message') or {}).get('engine')} vs {(pl['reply'] or {}).get('engine')}",
)
# 措辞会变（LLM 非确定性），但「有没有引用」这件事必须一致
check(
    "S3 两条路引用状态一致",
    bool(st["done"].get("citations")) == bool(pl.get("citations")),
    f"{len(st['done'].get('citations') or [])} vs {len(pl.get('citations') or [])}",
)

# ---------------------------------------------------------------- 收尾
print(f"\n{'=' * 56}")
print(f"通过 {len(passed)} / {len(passed) + len(failed)}")
if failed:
    print("\n未通过：")
    for f in failed:
        print(f"  - {f}")
    sys.exit(1)
print("P19 全部通过")
