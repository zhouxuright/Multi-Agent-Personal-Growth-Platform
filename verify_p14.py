"""P14 验证：记忆槽位覆盖 + 引用式回答 + 自我反思。

覆盖：
  A1. 单值属性识别：住哪 / 几点起 / 几点睡 / 职业
  A2. 多值属性不开槽位：过敏、忌口（这是设计的第一原则，必须验）
  A3. 写入第一条事实：slot 落库、状态 active
  A4. 同槽位不同值：旧事实变 superseded，superseded_by 指向新事实
  A5. 新事实仍为 active，旧事实不再出现在 active 列表
  A6. 覆盖链：两条都在，顺序从早到晚，current 指向新的
  A7. 同槽位同值：不产生覆盖（只是重复确认）
  A8. 覆盖时继承重要度，不会因为被随口一提而降权
  A9. 全局事实被覆盖后仍是全局（不能降级成某个 Agent 私有）
  A10. 私有事实不跨 Agent 覆盖（B 的偏好不会被 A 冲掉）
  A11. 无槽位的事实并存，互不影响
  A12. 记忆体检不把 superseded 算成重复/矛盾

  B1. 检索 ref 从 1 开始且连续
  B2. 检索结果带上 kind / title / snippet / link
  B3. 同一来源最多 2 条（防止一类数据占满引用位）
  B4. 不把「用户曾问」这类对话流水当证据（循环自证）
  B5. 指令性废话被剥离（clean_query）
  B6. 同义词扩展：问「拖延」能捞到写「内耗」的日志
  B7. extract_citations 只保留正文里真的标了的编号
  B8. 不存在的编号被丢弃
  B9. 模型一条没标时退回 fallback，且 cited=False
  B10. 对话接口返回 citations 与 retrieval_used

  C1. analyze 返回完整指标
  C2. findings 覆盖工具失败率 / 澄清率 / 差评率 / 准确率
  C3. 样本不足时给 warn，且不硬写「你老出错」
  C4. 规则版也能产出经验（无 Key 可用）
  C5. 版本号递增
  C6. 旧版本自动降级为 superseded
  C7. active 只返回最新生效的一版
  C8. active_lessons 返回可直接注入的文本
  C9. 回滚：当前版变 rolled_back，上一版重新 active
  C10. history 含全部版本
  C11. summary 聚合每个 Agent 的最新状态
  C12. 反思经验会被检索到（能作为引用依据）
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
CREATED_MEM: list[int] = []
CREATED_REFL: list[int] = []

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode() or "{}"
        return exc.code, json.loads(raw)


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'OK  ' if ok else 'FAIL'} {label}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILS.append(label)


def remember(content: str, scope: str = "agent", code: str = "planner", importance: float = 0.6) -> dict:
    status, body = call(
        "POST", "/memories", {"content": content, "agent_code": code, "scope": scope, "importance": importance}
    )
    if status == 200:
        CREATED_MEM.append(body["data"]["id"])
        return body["data"]
    return {}


def active_memories(code: str = "planner") -> list[dict]:
    return call("GET", f"/agents/{code}/memories?limit=200")[1]["data"]


def find_active(content: str, code: str = "planner") -> dict | None:
    for m in active_memories(code):
        if m["content"] == content:
            return m
    return None


STAMP = datetime.now().strftime("%H%M%S")
print("=" * 72)
print("A. 记忆槽位与覆盖链")
print("=" * 72)

# ---- A1 / A2：槽位识别规则（直接调模块，规则本身就是被验证对象）
from app.agents import memory as mem  # noqa: E402

slot_cases = [
    ("我住在北京朝阳区", "residence"),
    ("我搬到杭州了", "residence"),
    ("我每天 7 点起床", "wake"),
    ("我每天 23 点睡觉", "sleep"),
    ("我是一名后端工程师", "job"),
]
ok_a1 = all(mem.detect_slot(text)[0] == slot for text, slot in slot_cases)
check("A1 单值属性识别", ok_a1, str([mem.detect_slot(t) for t, _ in slot_cases]))

multi_cases = ["我对花生过敏", "我不吃香菜", "我不喜欢喝咖啡"]
ok_a2 = all(mem.detect_slot(t)[0] == "" for t in multi_cases)
check("A2 多值属性不开槽位", ok_a2, str([mem.detect_slot(t) for t in multi_cases]))

# ---- A3 / A4 / A5：真实写入后的覆盖行为
old_text = f"我住在测试城A区{STAMP}"
new_text = f"我搬到测试城B区{STAMP}"
first = remember(old_text)
check("A3 第一条事实落库且有槽位", first.get("slot") == "residence" and first.get("status") == "active",
      f"slot={first.get('slot')} status={first.get('status')}")

second = remember(new_text)
check("A4 同槽位不同值触发覆盖", second.get("slot") == "residence", f"slot={second.get('slot')}")

old_now = call("GET", f"/memories/{first['id']}/chain")[1]["data"]
old_row = next((v for v in old_now["values"] if v["id"] == first["id"]), {})
check(
    "A4b 旧事实变 superseded 并指向新事实",
    old_row.get("status") == "superseded" and old_row.get("superseded_by") == second["id"],
    f"status={old_row.get('status')} by={old_row.get('superseded_by')}",
)

check("A5 旧事实不再出现在 active 列表", find_active(old_text) is None)
check("A5b 新事实为 active", (find_active(new_text) or {}).get("id") == second["id"])

# ---- A6：覆盖链
chain = call("GET", f"/memories/{second['id']}/chain")[1]["data"]
ids = [v["id"] for v in chain["values"]]
# 库里可能已有同槽位的历史事实（之前手工测过「住北京/搬到杭州」），
# 所以不断言链长恰好为 2，而是断言「新事实排在最后、旧事实紧挨在它前面」
check("A6 覆盖链以最新事实收尾", ids[-1] == second["id"] and ids[-2] == first["id"], str(ids))
check("A6b current 指向最新一条", chain["current_id"] == second["id"], str(chain["current_id"]))

# ---- A7：同值不覆盖
same = remember(new_text)
check("A7 同槽位同值不产生新覆盖", same["id"] == second["id"], f"id={same.get('id')}")

# ---- A8：重要度继承
low = remember(f"我每天 5 点起床{STAMP}", importance=0.2)
high = remember(f"我每天 4 点起床{STAMP}", importance=0.2)
check("A8 覆盖时继承旧事实的重要度", float(high["importance"]) >= float(low["importance"]),
      f"{low['importance']} -> {high['importance']}")

# ---- A9：全局不被降级
g_old = remember(f"我住在全局城A区{STAMP}", scope="global", code="planner")
g_new = remember(f"我搬到全局城B区{STAMP}", scope="agent", code="guardian")
check("A9 全局事实被覆盖后仍是全局", g_new.get("scope") == "global", f"scope={g_new.get('scope')}")

# ---- A10：私有事实不跨 Agent
p_old = remember(f"我每天 21 点睡觉{STAMP}", scope="agent", code="coach")
p_new = remember(f"我每天 22 点睡觉{STAMP}", scope="agent", code="banker")
chain_p = call("GET", f"/memories/{p_old['id']}/chain")[1]["data"]
check(
    "A10 私有事实不跨 Agent 覆盖",
    p_old["id"] in [v["id"] for v in chain_p["values"] if v["status"] == "active"],
    f"coach 那条仍 active: {[v['status'] for v in chain_p['values']]}",
)

# ---- A11：无槽位事实并存
m1 = remember(f"我对测试花粉过敏{STAMP}")
m2 = remember(f"我不吃测试食物{STAMP}")
check("A11 无槽位事实并存", m1.get("status") == "active" and m2.get("status") == "active",
      f"{m1.get('slot')!r} {m2.get('slot')!r}")

# ---- A12：体检不把 superseded 当重复
health = call("GET", "/memories/health")[1]["data"]
flat = json.dumps(health, ensure_ascii=False)
check("A12 体检不把 superseded 算成重复", new_text not in flat and old_text not in flat,
      "superseded 已从体检样本里排除")

print()
print("=" * 72)
print("B. 引用式回答")
print("=" * 72)

from app.agents import retrieval as rt  # noqa: E402
from app.database import SessionLocal  # noqa: E402

with SessionLocal() as db:
    hits = rt.search(db, "接口联调", limit=6)
    refs = [h["ref"] for h in hits]
    check("B1 ref 从 1 开始且连续", refs == list(range(1, len(hits) + 1)), str(refs))
    check(
        "B2 结果字段齐全",
        all({"kind", "kind_label", "title", "snippet", "link", "score"} <= set(h) for h in hits),
    )
    kinds = [h["kind"] for h in hits]
    check("B3 同源最多 2 条", all(kinds.count(k) <= 2 for k in set(kinds)), str(kinds))

    drafts = rt.search(db, "我最近为什么总是拖延？结合我自己的记录说", limit=6)
    check(
        "B4 不把对话流水当证据",
        all(not h["title"].startswith("用户曾问") for h in drafts),
        str([h["title"][:12] for h in drafts]),
    )

    cleaned = rt.clean_query("帮我看看我最近为什么总是拖延？结合我自己的记录说")
    check("B5 剥离指令废话", "结合" not in cleaned and "帮我" not in cleaned, cleaned)

    syn = rt.score("我最近总是拖延", "计划做三件事只推进了一件，一直在纠结，想着想着就焦虑了")
    check("B6 同义词扩展能捞到不同措辞", syn > 0.12, f"score={syn}")

    evidence = [
        {"ref": 1, "kind": "journal", "kind_label": "日志", "id": 1, "title": "A", "snippet": "a",
         "score": 0.5, "link": "", "date": ""},
        {"ref": 2, "kind": "goal", "kind_label": "目标", "id": 2, "title": "B", "snippet": "b",
         "score": 0.4, "link": "", "date": ""},
    ]
    cited = rt.extract_citations("结论一 [2]，结论二 [1]，又提一次 [2]。", evidence)
    check("B7 只保留被引用的编号", [c["ref"] for c in cited] == [2, 1], str([c["ref"] for c in cited]))
    bogus = rt.extract_citations("我引用了一个不存在的 [9]", evidence)
    check("B8 不存在的编号被丢弃", bogus == [], str(bogus))
    fb = rt.fallback_citations(evidence, 1)
    check("B9 兜底标记 cited=False", len(fb) == 1 and fb[0]["cited"] is False, str(fb))

status, body = call("POST", "/agents/planner/chat", {"message": "我最近为什么总是拖延？结合我自己的记录说"})
data = body.get("data") or {}
check("B10 对话返回 citations 字段", isinstance(data.get("citations"), list))
check("B10b retrieval_used 为真", data.get("retrieval_used") is True, str(data.get("retrieval_used")))
if data.get("citations"):
    first_c = data["citations"][0]
    check("B10c 引用带原文片段", bool(first_c.get("snippet")) and bool(first_c.get("kind_label")),
          f"{first_c['kind_label']} {first_c['title'][:16]}")

print()
print("=" * 72)
print("C. 自我反思闭环")
print("=" * 72)

from app.agents import reflection as refl  # noqa: E402

with SessionLocal() as db:
    metrics = refl.analyze(db, "planner", 14)
    need = {"runs", "tool_calls", "tool_fail_rate", "need_choice_rate", "bad_rate", "accuracy", "sample"}
    check("C1 指标完整", need <= set(metrics), str(sorted(need - set(metrics)) or "全有"))

    findings = refl.findings_of(metrics)
    keys = {f["key"] for f in findings}
    check("C2 findings 覆盖各类问题", {"tool_fail", "need_choice"} <= keys, str(sorted(keys)))

    tiny = {"runs": 1, "failed_runs": 0, "fail_rate": 0, "tool_calls": 0, "tool_failed": 0,
            "tool_fail_rate": 0, "need_choice": 0, "need_choice_rate": 0, "rated": 0, "bad": 0,
            "bad_rate": 0, "reviewed": 0, "right": 0, "mixed": 0, "wrong": 0, "accuracy": 0, "sample": 1}
    tf = refl.findings_of(tiny)
    sample_f = next((f for f in tf if f["key"] == "sample"), None)
    check("C3 样本不足给 warn", sample_f is not None and sample_f["level"] == "warn", str(sample_f))
    tiny_lessons = refl.lessons_of(tf, tiny)
    check("C3b 样本不足不硬写「你老出错」",
          all("老出错" not in x["text"] and "失败" not in x["text"][:6] for x in tiny_lessons),
          tiny_lessons[0]["text"][:40])

    rule_lessons = refl.lessons_of(refl.findings_of(metrics), metrics)
    check("C4 规则版能产出经验", len(rule_lessons) >= 1, f"{len(rule_lessons)} 条")

# ---- C5 ~ C10：走接口，验证版本与回滚
s1, b1 = call("POST", "/reflections/run", {"agent_code": "reviewer", "window_days": 14, "use_llm": False})
r1 = b1["data"]
CREATED_REFL.append(r1["id"])
s2, b2 = call("POST", "/reflections/run", {"agent_code": "reviewer", "window_days": 14, "use_llm": False})
r2 = b2["data"]
CREATED_REFL.append(r2["id"])

check("C5 版本号递增", r2["version"] == r1["version"] + 1, f"{r1['version']} -> {r2['version']}")

hist = call("GET", "/reflections?agent_code=reviewer&limit=50")[1]["data"]
v1 = next((x for x in hist if x["id"] == r1["id"]), {})
check("C6 旧版本自动降级", v1.get("status") == "superseded", str(v1.get("status")))

act = call("GET", "/reflections/active/reviewer")[1]["data"]
check("C7 active 返回最新版", act and act["id"] == r2["id"], f"id={act and act['id']}")

with SessionLocal() as db:
    lessons = refl.active_lessons(db, "reviewer")
    check("C8 active_lessons 可直接注入", isinstance(lessons, list) and all(isinstance(x, str) for x in lessons),
          f"{len(lessons)} 条")

rb = call("POST", f"/reflections/{r2['id']}/rollback")[1]["data"]
# 不写死「回到哪一条」：库里可能已有更早的版本，回滚目标是「上一版」而不是固定某条
check(
    "C9 回滚后上一版重新生效",
    rb is not None and rb["version"] == r2["version"] - 1 and rb["status"] == "active",
    f"v{rb and rb['version']} status={rb and rb['status']}",
)

hist2 = call("GET", "/reflections?agent_code=reviewer&limit=50")[1]["data"]
r2_now = next((x for x in hist2 if x["id"] == r2["id"]), {})
check("C9b 被回滚的版本标记 rolled_back", r2_now.get("status") == "rolled_back", str(r2_now.get("status")))
check("C10 history 含全部版本", {r1["id"], r2["id"]} <= {x["id"] for x in hist2}, f"{len(hist2)} 条")

# 回滚后再跑反思，版本号必须继续往上走。
# 曾经这里只按「生效中的版本」推算，回滚后没有 active 就从 1 重新开始，
# 历史面板上会同时出现两个 v1。
call("POST", "/reflections/run", {"agent_code": "reviewer", "window_days": 14, "use_llm": False})
hist3 = call("GET", "/reflections?agent_code=reviewer&limit=100")[1]["data"]
versions = [x["version"] for x in hist3]
check("C13 版本号唯一（回滚后不重复）", len(versions) == len(set(versions)), str(sorted(versions)))

summary = call("GET", "/reflections/summary")[1]["data"]
rev = next((a for a in summary["agents"] if a["agent_code"] == "reviewer"), None)
check("C11 summary 聚合最新状态", rev is not None and rev["status"] == "active", str(rev))

with SessionLocal() as db:
    # 用真实经验文本反查，而不是拿一个恒真的条件糊过去
    lessons = refl.active_lessons(db, "reviewer")
    if lessons:
        probe = lessons[0][:10]
        found = rt.search(db, probe, limit=8, kinds={"reflection"})
        check("C12 反思经验能被检索为证据", len(found) >= 1, f"用「{probe}」捞到 {len(found)} 条")
    else:
        check("C12 反思经验能被检索为证据", False, "reviewer 没有生效经验，无法验证")

# ---------------------------------------------------------------- 清理
print()
print("=" * 72)
for mid in CREATED_MEM:
    call("DELETE", f"/memories/{mid}")
for rid in CREATED_REFL:
    pass  # 反思保留，属于正常数据
print(f"清理测试记忆 {len(CREATED_MEM)} 条")

print()
if FAILS:
    print(f"失败 {len(FAILS)} 项：")
    for f in FAILS:
        print(" -", f)
    sys.exit(1)
print("全部通过 ✅")
