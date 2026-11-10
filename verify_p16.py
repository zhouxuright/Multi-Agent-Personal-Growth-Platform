"""P16 验证：回答忠实度 / 主动访谈 / What-if 沙盘。

覆盖：
  G1. 有据的断言判为「支撑」
  G2. 假数字（92.3 vs 89.1）被抓出来
  G3. 幽灵引用（[9]）被抓出来
  G4. 建议句不参与核验（它没有可核对的原文）
  G5. Markdown 标题不参与核验
  G6. 一条引用都没有时明确说「无法核对」
  G7. 对话接口回传忠实度，分数在 0~1
  G8. recent 汇总字段齐全
  G9. 单条明细可回查
  G10. 空回答被拒

  H1. 缺口列表可获取
  H2. refresh 返回新增/刷新/作废计数
  H3. 新建空目标会被识别为 goal_no_task，且带 why 与选项
  H4. 选「拆成 3 个任务」真的落库
  H5. 同一缺口再答一次返回 409
  H6. 缺口被补上后，pending 自动作废（不留下已不存在的问题）
  H7. 「先放着」写入 snooze_until
  H8. 静默期内不再重复生成同一缺口
  H9. stats 字段齐全且回答率在 0~1
  H10. 不存在的缺口 404、非法选项 400
  H11. 并发 refresh 不产生重复问题（StrictMode 双跑会触发）

  I1. 基线速率字段齐全
  I2. 模拟返回 baseline / scenario / delta 三段
  I3. 增加投入后 XP 不减
  I4. 只有聚焦领域上升，其余不动
  I5. 概率被夹在 0.02~0.98（不承诺必然）
  I6. 增加投入后目标概率不降
  I7. 时间跨度更长则累计 XP 更高
  I8. 参数越界被拒
  I9. 返回值带 caveat（说明这是线性外推）
  I10. 沙盘是只读的：跑完任务总数不变
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
GOAL_IDS: list[int] = []

STAMP = datetime.now().strftime("%H%M%S")
PREFIX = f"__p16{STAMP}"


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


def head(title: str) -> None:
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


def faith(answer: str, citations: list[dict]) -> dict:
    _, got = call("POST", "/knowledge/faithfulness", {"answer": answer, "citations": citations})
    return got.get("data") or {}


# ======================================================================
head("G. 回答忠实度")
# ======================================================================
EVID = [
    {
        "ref": 1,
        "title": "接口联调踩坑记录 · 跨域问题",
        "snippet": "跨域报错是因为后端没有配置 CORS 白名单，预检 OPTIONS 被拒。实测准确率 89.1%。",
    }
]

r = faith("跨域报错是因为后端没配 CORS 白名单 [1]。", EVID)
first = (r.get("claims") or [{}])[0]
check("G1 有据的断言判为支撑", bool(first.get("supported")), f"score={first.get('score')}")

r = faith("实测准确率是 92.3% [1]。", EVID)
claim = (r.get("claims") or [{}])[0]
check(
    "G2 假数字被抓",
    claim.get("supported") is False and "数字" in (claim.get("reason") or ""),
    claim.get("reason", ""),
)

r = faith("跨域需要配 CORS 白名单 [1]。另外这条在别处 [9]。", EVID)
check("G3 幽灵引用被抓", 9 in (r.get("ghost_refs") or []), str(r.get("ghost_refs")))

r = faith("建议你下次先把预检请求打通。跨域需要配 CORS 白名单 [1]。", EVID)
texts = " ".join(c.get("text", "") for c in r.get("claims") or [])
check("G4 建议句不参与核验", "建议你下次" not in texts, texts[:40])

r = faith("**跨域报错的处理路径**\n\n跨域需要配 CORS 白名单 [1]。", EVID)
texts = " ".join(c.get("text", "") for c in r.get("claims") or [])
check("G5 标题不参与核验", "处理路径" not in texts, texts[:40])

r = faith("这段回答没有引用任何东西。", [])
check(
    "G6 无引用时明确说无法核对",
    r.get("no_citation") is True and "未引用" in (r.get("verdict") or ""),
    r.get("verdict", ""),
)

# 对话回传
_, got = call("POST", "/agents/reviewer/chat", {"message": "接口联调时跨域报错怎么办？"})
chat = got.get("data") or {}
f = chat.get("faith") or {}
check(
    "G7 对话回传忠实度且分数在 0~1",
    f.get("score") is not None and 0.0 <= float(f["score"]) <= 1.0,
    f"score={f.get('score')} verdict={f.get('verdict')}",
)

_, got = call("GET", "/knowledge/faithfulness/recent?limit=5")
recent = got.get("data") or {}
summary = recent.get("summary") or {}
check(
    "G8 recent 汇总字段齐全",
    all(k in summary for k in ("count", "avg_score", "low_count", "ghost_total", "buckets")),
    str(sorted(summary)),
)

items = recent.get("items") or []
if items:
    st, got = call("GET", f"/knowledge/faithfulness/{items[0]['id']}")
    detail = got.get("data") or {}
    check("G9 单条明细可回查", st == 200 and "faith" in detail, f"status={st}")
else:
    check("G9 单条明细可回查", False, "没有可回查的回答")

st, _ = call("POST", "/knowledge/faithfulness", {"answer": "", "citations": []})
check("G10 空回答被拒", st == 422, f"status={st}")

# ======================================================================
head("H. 主动访谈")
# ======================================================================
st, got = call("GET", "/interview/gaps")
gaps = got.get("data") or []
check("H1 缺口列表可获取", st == 200 and isinstance(gaps, list), f"{len(gaps)} 条")

st, got = call("POST", "/interview/refresh")
ref = got.get("data") or {}
check(
    "H2 refresh 返回计数",
    st == 200 and all(k in ref for k in ("created", "refreshed", "expired", "total")),
    str(ref),
)

# 造一个没有任何任务的目标 → 必然产生 goal_no_task
st, got = call("POST", "/goals", {"title": f"{PREFIX} 空目标", "domain": "knowledge"})
goal = got.get("data") or {}
gid = goal.get("id")
if gid:
    GOAL_IDS.append(gid)
call("POST", "/interview/refresh")
st, got = call("GET", "/interview/gaps")
mine = [g for g in (got.get("data") or []) if g.get("subject") == f"goal:{gid}"]
check("H3 空目标被识别为缺口", len(mine) == 1, f"goal={gid}")
if mine:
    g0 = mine[0]
    check(
        "H3b 缺口带证据与选项",
        bool(g0.get("why")) and len(g0.get("choices") or []) >= 2,
        f"why={g0.get('why', '')[:20]} choices={len(g0.get('choices') or [])}",
    )

    before = call("GET", f"/goals/{gid}")[1].get("data") or {}
    st, got = call("POST", f"/interview/gaps/{g0['id']}/answer", {"key": "split"})
    after = call("GET", f"/goals/{gid}")[1].get("data") or {}
    tasks = call("GET", f"/tasks?goal_id={gid}")[1].get("data") or []
    check(
        "H4 拆解真的落库",
        st == 200 and len(tasks) >= 3,
        f"status={st} tasks={len(tasks)} progress {before.get('progress')}→{after.get('progress')}",
    )

    st2, _ = call("POST", f"/interview/gaps/{g0['id']}/answer", {"key": "split"})
    check("H5 同一缺口再答返回 409", st2 == 409, f"status={st2}")

# 作废：缺口消失后 pending 必须跟着消失
st, got = call("POST", "/goals", {"title": f"{PREFIX} 待作废", "domain": "mind"})
gid2 = (got.get("data") or {}).get("id")
if gid2:
    GOAL_IDS.append(gid2)
    call("POST", "/interview/refresh")
    pend = [
        g
        for g in (call("GET", "/interview/gaps")[1].get("data") or [])
        if g.get("subject") == f"goal:{gid2}"
    ]
    # 用户自己把缺口补上了（手动建任务）
    call("POST", "/tasks", {"title": f"{PREFIX} 手动补的动作", "domain": "mind", "goal_id": gid2})
    call("POST", "/interview/refresh")
    after = [
        g
        for g in (call("GET", "/interview/gaps")[1].get("data") or [])
        if g.get("subject") == f"goal:{gid2}"
    ]
    check("H6 缺口补上后自动作废", len(pend) == 1 and len(after) == 0, f"before={len(pend)} after={len(after)}")

# 先放着
st, got = call("POST", "/goals", {"title": f"{PREFIX} 静默测试", "domain": "finance"})
gid3 = (got.get("data") or {}).get("id")
if gid3:
    GOAL_IDS.append(gid3)
    call("POST", "/interview/refresh")
    pend = [
        g
        for g in (call("GET", "/interview/gaps")[1].get("data") or [])
        if g.get("subject") == f"goal:{gid3}"
    ]
    if pend:
        st, got = call("POST", f"/interview/gaps/{pend[0]['id']}/dismiss?days=7")
        d = got.get("data") or {}
        check(
            "H7 先放着写入静默期",
            st == 200 and bool((d.get("gap") or {}).get("snooze_until")),
            str((d.get("gap") or {}).get("snooze_until")),
        )
        call("POST", "/interview/refresh")
        again = [
            g
            for g in (call("GET", "/interview/gaps")[1].get("data") or [])
            if g.get("subject") == f"goal:{gid3}"
        ]
        check("H8 静默期内不再重复生成", len(again) == 0, f"reappeared={len(again)}")
    else:
        check("H7 先放着写入静默期", False, "没生成预期缺口")
        check("H8 静默期内不再重复生成", False, "没生成预期缺口")

st, got = call("GET", "/interview/stats")
s = got.get("data") or {}
check(
    "H9 stats 字段齐全",
    st == 200
    and all(k in s for k in ("pending", "answered", "dismissed", "expired", "answer_rate"))
    and 0.0 <= float(s.get("answer_rate") or 0) <= 1.0,
    str(s),
)

st, _ = call("POST", "/interview/gaps/999999/answer", {"key": "split"})
st2, _ = call("POST", "/interview/gaps/999999/dismiss")
check("H10 不存在的缺口 404", st == 404 and st2 == 404, f"{st}/{st2}")

# 并发 refresh：开发模式下 React StrictMode 会把 effect 跑两遍，正好两个请求
# 同时进「查有没有 pending → 没有就插入」，各插一条，页面上同一个问题问两遍。
# 修法是 refresh 里加锁 + 事后去重，这条断言盯的就是那个 bug 不回来。
#
# 必须先造一个**全新**缺口再并发打：如果只对着已有 pending 跑，refresh 走的是
# 「更新措辞」分支，压根不插入，测不出竞态。这个坑我踩过一次。
st, got = call("POST", "/goals", {"title": f"{PREFIX} 并发", "domain": "efficiency"})
gid_race = (got.get("data") or {}).get("id")
with ThreadPoolExecutor(max_workers=6) as pool:
    list(pool.map(lambda _: call("POST", "/interview/refresh"), range(6)))
gaps_now = call("GET", "/interview/gaps")[1].get("data") or []
race = [g for g in gaps_now if g.get("subject") == f"goal:{gid_race}"]
keys = [(g.get("kind"), g.get("subject")) for g in gaps_now]
check(
    "H11 并发 refresh 不产生重复问题",
    len(race) == 1 and len(keys) == len(set(keys)),
    f"新缺口 {len(race)} 条 / 全部 {len(keys)} 条 {len(set(keys))} 个主体",
)
if gid_race:
    call("DELETE", f"/goals/{gid_race}")

# ======================================================================
head("I. What-if 沙盘")
# ======================================================================
st, got = call("GET", "/simulate/baseline")
base = got.get("data") or {}
check(
    "I1 基线速率字段齐全",
    st == 200 and all(k in base for k in ("xp_per_day", "tasks_per_week", "habit_rate", "window_days")),
    str(sorted(k for k in base if k != "caveat")),
)

body = {
    "horizon_days": 90,
    "extra_minutes_per_day": 30,
    "extra_tasks_per_week": 2,
    "focus_domain": "knowledge",
}
st, got = call("POST", "/simulate/run", body)
res = got.get("data") or {}
# delta 挂在 scenario 下面而不是顶层：它是「相对基线」的差值，
# 和 projected 一起看才有意义，单独拎出来容易被误当成第三组预测值
check(
    "I2 返回 baseline / scenario / delta",
    st == 200 and all(k in res for k in ("baseline", "scenario"))
    and all(k in (res.get("scenario") or {}) for k in ("projected", "delta")),
    f"status={st}",
)

delta = (res.get("scenario") or {}).get("delta") or {}
check("I3 增加投入后 XP 不减", (delta.get("xp") or 0) >= 0, f"delta.xp={delta.get('xp')}")

radar = delta.get("radar") or []
focus = [r for r in radar if r["domain"] == "knowledge"]
others = [r for r in radar if r["domain"] != "knowledge"]
check(
    "I4 只有聚焦领域上升",
    bool(focus) and focus[0]["delta"] > 0 and all(r["delta"] == 0 for r in others),
    f"focus={focus[0]['delta'] if focus else None} others={[r['delta'] for r in others]}",
)

probs = [g["prob_now"] for g in res.get("goals") or [] if g.get("prob_now") is not None]
probs += [g["prob_after"] for g in res.get("goals") or [] if g.get("prob_after") is not None]
check(
    "I5 概率被夹在 0.02~0.98",
    bool(probs) and all(0.02 <= p <= 0.98 for p in probs),
    f"min={min(probs) if probs else None} max={max(probs) if probs else None}",
)

goals = [g for g in res.get("goals") or [] if g.get("prob_now") is not None]
worse = [
    g["title"]
    for g in goals
    if g.get("prob_after") is not None and g["prob_after"] < g["prob_now"] - 1e-9
]
check("I6 增加投入后目标概率不降", not worse, f"下降的：{worse}")


def xp_of(horizon: int) -> int:
    _, g = call("POST", "/simulate/run", {**body, "horizon_days": horizon})
    return int(((g.get("data") or {}).get("scenario") or {}).get("projected", {}).get("xp") or 0)


xp_long = xp_of(180)
xp_short = xp_of(30)
check("I7 跨度更长累计 XP 更高", xp_long > xp_short, f"180d={xp_long} 30d={xp_short}")

st, _ = call("POST", "/simulate/run", {**body, "horizon_days": 3})
st2, _ = call("POST", "/simulate/run", {**body, "extra_minutes_per_day": -10})
check("I8 参数越界被拒", st == 422 and st2 == 422, f"{st}/{st2}")

check("I9 带 caveat 说明模型局限", "线性" in (res.get("caveat") or ""), (res.get("caveat") or "")[:24])

total_before = len(call("GET", "/tasks?limit=300")[1].get("data") or [])
call("POST", "/simulate/run", body)
total_after = len(call("GET", "/tasks?limit=300")[1].get("data") or [])
check("I10 沙盘只读，不写数据", total_before == total_after, f"{total_before} → {total_after}")

# ======================================================================
print()
for gid in GOAL_IDS:
    call("DELETE", f"/goals/{gid}")
print(f"清理测试目标 {len(GOAL_IDS)} 个")

print()
print("=" * 72)
print(f"结果：{'全部通过' if not FAILS else str(len(FAILS)) + ' 项失败'}")
if FAILS:
    for f in FAILS:
        print("  ✗", f)
print("=" * 72)
sys.exit(1 if FAILS else 0)
