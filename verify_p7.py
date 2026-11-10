"""P7 验证：A 澄清式反问 + B 用户自定义自动化。

分两部分：
  A. 匹配到多个候选时，工具返回结构化选项，用户点一下就执行（且可撤销）
  B. 一句话建自动化规则，时间解析正确，到点判定准确，能立即运行并推送通知
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from datetime import datetime

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
TASKS: list[int] = []
RULES: list[int] = []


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


def purge(prefix: str) -> int:
    """清掉上一次没跑完留下的同名任务，保证脚本可以重复运行。"""
    _, r = call("GET", "/tasks?limit=300")
    gone = 0
    for t in r["data"]:
        if t["title"].startswith(prefix):
            call("DELETE", f"/tasks/{t['id']}")
            gone += 1
    return gone


cleaned = purge("澄清")
if cleaned:
    print(f"     清掉上次残留任务 {cleaned} 个")


print("=" * 70)
print(" A1. 匹配到多个任务时返回候选")
print("=" * 70)

for suffix in ("甲", "乙"):
    _, r = call("POST", "/tasks", {"title": f"澄清验证{suffix}", "priority": 2})
    TASKS.append(r["data"]["id"])
print(f"     建了 2 个相似任务：{TASKS}")

_, r = call("POST", "/agents/planner/chat", {"message": "完成澄清验证"})
data = r["data"]
actions = data["actions"]
choice = next((a for a in actions if a.get("need_choice")), None)
check("模糊指令不再由模型猜，改为返回候选", choice is not None, f"engine={data['engine']}")
if choice:
    labels = [o["label"] for o in choice["options"]]
    check("候选包含两个任务", len(labels) == 2, str(labels))
    check("候选带优先级/截止等辅助信息", bool(choice["options"][0].get("sub")), choice["options"][0].get("sub", ""))
    check("回复里说明需要确认", "确认" in data["reply"]["content"] or "选一个" in data["reply"]["content"])

print()
print("=" * 70)
print(" A2. 点选后执行，并且能撤销")
print("=" * 70)

if choice:
    picked = choice["options"][0]
    _, r = call("POST", "/tools/complete_task/run", {"args": {"task_id": picked["id"]}})
    done = r["data"]
    check("点选后执行成功", done["ok"], done["summary"])
    check("手动执行也留了执行记录", done.get("run_id") is not None, f"run_id={done.get('run_id')}")
    check("该动作可撤销", done.get("undoable") is True)

    if done.get("run_id") is not None:
        _, r = call("POST", f"/tools/undo/{done['run_id']}/{done['index']}")
        check("撤销成功", r["data"].get("undone") is True, r["data"]["summary"])

        _, r = call("GET", "/tasks?limit=200")
        row = next((t for t in r["data"] if t["id"] == picked["id"]), None)
        check("撤销后任务回到未完成", row and row["status"] != "done", row["status"] if row else "missing")

print()
print("=" * 70)
print(" A3. 只有一个候选时不必让用户点")
print("=" * 70)

_, r = call("POST", "/tasks", {"title": "澄清唯一候选丙", "priority": 3})
TASKS.append(r["data"]["id"])
_, r = call("POST", "/agents/planner/chat", {"message": "完成澄清唯一候选"})
acts = r["data"]["actions"]
uniq_choice = [a for a in acts if a.get("need_choice")]
done_acts = [a for a in acts if a["ok"] and a["name"] == "complete_task"]
check("唯一候选时直接执行而不是弹选项", not uniq_choice and bool(done_acts), f"actions={[a['name'] for a in acts]}")
if done_acts:
    call("POST", f"/tools/undo/{done_acts[0]['run_id']}/{done_acts[0]['index']}")

print()
print("=" * 70)
print(" A4. 习惯打卡不指定名字时列出全部")
print("=" * 70)

_, r = call("POST", "/tools/checkin_habit/run", {"args": {}})
hab = r["data"]
check("返回习惯候选", hab.get("need_choice") is True, f"候选 {len(hab.get('options') or [])} 个")
check("候选字段完整", bool(hab.get("options")) and "label" in hab["options"][0])

print()
print("=" * 70)
print(" B1. 一句话建规则：时间解析 + 自动选 Agent")
print("=" * 70)

cases = [
    ("每周日晚上 8 点帮我复盘这周", "每周日 20:00", "reviewer"),
    ("每天早上 7 点半提醒我今天最重要的一件事", "每天 07:30", None),
    ("每个工作日 9 点帮我排今天的优先级", "每个工作日 09:00", "planner"),
    ("每月 1 号 10 点检查上个月储蓄率", "每月 1 号 10:00", "banker"),
]
for text, expect_label, expect_agent in cases:
    status, r = call("POST", "/automations", {"text": text})
    ok = status == 200
    check(f"创建「{text[:16]}…」", ok, r.get("message", "") if not ok else "")
    if not ok:
        continue
    rule = r["data"]
    RULES.append(rule["id"])
    check(f"  时间解析 = {expect_label}", rule["schedule_label"] == expect_label, rule["schedule_label"])
    if expect_agent:
        check(f"  自动选中 {expect_agent}", rule["agent_code"] == expect_agent, rule["agent_code"])

print()
print("=" * 70)
print(" B2. 到点判定")
print("=" * 70)

sys.path.insert(0, "backend")
from app.agents.automation import is_due, parse_schedule  # noqa: E402
from app.models import Automation  # noqa: E402


def fake(**kw) -> Automation:
    rule = Automation(
        name="t", agent_code="planner", prompt="x", freq="daily",
        hour=8, minute=0, enabled=True, weekday=None, day_of_month=None, last_run_at=None,
    )
    for key, value in kw.items():
        setattr(rule, key, value)
    return rule


due_cases = [
    ("每天 08:00，现在 08:05", fake(), datetime(2026, 11, 4, 8, 5), True),
    ("每天 08:00，现在 07:59", fake(), datetime(2026, 11, 4, 7, 59), False),
    ("今天已跑过", fake(last_run_at=datetime(2026, 11, 4, 8, 1)), datetime(2026, 11, 4, 9, 0), False),
    ("已暂停", fake(enabled=False), datetime(2026, 11, 4, 9, 0), False),
    ("每周日 20:00，现在是周日", fake(freq="weekly", weekday=6, hour=20), datetime(2026, 11, 8, 20, 30), True),
    ("每周日 20:00，现在是周三", fake(freq="weekly", weekday=6, hour=20), datetime(2026, 11, 4, 20, 30), False),
    ("工作日 09:00，现在是周六", fake(freq="workday", hour=9), datetime(2026, 11, 7, 9, 30), False),
    ("工作日 09:00，现在是周三", fake(freq="workday", hour=9), datetime(2026, 11, 4, 9, 30), True),
    ("每月 1 号 09:00，现在 1 号", fake(freq="monthly", day_of_month=1, hour=9), datetime(2026, 12, 1, 9, 5), True),
    ("每月 1 号 09:00，现在 2 号", fake(freq="monthly", day_of_month=1, hour=9), datetime(2026, 12, 2, 9, 5), False),
]
for label, rule, now, expect in due_cases:
    check(label, is_due(rule, now) == expect, f"期望 {expect}")

print()
print("=" * 70)
print(" B3. 开关 / 立即运行 / 通知 / 删除")
print("=" * 70)

if RULES:
    rid = RULES[0]
    _, r = call("PATCH", f"/automations/{rid}", {"enabled": False})
    check("可以暂停", r["data"]["enabled"] is False)
    _, r = call("PATCH", f"/automations/{rid}", {"enabled": True})
    check("可以恢复", r["data"]["enabled"] is True)

    _, before = call("GET", "/notifications?limit=50")
    before_count = len(before["data"])

    _, r = call("POST", f"/automations/{rid}/run")
    run = r["data"]
    check("立即运行返回 success", run["status"] == "success", run.get("output", "")[:40])
    check("产生了输出", len(run.get("output", "")) > 30, f"{len(run.get('output',''))} 字")

    _, after = call("GET", "/notifications?limit=50")
    check(
        "结果推送到了通知中心",
        len(after["data"]) > before_count,
        f"{before_count} → {len(after['data'])}",
    )

    _, r = call("GET", "/automations")
    row = next((x for x in r["data"] if x["id"] == rid), None)
    check("运行次数 +1", row and row["run_count"] >= 1, str(row["run_count"] if row else None))
    check("记录了上次运行时间", bool(row and row["last_run_at"]))

print()
print("=" * 70)
print(" B4. 非法输入")
print("=" * 70)

status, r = call("POST", "/automations", {"text": "帮我复盘这周"})
check("没有时间表达时拒绝创建", status == 422, str(status))

status, r = call("POST", "/automations", {"text": "每天 8 点"})
check("没有具体任务时拒绝创建", status == 422, str(status))

print()
print("=" * 70)
print(" 清理")
print("=" * 70)
for rid in RULES:
    call("DELETE", f"/automations/{rid}")
for tid in TASKS:
    call("DELETE", f"/tasks/{tid}")
print(f"     删除规则 {len(RULES)} 条 · 任务 {len(TASKS)} 个")

print()
print("=" * 70)
if FAILS:
    print(f" 失败 {len(FAILS)} 项：")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print(" 全部通过 ✅")
