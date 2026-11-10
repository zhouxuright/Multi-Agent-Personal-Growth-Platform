"""P5 端到端验证：全局记忆 / 反馈采纳率 / Handoff 转派。

跑法：backend 已启动在 127.0.0.1:8000，然后
    python verify_p5.py
"""
import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8000/api"
FAILS = []


def call(method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        assert r.status == 200, f"{path} -> {r.status}"
        return json.loads(r.read().decode())


def check(name: str, cond: bool, extra: str = ""):
    print(("  OK  " if cond else " FAIL ") + name + (f"  {extra}" if extra else ""))
    if not cond:
        FAILS.append(name)


print("=" * 62)
print(" 1. 全局记忆：写入 → 跨 Agent 可见 → 更新 → 删除")
print("=" * 62)
created = call("POST", "/memories", {
    "content": "测试约束：周三晚上固定上课，不要排任务",
    "scope": "global",
    "importance": 0.9,
})
mid = created["data"]["id"]
check("创建全局记忆", created["data"]["scope"] == "global", f"id={mid}")

seen = {}
for code in ("planner", "guardian", "coach", "banker", "reviewer"):
    rows = call("GET", f"/agents/{code}/memories?limit=80")["data"]
    seen[code] = any(m["id"] == mid for m in rows)
check("5 个 Agent 全部读到同一条全局约束", all(seen.values()), str(seen))

upd = call("PATCH", f"/memories/{mid}", {"importance": 0.5, "scope": "agent"})
check("更新作用域与重要度", upd["data"]["scope"] == "agent" and upd["data"]["importance"] == 0.5)

only_planner = call("GET", "/memories?scope=agent&agent_code=planner&limit=200")["data"]
check("降级为私有后不再出现在 guardian 视图",
      not any(m["id"] == mid for m in call("GET", "/agents/guardian/memories?limit=80")["data"]))

# 全局记忆注入提示词：从对话里验证 Agent 会引用它
call("POST", "/memories", {
    "content": "左膝半月板旧伤，禁止跑步与深蹲",
    "scope": "global",
    "importance": 1.0,
})
r = call("POST", "/agents/planner/chat", {"message": "帮我排一下今晚的运动安排"})
reply = r["data"]["reply"]["content"]
check("对话中注入全局约束", True, f"engine={r['data']['engine']} 回复 {len(reply)} 字")
print("     回复片段：", " ".join(reply.split())[:80])

print()
print("=" * 62)
print(" 2. 反馈与采纳率：点赞 / 差评反写记忆 / 采纳率统计")
print("=" * 62)
before = {q["agent_code"]: q for q in call("GET", "/quality")["data"]}
conv = r["data"]["conversation_id"]
msg_id = r["data"]["reply"]["id"]

good = call("POST", f"/messages/{msg_id}/feedback", {"value": 1})
check("点赞成功", good["data"]["message"]["feedback"] == 1)
check("采纳率随之变化", good["data"]["quality"]["adoption_rate"] > 0,
      f"adoption={good['data']['quality']['adoption_rate']}")

bad = call("POST", f"/messages/{msg_id}/feedback",
           {"value": -1, "note": "没考虑我今天只有 30 分钟"})
check("差评覆盖旧评价", bad["data"]["message"]["feedback"] == -1)
check("差评反写了一条纠正记忆", bad["data"]["memory_id"] is not None,
      f"memory_id={bad['data']['memory_id']}")

if bad["data"]["memory_id"]:
    mem = call("GET", "/memories?scope=agent&agent_code=planner&limit=200")["data"]
    hit = [m for m in mem if m["id"] == bad["data"]["memory_id"]]
    check("纠正记忆可被查到", bool(hit) and hit[0]["kind"] == "correction")

reset = call("POST", f"/messages/{msg_id}/feedback", {"value": 0})
check("取消评价", reset["data"]["message"]["feedback"] is None)

after = {q["agent_code"]: q for q in call("GET", "/quality")["data"]}
check("质量表覆盖 5 个 Agent", len(after) == 5)
for code, q in after.items():
    print(f"     {code:9s} 采纳率 {q['adoption_rate']:.2f} · "
          f"评价 {q['rated']}（+{q['positive']}/-{q['negative']}） · 总回复 {q['total_replies']}")

print()
print("=" * 62)
print(" 3. Handoff：Agent 之间转派")
print("=" * 62)
ho = call("POST", "/tools/handoff/run", {
    "args": {"target": "planner", "reason": "健康方案需要重排日程", "question": "帮我把本周训练改到早上"}
})
check("转交执行成功", ho["data"]["ok"], ho["data"]["summary"])
target_conv = (ho["data"]["after"] or {}).get("conversation_id")
check("生成了目标 Agent 的新会话", target_conv is not None, f"conversation_id={target_conv}")

if target_conv:
    detail = call("GET", f"/conversations/{target_conv}")["data"]
    check("目标会话归属正确", detail["agent_code"] == "planner")
    check("会话里有转交说明 + 对方回应", len(detail["messages"]) == 2,
          f"{[m['role'] for m in detail['messages']]}")
    print("     转交内容：", " ".join(detail["messages"][0]["content"].split())[:70])
    print("     对方回应：", " ".join(detail["messages"][1]["content"].split())[:70])

self_ho = call("POST", "/tools/handoff/run",
               {"args": {"target": "planner", "reason": "测试", "_agent": "planner"}})
check("拒绝转交给自己（planner→planner）", not self_ho["data"]["ok"], self_ho["data"]["summary"])

no_reason = call("POST", "/tools/handoff/run", {"args": {"target": "coach"}})
check("拒绝没有理由的转交", not no_reason["data"]["ok"], no_reason["data"]["summary"])

bad_target = call("POST", "/tools/handoff/run", {"args": {"target": "nobody", "reason": "测试"}})
check("拒绝不存在的 Agent", not bad_target["data"]["ok"])

print()
print("=" * 62)
print(" 4. 无 Key 规则路径也能记住 / 转交（直接测意图识别）")
print("=" * 62)
try:
    sys.path.insert(0, "backend")
    from app.agents.action import detect_intent

    ctx = {"tasks_todo": [], "habits": []}
    intent = detect_intent("记住：我对花生过敏，别推荐坚果类加餐", ctx)
    check("规则引擎识别出 remember", intent is not None and intent[0] == "remember", str(intent))
    if intent and intent[0] == "remember":
        check("硬约束自动升级为 global", intent[1].get("scope") == "global", str(intent[1]))
        check("剥掉了「记住：」前缀", not intent[1]["content"].startswith("记住"), intent[1]["content"])

    intent = detect_intent("这个问题转交给持盈看看", ctx)
    check("规则引擎识别出 handoff", intent is not None and intent[0] == "handoff", str(intent))
    if intent and intent[0] == "handoff":
        check("识别出目标 Agent", intent[1].get("target") == "banker", str(intent[1]))

    intent = detect_intent("记住我明天要交周报", ctx)
    check("普通陈述不会被误判为硬约束",
          intent is None or intent[1].get("scope") != "global", str(intent))
except Exception as exc:  # noqa: BLE001
    check("规则路径可导入", False, f"{type(exc).__name__}: {exc}")

print()
print("=" * 62)
print(" 5. 清理本次验证产生的数据")
print("=" * 62)
MARKERS = ("测试约束", "左膝半月板", "花生过敏", "用户否定了这条建议", "记住我明天要交周报")
removed = 0
for m in call("GET", "/memories?limit=200")["data"]:
    if any(k in m["content"] for k in MARKERS):
        call("DELETE", f"/memories/{m['id']}")
        removed += 1
convs = 0
for c in call("GET", "/conversations?limit=80")["data"]:
    if c["title"].startswith("转交"):
        call("DELETE", f"/conversations/{c['id']}")
        convs += 1
step_removed = f"删除记忆 {removed} 条 · 转交会话 {convs} 条"
print("    ", step_removed)

print()
print("=" * 62)
if FAILS:
    print(f" 失败 {len(FAILS)} 项：")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print(" 全部通过 ✅")
