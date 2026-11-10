"""P6 回归：代码审查发现的 4 个真问题的验证脚本。

每个用例都对应一个「修复前会失败、修复后必须通过」的断言：
  1. 目标进度两条路径（REST / Agent 工具）必须算出同一个数
  2. 雷达分只能用本领域的打卡算达成率（不能拿全部领域的总数当分子）
  3. 今日焦点分的任务分母只能是「今天该做的」，不能是全部历史任务
  4. 规则引擎的追问要承接上一轮（rule_reply 以前收了 history 却没用）
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
CREATED = {"tasks": [], "goals": [], "habits": []}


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


print("=" * 66)
print(" 1. 目标进度：REST 与 Agent 工具必须一致")
print("=" * 66)

_, r = call("POST", "/goals", {"title": "P6 一致性验证目标", "domain": "efficiency"})
goal_id = r["data"]["id"]
CREATED["goals"].append(goal_id)

for title in ("P6 任务甲", "P6 任务乙"):
    _, r = call("POST", "/tasks", {"title": title, "goal_id": goal_id, "priority": 2})
    CREATED["tasks"].append(r["data"]["id"])
t1, t2 = CREATED["tasks"]

# 走 Agent 工具完成第一个
_, r = call("POST", "/tools/complete_task/run", {"args": {"task_id": t1}})
check("工具路径完成 1/2", r["data"]["ok"], r["data"]["summary"])

_, r = call("GET", f"/goals/{goal_id}")
check("工具路径后进度 = 50", r["data"]["progress"] == 50, f"实际 {r['data']['progress']}")
check("未全部完成时目标仍 active", r["data"]["status"] == "active", r["data"]["status"])

# 走 REST 完成第二个
_, r = call("POST", f"/tasks/{t2}/complete")
check("REST 路径完成 2/2", r["data"]["task"]["status"] == "done")

_, r = call("GET", f"/goals/{goal_id}")
check("REST 路径后进度 = 100", r["data"]["progress"] == 100, f"实际 {r['data']['progress']}")
check(
    "全部完成时目标自动收口为 done",
    r["data"]["status"] == "done",
    r["data"]["status"],
)


print()
print("=" * 66)
print(" 2. 雷达分：达成率只能用本领域打卡")
print("=" * 66)

_, r = call("GET", "/dashboard/overview")
radar = {x["domain"]: x["score"] for x in r["data"]["radar"]}
print(f"     当前五维：{radar}")

sys.path.insert(0, "backend")
from app.database import SessionLocal  # noqa: E402
from app.models import Habit, HabitLog  # noqa: E402
from datetime import date, timedelta  # noqa: E402

with SessionLocal() as db:
    today = date.today()
    week_ago = today - timedelta(days=6)
    habits = db.query(Habit).all()
    logs = db.query(HabitLog).filter(HabitLog.checkin_date >= week_ago).all()

    checked = False
    for domain in ("knowledge", "health", "finance"):
        hs = [h for h in habits if h.domain == domain]
        if not hs:
            continue
        ids = {h.id for h in hs}
        own = len([l for l in logs if l.habit_id in ids])
        rate = own / (len(hs) * 7)
        # 分数上限 = 18 + 34 + 26 + 22 = 100，达成率不满时不可能拿满
        ceiling = 18 + 34 + 26 + 22 * rate
        got = radar.get(domain, 0)
        check(
            f"{domain} 分未超过理论上限",
            got <= ceiling + 1,
            f"实际 {got} / 上限 {ceiling:.0f}（真实达成率 {rate:.0%}）",
        )
        checked = True

    if not checked:
        print("  SKIP 没有可用于校验的习惯数据")


print()
print("=" * 66)
print(" 3. 焦点分：任务分母是「今天该做的」")
print("=" * 66)

_, r = call("GET", "/dashboard/overview")
today_stats = r["data"]["today"]
print(f"     今日统计：{today_stats}")
check("返回了 tasks_planned 字段", "tasks_planned" in today_stats)
check(
    "tasks_planned ≤ tasks_total（不是全部历史任务）",
    today_stats["tasks_planned"] <= today_stats["tasks_total"],
    f"{today_stats['tasks_planned']} vs {today_stats['tasks_total']}",
)
check(
    "tasks_planned ≥ 今日已完成数",
    today_stats["tasks_planned"] >= today_stats["tasks_done"],
    f"{today_stats['tasks_planned']} vs {today_stats['tasks_done']}",
)
check("焦点分在 0-100 之间", 0 <= today_stats["focus_score"] <= 100, str(today_stats["focus_score"]))


print()
print("=" * 66)
print(" 4. 规则引擎：追问要承接上一轮")
print("=" * 66)

from app.agents.context import build_context  # noqa: E402
from app.agents.conversation import rule_reply  # noqa: E402
from app.models import Message  # noqa: E402

with SessionLocal() as db:
    ctx = build_context(db, "")
    hist = [
        Message(conversation_id=1, role="user", content="为什么是这个顺序"),
        Message(conversation_id=1, role="assistant", content="### 排序依据\n\n第一项是「写接口」…"),
        Message(conversation_id=1, role="user", content="那第二个呢"),
    ]
    out = rule_reply("planner", ctx, "那第二个呢", hist)
    todo = ctx["tasks_todo"]
    check("追问「那第二个呢」被识别为承接", "第 2 项" in out, out.splitlines()[0])
    if len(todo) >= 2:
        check("承接内容指向真实的第二项", todo[1]["title"] in out, todo[1]["title"])

    out = rule_reply("planner", ctx, "继续", hist[:2])
    check("追问「继续」承接上一轮结论", "接着刚才" in out, out.splitlines()[0])

    out = rule_reply("planner", ctx, "那存钱呢", hist)
    check("新问题不被当成追问接管", "接着刚才" not in out, out.splitlines()[0][:30])

    out = rule_reply("planner", ctx, "那第二个呢", [])
    check("第一轮没有上文时不硬编序号", "第 2 项" not in out, out.splitlines()[0][:30])


print()
print("=" * 66)
print(" 清理")
print("=" * 66)
for tid in CREATED["tasks"]:
    call("DELETE", f"/tasks/{tid}")
for gid in CREATED["goals"]:
    call("DELETE", f"/goals/{gid}")
print(f"     删除任务 {len(CREATED['tasks'])} 个 · 目标 {len(CREATED['goals'])} 个")


print()
print("=" * 66)
if FAILS:
    print(f" 失败 {len(FAILS)} 项：")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print(" 全部通过 ✅")
