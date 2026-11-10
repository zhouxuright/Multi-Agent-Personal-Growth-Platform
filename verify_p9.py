"""P9 验证：D 多 Agent 分工求解 + 全量接口冒烟。

  D1. 花名册：5 位 Agent 各自负责哪一块
  D2. 选人：按问题自动配 2-3 位，财务问题必须叫上持盈
  D3. 会诊：成员观点互不重复、汇总非空、留执行记录
  D4. 手动指定成员：用户点谁就叫谁，主责必须在场
  D5. 边界：空问题 422、超长问题 422
  S.  冒烟：所有只读接口全部 200
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import quote

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []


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


print("=" * 70)
print(" D1. 花名册")
print("=" * 70)

status, r = call("GET", "/team/roster")
rows = r["data"]
check("花名册可查", status == 200 and len(rows) == 5, f"{len(rows)} 位")
check("每位都标了负责视角", all(x.get("angle") for x in rows), str([x["angle"] for x in rows]))
check("字段完整（名字/角色/emoji）", all(x.get("name") and x.get("role") and x.get("emoji") for x in rows))

print()
print("=" * 70)
print(" D2. 自动选人")
print("=" * 70)

_, r = call("GET", "/team/preview?question=" + quote("这个月储蓄率太低了，钱都花哪了"))
codes = [m["code"] for m in r["data"]["members"]]
check("财务问题会叫上持盈", "banker" in codes, str(codes))
check("成员数在 2~3 之间", 2 <= len(codes) <= 3, str(len(codes)))
check("给了选人理由", bool(r["data"]["reason"]), r["data"]["reason"][:40])

_, r = call("GET", "/team/preview?question=" + quote("最近总熬夜，白天没精神"))
codes2 = [m["code"] for m in r["data"]["members"]]
check("健康问题会叫上守夜", "guardian" in codes2, str(codes2))

print()
print("=" * 70)
print(" D3. 会诊出结果")
print("=" * 70)

status, r = call(
    "POST", "/team/solve", {"question": "我最近总是熬夜，钱也花得凶，学习落下了，该怎么办"}
)
d = r["data"]
members = d["members"]
check("会诊返回 200", status == 200, str(status))
check("2~3 位成员各说了一段", 2 <= len(members) <= 3, f"{len(members)} 位")
check("每段都不是空的", all(len(m["reply"]) > 40 for m in members), str([len(m["reply"]) for m in members]))
check("每位标了自己的视角", all(m["angle"] for m in members), str([m["angle"] for m in members]))
check("视角不重复", len({m["angle"] for m in members}) == len(members), str([m["angle"] for m in members]))
check("汇总方案不是空壳", len(d["synthesis"]) > 120, f"{len(d['synthesis'])} 字")
check("汇总带小标题结构", d["synthesis"].count("#") >= 3, f"{d['synthesis'].count('#')} 个标题")
check("记了主责 Agent", d["primary"] in [m["code"] for m in members], d["primary"])
check("留了执行记录", (d["run_id"] or 0) > 0, f"run_id={d['run_id']}")

# 观点要真的互补，不是三段同义复述
heads = {m["reply"][:24] for m in members}
check("三段开头不雷同", len(heads) == len(members), f"{len(heads)} 种")

_, r = call("GET", "/team/runs?limit=5")
runs = r["data"]
check("历史会诊可回看", bool(runs) and runs[0]["question"], f"{len(runs)} 条")
check("历史里带成员观点", bool(runs[0]["members"]), f"{len(runs[0]['members'])} 位")

print()
print("=" * 70)
print(" D4. 手动指定成员")
print("=" * 70)

status, r = call(
    "POST",
    "/team/solve",
    {"question": "要不要报那个课", "agents": ["banker", "coach"]},
)
codes3 = [m["code"] for m in r["data"]["members"]]
check("点了谁就叫谁", "banker" in codes3 and "coach" in codes3, str(codes3))
check("主责 Agent 仍在场", r["data"]["primary"] in codes3, r["data"]["primary"])
check("人数仍受上限约束", len(codes3) <= 3, str(len(codes3)))

print()
print("=" * 70)
print(" D5. 边界")
print("=" * 70)

status, _ = call("POST", "/team/solve", {"question": ""})
check("空问题返回 422", status == 422, str(status))
status, _ = call("POST", "/team/solve", {"question": "太长" * 400})
check("超长问题返回 422", status == 422, str(status))

print()
print("=" * 70)
print(" S. 全量接口冒烟")
print("=" * 70)

READS = [
    "/health",
    "/meta",
    "/dashboard/overview",
    "/agents",
    "/agents/planner",
    "/agents/planner/quality",
    "/agents/planner/runs?limit=3",
    "/agents/planner/memories?limit=5",
    "/memories?limit=5",
    "/conversations?limit=5",
    "/goals",
    "/goals/1",
    "/tasks?limit=5",
    "/tasks/today",
    "/habits",
    "/habits/1/logs",
    "/journals?limit=5",
    "/insights?limit=5",
    "/events?limit=5",
    "/users/me",
    "/notifications?limit=5",
    "/notifications/unread-count",
    "/debates?limit=3",
    "/backup/summary",
    "/tools",
    "/quality",
    "/runs?limit=5",
    "/automations",
    "/plans?limit=5",
    "/team/roster",
    "/team/runs?limit=3",
    "/team/preview?question=" + quote("测试"),
]
bad = []
for path in READS:
    status, _ = call("GET", path)
    if status != 200:
        bad.append(f"{path} → {status}")

# 计划详情：id 是动态的，单独取一条来验
plans = call("GET", "/plans?limit=1")[1]["data"]
if plans:
    status, _ = call("GET", f"/plans/{plans[0]['id']}")
    if status != 200:
        bad.append(f"/plans/{plans[0]['id']} → {status}")
    READS.append(f"/plans/{plans[0]['id']}")

check(f"{len(READS)} 个只读接口全部 200", not bad, "; ".join(bad) if bad else f"{len(READS)}/{len(READS)}")

print()
print("=" * 70)
if FAILS:
    print(f" 失败 {len(FAILS)} 项：")
    for f in FAILS:
        print("  -", f)
else:
    print(" 全部通过 ✅")
print("=" * 70)
