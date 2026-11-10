"""P8 验证：C 计划 → 确认 → 批量执行 → 整体撤销。

覆盖：
  C1. 计划生成：只收写工具、最多 8 步、状态 pending、不动数据
  C2. 待确认期间拦住模型：催办也不许偷跑、不重复提计划
  C3. 确认执行：逐步回填结果、数据真的变了、整份计划一条 AgentRun
  C4. 整体撤销：逆序回滚、数据复原、状态 undone
  C5. 取消：什么都不改
  C6. 非法操作：重复执行 / 重复取消返回 422，不存在的计划返回 404
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
TASKS: list[int] = []


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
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


def tasks() -> list[dict]:
    return call("GET", "/tasks?limit=300")[1]["data"]


def find_task(tid: int) -> dict | None:
    return next((t for t in tasks() if t["id"] == tid), None)


def purge(prefix: str) -> int:
    gone = 0
    for t in tasks():
        if t["title"].startswith(prefix):
            call("DELETE", f"/tasks/{t['id']}")
            gone += 1
    return gone


def cleanup_plans() -> int:
    """把上次没跑完的待确认计划取消掉，避免干扰本次判定。"""
    n = 0
    for p in call("GET", "/plans?status=pending&limit=100")[1]["data"]:
        call("POST", f"/plans/{p['id']}/cancel")
        n += 1
    return n


gone = purge("计划验证")
if gone:
    print(f"     清掉上次残留任务 {gone} 个")
dropped = cleanup_plans()
if dropped:
    print(f"     取消上次残留计划 {dropped} 份")

# 造两个已知状态的任务，作为计划的作用对象
_, r = call("POST", "/tasks", {"title": "计划验证甲", "priority": 1, "due_date": "2026-11-01"})
TASKS.append(r["data"]["id"])
_, r = call("POST", "/tasks", {"title": "计划验证乙", "priority": 4, "due_date": "2026-11-02"})
TASKS.append(r["data"]["id"])
A, B = TASKS
print(f"     建了 2 个测试任务：甲={A} 乙={B}")

print()
print("=" * 70)
print(" C1. 多步写操作先出计划，不动数据")
print("=" * 70)

status, r = call(
    "POST",
    "/agents/planner/chat",
    {
        "message": "帮我把计划验证甲挪到 11-20，把计划验证乙降到 P4，"
        "再建一个「计划验证丙」截止 11-25 的任务"
    },
)
data = r["data"]
acts = data["actions"]
plan_act = next((a for a in acts if a["name"] == "propose_plan"), None)
check("多步请求先给计划而不是直接动手", plan_act is not None, f"actions={[a['name'] for a in acts]}")
check("这一轮没有直接写数据", all(a["name"] in ("list_tasks", "propose_plan") for a in acts), str([a["name"] for a in acts]))

plan_id = int(((plan_act or {}).get("after") or {}).get("plan_id") or 0)
check("计划有 id", plan_id > 0, f"plan_id={plan_id}")

if plan_id:
    _, pr = call("GET", f"/plans/{plan_id}")
    plan = pr["data"]
    check("状态是待确认", plan["status"] == "pending", plan["status"])
    check("步骤数合理（1~8）", 1 <= len(plan["steps"]) <= 8, f"{len(plan['steps'])} 步")
    check("步骤里没有读工具", all(s["tool"] not in ("list_tasks", "propose_plan") for s in plan["steps"]), str([s["tool"] for s in plan["steps"]]))
    check("每步都带描述", all(s.get("desc") for s in plan["steps"]))
    check("计划挂在真实 Agent 上", bool(plan.get("agent_name")), plan.get("agent_name", ""))

check("确认前数据没被动", find_task(A)["due_date"] == "2026-11-01", find_task(A)["due_date"])
check("确认前没建出新任务", not any(t["title"].startswith("计划验证丙") for t in tasks()))

print()
print("=" * 70)
print(" C2. 待确认期间催办也不许偷跑")
print("=" * 70)

conv_id = data["conversation_id"]
_, r2 = call(
    "POST",
    "/agents/planner/chat",
    {"message": "别问了，你直接改就行", "conversation_id": conv_id},
)
acts2 = r2["data"]["actions"]
check("催办时没有产生任何写动作", all(a["name"] not in ("reschedule_task", "set_priority", "create_task") for a in acts2), str([a["name"] for a in acts2]))
check("也没有再堆一份重复计划", not any(a["name"] == "propose_plan" for a in acts2), str([a["name"] for a in acts2]))
check("催办后数据仍未变", find_task(A)["due_date"] == "2026-11-01", find_task(A)["due_date"])
check("回复里让用户去点确认", "确认" in r2["data"]["reply"]["content"], r2["data"]["reply"]["content"][:40])

print()
print("=" * 70)
print(" C3. 确认后批量执行")
print("=" * 70)

status, er = call("POST", f"/plans/{plan_id}/execute")
res = er["data"]
plan = res["plan"]
check("执行返回 200", status == 200, str(status))
check("全部步骤成功", res["failed"] == 0, f"成功 {res['executed']} 步 / 失败 {res['failed']} 步")
check("计划状态变成已执行", plan["status"] == "executed", plan["status"])
check("每步都回填了结果", all(s.get("ok") and s.get("summary") for s in plan["steps"]))
check("执行时间已记录", bool(plan["executed_at"]), str(plan["executed_at"])[:19])
check("整份计划只写一条执行记录", res["run_id"] > 0, f"run_id={res['run_id']}")

check("任务甲截止日真的改了", find_task(A)["due_date"] == "2026-11-20", find_task(A)["due_date"])
check("任务乙优先级降到 P4", find_task(B)["priority"] == 4, str(find_task(B)["priority"]))
made = [t for t in tasks() if t["title"].startswith("计划验证丙")]
check("新任务建出来了", len(made) == 1, str([t["id"] for t in made]))
TASKS.extend(t["id"] for t in made)

_, rr = call("GET", f"/runs?limit=50")
runs = [x for x in rr["data"] if (x.get("actions") or {}).get("plan_id") == plan_id]
check("执行记录能在执行历史里查到", bool(runs), f"{len(runs)} 条")
if runs:
    calls = runs[0]["actions"]["tool_calls"]
    check("记录里带每步 before/after", all("before" in c and "after" in c for c in calls), f"{len(calls)} 步")

print()
print("=" * 70)
print(" C4. 整体撤销（逆序回滚）")
print("=" * 70)

status, ur = call("POST", f"/plans/{plan_id}/undo")
check("撤销返回 200", status == 200, str(status))
check("撤销了全部步骤", ur["data"]["undone"] == res["executed"], f"撤销 {ur['data']['undone']} 步")

_, pr = call("GET", f"/plans/{plan_id}")
check("计划状态变成已撤销", pr["data"]["status"] == "undone", pr["data"]["status"])
check("任务甲截止日复原", find_task(A)["due_date"] == "2026-11-01", find_task(A)["due_date"])
check("新建的任务被收回", not any(t["title"].startswith("计划验证丙") for t in tasks()))

print()
print("=" * 70)
print(" C5. 取消计划什么都不改")
print("=" * 70)

_, r = call(
    "POST",
    "/agents/planner/chat",
    {"message": "把计划验证乙优先级改成 2，顺便再建一个「计划验证丁」的任务，最后把甲挪到 12-01"},
)
cancel_id = 0
for a in r["data"]["actions"]:
    if a["name"] == "propose_plan":
        cancel_id = int((a.get("after") or {}).get("plan_id") or 0)
check("又出了一份计划", cancel_id > 0, f"plan_id={cancel_id}")
if cancel_id:
    _, cr = call("POST", f"/plans/{cancel_id}/cancel")
    check("取消成功", cr["data"]["status"] == "cancelled", cr["data"]["status"])
    check("取消后数据没变", find_task(B)["priority"] == 4, str(find_task(B)["priority"]))
    check("取消后没建任务", not any(t["title"].startswith("计划验证丁") for t in tasks()))

print()
print("=" * 70)
print(" C6. 非法操作")
print("=" * 70)

status, _ = call("POST", f"/plans/{plan_id}/execute")
check("已撤销的计划不能再执行", status == 422, str(status))
status, _ = call("POST", f"/plans/{plan_id}/cancel")
check("已执行的计划不能取消", status == 422, str(status))
status, _ = call("GET", "/plans/999999")
check("不存在的计划返回 404", status == 404, str(status))
status, _ = call("GET", "/plans?limit=5")
check("计划列表可查", status == 200 and isinstance(_["data"], list), str(status))

print()
print("=" * 70)
print(" 清理")
print("=" * 70)
for p in call("GET", "/plans?status=pending&limit=100")[1]["data"]:
    call("POST", f"/plans/{p['id']}/cancel")
for tid in TASKS:
    call("DELETE", f"/tasks/{tid}")
print(f"     删除测试任务 {len(TASKS)} 个")

print()
print("=" * 70)
if FAILS:
    print(f" 失败 {len(FAILS)} 项：")
    for f in FAILS:
        print("  -", f)
else:
    print(" 全部通过 ✅")
print("=" * 70)
