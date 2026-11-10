"""P10 验证：E 记忆体检 + F 目标反推。

覆盖：
  E1. 体检报告结构：健康分 / 噪声 / 重复 / 矛盾四段齐全
  E2. 噪声识别：日报、周报、作战地图这类一次性产出能被挑出来
  E3. 矛盾识别：反义词对（不能/可以）判 high，纯否定差异判 low
  E4. 误报控制：「用户曾问：A」和「用户曾问：B」不能被判成矛盾
  E5. 重复聚类：三条一样的记忆只报一组，不是三组
  E6. 裁决 keep：保留一条、归档其余，归档后不再出现在活跃列表
  E7. 裁决 merge：原条目全部退场，只留一条合并结果
  E8. 一键清理噪声：数量下降、健康分上升
  E9. 进度快照：同一件事的历次数字聚成一组，只留最新，且不算重复
  F1. 目标反推：生成 pending 计划，不动数据
  F2. 计划结构：create_goal 打头，任务带 link_goal，含 create_habit
  F3. 确认执行：目标/任务/习惯全部落地，任务挂到新目标下
  F4. 整体撤销：三类数据全部回滚
  F5. 模板降级：use_llm=false 也能出完整计划
  F6. 非法输入：过短目标返回 422
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
TEMP_MEM: list[int] = []
TEMP_PLAN: list[int] = []


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or "{}")


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'OK  ' if ok else 'FAIL'} {label}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILS.append(label)


def counts() -> dict:
    return call("GET", "/backup/summary")[1]["data"]["counts"]


def add_memory(content: str, agent: str = "guardian", importance: float = 0.85) -> int:
    status, body = call(
        "POST", "/memories", {"content": content, "agent_code": agent, "importance": importance}
    )
    assert status == 200, body
    mid = body["data"]["id"]
    TEMP_MEM.append(mid)
    return mid


def health() -> dict:
    return call("GET", "/memories/health")[1]["data"]


print("=" * 70)
print(" E1. 体检报告结构")
print("=" * 70)
report = health()
check(
    "五个字段齐全",
    all(
        k in report
        for k in ("health_score", "noise", "snapshots", "duplicates", "conflicts")
    ),
    f"健康分 {report['health_score']}",
)
check("健康分在 0-100", 0 <= report["health_score"] <= 100, str(report["health_score"]))
check("摘要能读", isinstance(report["summary"], str) and len(report["summary"]) > 4, report["summary"])

print()
print("=" * 70)
print(" E2. 噪声识别")
print("=" * 70)
# 上一轮验证可能已经把噪声清干净了，这里造两条保证有样本
add_memory("今日建议（验证用）：先把今天最重要的一件事做完", agent="reviewer")
add_memory("本周复盘（验证用）：完成 3 项，逾期 1 项", agent="reviewer")
report = health()
noise_reasons = " ".join(n["reason"] for n in report["noise"])
check("挑出了日报/周报类噪声", len(report["noise"]) > 0, f"{len(report['noise'])} 条")
check(
    "原因写得具体",
    "一次性产出" in noise_reasons or "报告" in noise_reasons,
    noise_reasons[:40],
)

print()
print("=" * 70)
print(" E3. 矛盾识别")
print("=" * 70)
a = add_memory("我膝盖有伤，不能跑步")
b = add_memory("我膝盖好了，现在可以跑步了")
report = health()
hit = [
    c
    for c in report["conflicts"]
    if {c["a"]["id"], c["b"]["id"]} == {a, b}
]
check("反义词对被检出", bool(hit), hit[0]["reason"] if hit else "没检出")
check("判为 high 置信", bool(hit) and hit[0]["level"] == "high", hit[0]["level"] if hit else "-")

c1 = add_memory("我不喜欢喝咖啡")
c2 = add_memory("我每天必须喝咖啡")
report = health()
hit2 = [c for c in report["conflicts"] if {c["a"]["id"], c["b"]["id"]} == {c1, c2}]
check("否定差异被检出", bool(hit2), hit2[0]["reason"] if hit2 else "没检出")
check("判为 low 置信", bool(hit2) and hit2[0]["level"] == "low", hit2[0]["level"] if hit2 else "-")

print()
print("=" * 70)
print(" E4. 误报控制")
print("=" * 70)
d1 = add_memory("用户曾问：我还有哪些没做", agent="planner")
d2 = add_memory("用户曾问：完成写", agent="planner")
report = health()
false_pair = [
    c for c in report["conflicts"] if {c["a"]["id"], c["b"]["id"]} == {d1, d2}
]
check("同前缀不同问题不判矛盾", not false_pair, "误报" if false_pair else "未误报")

print()
print("=" * 70)
print(" E5. 重复聚类")
print("=" * 70)
e1 = add_memory("测试重复：每周三晚上固定复盘一次")
e2 = add_memory("测试重复：每周三晚上固定复盘一次。")
e3 = add_memory("测试重复：每周三晚上固定复盘一次！")
report = health()
groups = [g for g in report["duplicates"] if g["keep"]["id"] in (e1, e2, e3)]
check("三条同内容聚成一组", len(groups) == 1, f"{len(groups)} 组")
check("组内 size=3", bool(groups) and groups[0]["size"] == 3, str(groups[0]["size"]) if groups else "-")

print()
print("=" * 70)
print(" E6. 裁决 keep")
print("=" * 70)
status, body = call(
    "POST",
    "/memories/health/resolve",
    {"action": "keep", "keep_id": e1, "drop_ids": [e2, e3]},
)
check("接口返回 200", status == 200, body.get("message", ""))
check("归档 2 条", body.get("data", {}).get("archived") == 2, str(body.get("data")))
active_ids = {m["id"] for m in call("GET", "/memories?limit=200")[1]["data"]}
check("保留项还在", e1 in active_ids)
check("丢弃项已不在活跃列表", e2 not in active_ids and e3 not in active_ids)

print()
print("=" * 70)
print(" E7. 裁决 merge")
print("=" * 70)
m1 = add_memory("测试合并：我偏好早上写代码")
m2 = add_memory("测试合并：我偏好早上写代码，思路最清楚")
status, body = call(
    "POST",
    "/memories/health/resolve",
    {"action": "merge", "keep_id": m1, "drop_ids": [m2], "merged": "测试合并：我偏好早上写代码，思路最清楚"},
)
created = (body.get("data") or {}).get("created") or {}
check("接口返回 200", status == 200, body.get("message", ""))
check("归档 2 条原条目", body.get("data", {}).get("archived") == 2, str(body.get("data", {}).get("archived")))
active_ids = {m["id"] for m in call("GET", "/memories?limit=200")[1]["data"]}
check("原条目都退场", m1 not in active_ids and m2 not in active_ids)
check("新记忆已生成", bool(created.get("id")), str(created.get("id")))
if created.get("id"):
    TEMP_MEM.append(created["id"])

print()
print("=" * 70)
print(" E8. 一键清理噪声")
print("=" * 70)
before = health()
status, body = call("POST", "/memories/cleanup")
check("接口返回 200", status == 200, body.get("message", ""))
after = health()
check("噪声数量下降", len(after["noise"]) < len(before["noise"]), f"{len(before['noise'])} → {len(after['noise'])}")
check("健康分上升", after["health_score"] > before["health_score"], f"{before['health_score']} → {after['health_score']}")

print()
print("=" * 70)
print(" E9. 进度快照（同一件事的历次数字）")
print("=" * 70)
s1 = add_memory("验证快照：当前主线 30 天速通 Python · 进度 41%")
s2 = add_memory("验证快照：当前主线 30 天速通 Python · 进度 58%")
s3 = add_memory("验证快照：当前主线 30 天速通 Python · 进度 77%")
report = health()
snap_groups = [g for g in report["snapshots"] if g["keep"]["id"] in (s1, s2, s3)]
check("三条快照聚成一组", len(snap_groups) == 1, f"{len(snap_groups)} 组")
check(
    "组内 size=3",
    bool(snap_groups) and snap_groups[0]["size"] == 3,
    str(snap_groups[0]["size"]) if snap_groups else "-",
)
check(
    "留下的是最新那条",
    bool(snap_groups) and snap_groups[0]["keep"]["id"] == s3,
    str(snap_groups[0]["keep"]["id"]) if snap_groups else "-",
)
check(
    "快照没被算成重复",
    not any(g["keep"]["id"] in (s1, s2, s3) for g in report["duplicates"]),
    f"重复组 {len(report['duplicates'])} 个，均不含快照",
)
status, body = call("POST", "/memories/cleanup?scope=snapshot")
check("一键清快照返回 200", status == 200, body.get("message", ""))
check("至少归档 2 条", (body.get("data", {}).get("archived") or 0) >= 2, str(body.get("data")))
active_ids = {m["id"] for m in call("GET", "/memories?limit=200")[1]["data"]}
check("最新那条还在", s3 in active_ids)
check("旧快照已归档", s1 not in active_ids and s2 not in active_ids)

print()
print("=" * 70)
print(" F1. 目标反推生成计划")
print("=" * 70)
snap = counts()
status, body = call(
    "POST",
    "/goals/decompose",
    {"title": "验证用：两个月内跑完 10 公里", "target_date": "2027-01-04"},
)
plan = body.get("data") or {}
if plan.get("id"):
    TEMP_PLAN.append(plan["id"])
check("接口返回 200", status == 200, body.get("message", ""))
check("状态是 pending", plan.get("status") == "pending", str(plan.get("status")))
now = counts()
check(
    "没有动数据",
    (now["goals"], now["tasks"], now["habits"]) == (snap["goals"], snap["tasks"], snap["habits"]),
    f"{snap['goals']}/{snap['tasks']}/{snap['habits']} 未变",
)

print()
print("=" * 70)
print(" F2. 计划结构")
print("=" * 70)
steps = plan.get("steps") or []
tools = [s["tool"] for s in steps]
check("第一步是 create_goal", bool(tools) and tools[0] == "create_goal", tools[0] if tools else "-")
check("包含 create_task", "create_task" in tools, str(len([t for t in tools if t == 'create_task'])) + " 个")
check("包含 create_habit", "create_habit" in tools, str(len([t for t in tools if t == 'create_habit'])) + " 个")
check(
    "任务带 link_goal 占位",
    all(s["args"].get("link_goal") for s in steps if s["tool"] == "create_task"),
    "全部带占位",
)
check("步骤数在 3-10 之间", 3 <= len(steps) <= 10, str(len(steps)))

print()
print("=" * 70)
print(" F3. 确认执行")
print("=" * 70)
snap = counts()
status, body = call("POST", f"/plans/{plan['id']}/execute")
res = body.get("data") or {}
check("执行成功", status == 200 and res.get("failed") == 0, f"成功 {res.get('executed')} 失败 {res.get('failed')}")
after = counts()
check("目标 +1", after["goals"] == snap["goals"] + 1, f"{snap['goals']} → {after['goals']}")
check("任务增加", after["tasks"] > snap["tasks"], f"{snap['tasks']} → {after['tasks']}")
check("习惯增加", after["habits"] > snap["habits"], f"{snap['habits']} → {after['habits']}")

goals = call("GET", "/goals")[1]["data"]
new_goal = max(goals, key=lambda g: g["id"])
check("任务挂到了新目标下", new_goal["task_total"] > 0, f"目标 #{new_goal['id']} 有 {new_goal['task_total']} 个任务")

print()
print("=" * 70)
print(" F4. 整体撤销")
print("=" * 70)
status, body = call("POST", f"/plans/{plan['id']}/undo")
check("撤销返回 200", status == 200, body.get("message", ""))
restored = counts()
check(
    "三类数据全部回滚",
    (restored["goals"], restored["tasks"], restored["habits"])
    == (snap["goals"], snap["tasks"], snap["habits"]),
    f"{restored['goals']}/{restored['tasks']}/{restored['habits']}",
)
check("计划状态 undone", call("GET", f"/plans/{plan['id']}")[1]["data"]["status"] == "undone")

print()
print("=" * 70)
print(" F5. 模板降级")
print("=" * 70)
status, body = call(
    "POST", "/goals/decompose", {"title": "验证用：半年内把存款提到 10 万", "use_llm": False}
)
plan2 = body.get("data") or {}
if plan2.get("id"):
    TEMP_PLAN.append(plan2["id"])
    call("POST", f"/plans/{plan2['id']}/cancel")
check("无模型也能出计划", status == 200 and len(plan2.get("steps") or []) >= 3, str(len(plan2.get("steps") or [])))
check("摘要标明模板拆解", "模板" in (plan2.get("summary") or ""), plan2.get("summary", "")[:40])
check("领域判为财务", "finance" in (plan2.get("summary") or ""), plan2.get("summary", "")[:40])

print()
print("=" * 70)
print(" F6. 非法输入")
print("=" * 70)
status, _ = call("POST", "/goals/decompose", {"title": "a"})
check("过短目标返回 422", status == 422, str(status))
status, _ = call("POST", "/goals/decompose", {"title": "验证用：随便一个目标", "domain": "unknown"})
check("未知领域不报错（回退推断）", status == 200, str(status))
if status == 200:
    tmp = call("GET", "/plans?limit=1")[1]["data"][0]
    call("POST", f"/plans/{tmp['id']}/cancel")

print()
print("=" * 70)
print(" 清理")
print("=" * 70)
for mid in TEMP_MEM:
    call("DELETE", f"/memories/{mid}")
for pid in TEMP_PLAN:
    call("POST", f"/plans/{pid}/cancel")
print(f"     删除测试记忆 {len(TEMP_MEM)} 条 · 清理计划 {len(TEMP_PLAN)} 份")

print()
print("=" * 70)
if FAILS:
    print(f" 失败 {len(FAILS)} 项：")
    for f in FAILS:
        print("   -", f)
else:
    print(" 全部通过 ✅")
print("=" * 70)
