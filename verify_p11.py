"""P11 验证：G 条件触发 + H 决策日志。

覆盖：
  G1. 规则清单：内置五条齐全，计算字段（条件描述 / Agent 名）都有
  G2. 指标清单：八个指标带说明和默认条件
  G3. 试运行：只算不写，通知数与决策数都不变
  G4. 试运行结果：给出当前值、阈值、是否命中、具体样本
  G5. 数据不足：指标算不出来时 comparable=False，不会当成 0 误报
  G6. 创建规则：列表 +1，条件描述正确
  G7. 非法输入：未知指标 / 未知比较符 / 未知 Agent 都返回 400
  G8. 暂停与恢复：enabled 翻转生效
  G9. 真触发：命中后写通知 + 写决策，last_fired_at / fire_count 更新
  G10. 冷却期：同一条规则连续跑两次，第二次被拦
  G11. force 绕过冷却：强制模式仍然能触发
  G12. 通知 payload：带 trigger_id / metric / samples，能回溯到规则
  G13. 删除规则：列表 -1
  H1. 决策清单：字段齐全，类型中文名与 Agent 名都有
  H2. 统计结构：整体 + 按类型 + 按 Agent，采纳率只在已评里算
  H3. 过滤：按类型、按结论分别过滤生效
  H4. 手动标记：采纳 / 否决 / 忽略都能改，非法值返回 400
  H5. 不存在与删除：404 与删除后不可见
  H6. 排序决策：planner 早报会落一条 sort
  H7. 拆解决策：目标反推落一条 decompose，依据写的是领域判断
  H8. 会诊决策：团队求解落一条 consult，写明为什么派这几个人
  H9. 计划闭环：执行后自动标采纳，撤销后自动改判否决
  H10. 取消闭环：用户取消计划后，对应决策记为否决
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
TEMP_TRIGGERS: list[int] = []
TEMP_PLANS: list[int] = []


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


def triggers() -> list[dict]:
    return call("GET", "/triggers")[1]["data"]


def decisions(kind: str = "", outcome: str = "", limit: int = 60) -> list[dict]:
    q = f"?limit={limit}"
    if kind:
        q += f"&kind={kind}"
    if outcome:
        q += f"&outcome={outcome}"
    return call("GET", "/decisions" + q)[1]["data"]


def stats(days: int = 30) -> dict:
    return call("GET", f"/decisions/stats?days={days}")[1]["data"]


def notif_count() -> int:
    """用最新通知的 id 当哨兵：数量会被 limit 截断，id 不会。"""
    items = call("GET", "/notifications?limit=1")[1]["data"]
    return items[0]["id"] if items else 0


def decision_head(kind: str = "") -> int:
    """最新一条决策的 id，同样是哨兵。"""
    items = decisions(kind=kind, limit=1)
    return items[0]["id"] if items else 0


print("=" * 70)
print(" G1. 规则清单")
print("=" * 70)
rules = triggers()
check("内置规则五条", len(rules) >= 5, f"共 {len(rules)} 条")
check(
    "计算字段齐全",
    all(r["metric_label"] and r["condition_label"] and r["agent_name"] for r in rules),
    rules[0]["condition_label"] if rules else "",
)
check(
    "条件描述带单位",
    any("天" in r["condition_label"] or "个" in r["condition_label"] for r in rules),
    "",
)
check("内置规则有标记", any(r["builtin"] for r in rules), "")

print()
print("=" * 70)
print(" G2. 指标清单")
print("=" * 70)
status, body = call("GET", "/triggers/metrics")
metrics = body["data"]
check("八个指标", len(metrics) == 8, f"{len(metrics)} 个")
check("每个都有说明", all(m["hint"] for m in metrics), "")
check("每个都有默认条件", all(m["op"] in (">=", "<=", "==") for m in metrics), "")

print()
print("=" * 70)
print(" G3. 试运行只算不写")
print("=" * 70)
target = rules[1]  # 逾期任务堆积，不会因测试数据抖动而算不出来
before_n, before_d = notif_count(), decision_head()
status, body = call("POST", f"/triggers/{target['id']}/test")
ev = body["data"]
check("返回 200", status == 200, body.get("message", ""))
check("没有新通知", notif_count() == before_n, f"最新通知 #{before_n} → #{notif_count()}")
check("没有新决策", decision_head() == before_d, f"最新决策 #{before_d} → #{decision_head()}")

print()
print("=" * 70)
print(" G4. 试运行结果")
print("=" * 70)
check("给出当前值", ev["value"] is not None, f"{ev['value']}{ev['unit']}")
check("给出阈值", ev["threshold"] == target["threshold"], f"{ev['op']} {ev['threshold']}")
check("给出结论", isinstance(ev["hit"], bool), "会触发" if ev["hit"] else "不会触发")
check("给出人话说明", len(ev["detail"]) >= 6, ev["detail"])
check("数据可比对", ev["comparable"] is True, "")
check("带建议动作", bool(ev["advice"]), ev["advice"][:24])

print()
print("=" * 70)
print(" G5. 数据不足不当成 0")
print("=" * 70)
status, body = call(
    "POST",
    "/triggers",
    {
        "name": "【测试】不存在的习惯",
        "metric": "habit_gap",
        "op": ">=",
        "threshold": 3,
        "target": "这个习惯根本不存在",
        "agent_code": "guardian",
    },
)
ghost = body["data"]["id"]
TEMP_TRIGGERS.append(ghost)
status, body = call("POST", f"/triggers/{ghost}/test")
ev2 = body["data"]
check("标记为不可比对", ev2["comparable"] is False, ev2["detail"])
check("不会误触发", ev2["hit"] is False, "")
check("返回 200 而不是报错", status == 200, "")

print()
print("=" * 70)
print(" G6. 创建规则")
print("=" * 70)
before = len(triggers())
status, body = call(
    "POST",
    "/triggers",
    {
        "name": "【测试】完成率太低",
        "metric": "done_rate",
        "op": "<=",
        "threshold": 30,
        "window_days": 7,
        "agent_code": "coach",
        "cooldown_hours": 48,
        "hint": "只谈排期，别谈意志力",
    },
)
new_rule = body["data"]
TEMP_TRIGGERS.append(new_rule["id"])
check("返回 200", status == 200, body.get("message", ""))
check("列表 +1", len(triggers()) == before + 1, f"{before} → {len(triggers())}")
check("条件描述正确", "完成率" in new_rule["condition_label"], new_rule["condition_label"])
check("Agent 名解析出来", new_rule["agent_name"] == "知微", new_rule["agent_name"])

print()
print("=" * 70)
print(" G7. 非法输入")
print("=" * 70)
status, _ = call("POST", "/triggers", {"metric": "不存在的指标", "agent_code": "guardian"})
check("未知指标 400", status == 400, str(status))
status, _ = call("POST", "/triggers", {"metric": "habit_gap", "op": "!=", "agent_code": "guardian"})
check("未知比较符 400", status == 400, str(status))
status, _ = call("POST", "/triggers", {"metric": "habit_gap", "agent_code": "nobody"})
check("未知 Agent 400", status == 400, str(status))

print()
print("=" * 70)
print(" G8. 暂停与恢复")
print("=" * 70)
status, body = call("PATCH", f"/triggers/{new_rule['id']}", {"enabled": False})
check("暂停成功", body["data"]["enabled"] is False, "")
status, body = call("PATCH", f"/triggers/{new_rule['id']}", {"enabled": True})
check("恢复成功", body["data"]["enabled"] is True, "")

print()
print("=" * 70)
print(" G9. 真触发写通知 + 写决策")
print("=" * 70)
# 造一条必定命中的规则：逾期任务数 >= 0
status, body = call(
    "POST",
    "/triggers",
    {
        "name": "【测试】必触发",
        "metric": "overdue_tasks",
        "op": ">=",
        "threshold": 0,
        "agent_code": "planner",
        "cooldown_hours": 24,
        "hint": "测试用，说得简短点",
    },
)
must = body["data"]["id"]
TEMP_TRIGGERS.append(must)
before_n = notif_count()
before_d = decision_head()
status, body = call("POST", "/triggers/run?force=true&limit=5")
fired = body["data"]["fired"]
check("返回 200", status == 200, body.get("message", ""))
check("至少触发一条", len(fired) >= 1, f"{len(fired)} 条")
check("写了新通知", notif_count() > before_n, f"最新通知 #{before_n} → #{notif_count()}")
check("写了新决策", decision_head() > before_d, f"最新决策 #{before_d} → #{decision_head()}")

after = next((r for r in triggers() if r["id"] == must), None)
check("last_fired_at 已写", bool(after and after["last_fired_at"]), "")
check("fire_count = 1", bool(after and after["fire_count"] == 1), str(after["fire_count"] if after else "?"))

print()
print("=" * 70)
print(" G10. 冷却期拦重复触发")
print("=" * 70)
status, body = call("POST", "/triggers/run?force=false&limit=5")
cooled = [f for f in body["data"]["fired"] if f["trigger_id"] == must]
check("冷却中不再触发", len(cooled) == 0, f"本次触发 {len(body['data']['fired'])} 条，其中没有刚触发那条")
after = next((r for r in triggers() if r["id"] == must), None)
check("fire_count 没变", after["fire_count"] == 1, str(after["fire_count"]))
check("cooling_hours 有值", after["cooling_hours"] > 0, f"{after['cooling_hours']}h")

print()
print("=" * 70)
print(" G11. force 绕过冷却")
print("=" * 70)
status, body = call("POST", "/triggers/run?force=true&limit=5")
forced = [f for f in body["data"]["fired"] if f["trigger_id"] == must]
check("强制模式下能再触发", len(forced) == 1, f"{len(forced)} 条")
after = next((r for r in triggers() if r["id"] == must), None)
check("fire_count 累加到 2", after["fire_count"] == 2, str(after["fire_count"]))

print()
print("=" * 70)
print(" G12. 通知 payload 能回溯")
print("=" * 70)
items = call("GET", "/notifications?limit=50")[1]["data"]
mine = next((n for n in items if n["type"] == f"trigger_{must}"), None)
check("找到对应通知", mine is not None, mine["title"][:40] if mine else "没找到")
if mine:
    payload = mine.get("payload") or {}
    check("带 trigger_id", payload.get("trigger_id") == must, str(payload.get("trigger_id")))
    check("带 metric", payload.get("metric") == "overdue_tasks", str(payload.get("metric")))
    check("带 samples", isinstance(payload.get("samples"), list), f"{len(payload.get('samples') or [])} 条样本")
    check("正文非空", len(mine["content"]) >= 10, mine["content"][:36].replace("\n", " "))

print()
print("=" * 70)
print(" G13. 删除规则")
print("=" * 70)
before = len(triggers())
status, body = call("DELETE", f"/triggers/{must}")
check("返回 200", status == 200, body.get("message", ""))
check("列表 -1", len(triggers()) == before - 1, f"{before} → {len(triggers())}")
TEMP_TRIGGERS.remove(must)

print()
print("=" * 70)
print(" H1. 决策清单")
print("=" * 70)
items = decisions(limit=30)
check("有记录", len(items) > 0, f"{len(items)} 条")
check(
    "字段齐全",
    all(
        all(k in d for k in ("kind", "title", "rationale", "confidence", "engine", "outcome"))
        for d in items
    ),
    "",
)
check("类型有中文名", all(d["kind_label"] for d in items), items[0]["kind_label"] if items else "")
check("Agent 名解析", all(d["agent_name"] for d in items), items[0]["agent_name"] if items else "")
check(
    "依据是可读短句",
    all(isinstance(d["rationale"], list) for d in items)
    and any(len(d["rationale"]) >= 2 for d in items),
    f"最多 {max((len(d['rationale']) for d in items), default=0)} 条依据",
)

print()
print("=" * 70)
print(" H2. 统计结构")
print("=" * 70)
st = stats()
check("有整体段", "overall" in st, "")
check("有按类型", len(st["by_kind"]) >= 3, f"{len(st['by_kind'])} 类")
check("有按 Agent", len(st["by_agent"]) >= 1, f"{len(st['by_agent'])} 位")
o = st["overall"]
check(
    "采纳率只在已评里算",
    o["judged"] == o["accepted"] + o["rejected"],
    f"已评 {o['judged']} = 采纳 {o['accepted']} + 否决 {o['rejected']}",
)
check("待评不稀释采纳率", o["total"] >= o["judged"], f"总 {o['total']} · 已评 {o['judged']}")

print()
print("=" * 70)
print(" H3. 过滤")
print("=" * 70)
sorts = decisions(kind="sort", limit=20)
check("按类型过滤", all(d["kind"] == "sort" for d in sorts) and len(sorts) >= 1, f"{len(sorts)} 条排序")
accepted = decisions(outcome="accepted", limit=20)
check("按结论过滤", all(d["outcome"] == "accepted" for d in accepted), f"{len(accepted)} 条已采纳")

print()
print("=" * 70)
print(" H4. 手动标记")
print("=" * 70)
pending = decisions(outcome="pending", limit=5)
if pending:
    pid = pending[0]["id"]
    status, body = call("POST", f"/decisions/{pid}/mark", {"outcome": "accepted", "note": "验证脚本标的"})
    check("标采纳", status == 200 and body["data"]["outcome"] == "accepted", body.get("message", ""))
    check("备注写进去", body["data"]["outcome_note"] == "验证脚本标的", body["data"]["outcome_note"])
    check("decided_at 有值", bool(body["data"]["decided_at"]), "")
    status, body = call("POST", f"/decisions/{pid}/mark", {"outcome": "rejected"})
    check("改判否决", body["data"]["outcome"] == "rejected", "")
    status, body = call("POST", f"/decisions/{pid}/mark", {"outcome": "bogus"})
    check("非法值 400", status == 400, str(status))
else:
    check("有待评记录可测", False, "没有 pending 记录")

print()
print("=" * 70)
print(" H5. 不存在与删除")
print("=" * 70)
status, _ = call("GET", "/decisions/999999")
check("不存在的决策 404", status == 404, str(status))
status, _ = call("POST", "/decisions/999999/mark", {"outcome": "accepted"})
check("标记不存在的 404", status == 404, str(status))

print()
print("=" * 70)
print(" H6. 排序决策")
print("=" * 70)
before = decision_head("sort")
call("POST", "/agents/planner/run", {"trigger_event": "day.start"})
after = decisions(kind="sort", limit=100)
check("新增一条排序决策", decision_head("sort") > before, f"最新 #{before} → #{decision_head('sort')}")
if after:
    top = after[0]
    check("标题写了先做哪个", "先做" in top["title"], top["title"][:46])
    check("依据是逐条理由", len(top["rationale"]) >= 2, f"{len(top['rationale'])} 条")
    check("置信度合理", 0.3 <= top["confidence"] <= 1.0, str(top["confidence"]))
    check(
        "关联到执行记录",
        top["ref_type"] == "agent_run" and bool(top["ref_id"]),
        f"{top['ref_type']}#{top['ref_id']}",
    )

print()
print("=" * 70)
print(" H7. 拆解决策")
print("=" * 70)
before = decision_head("decompose")
status, body = call(
    "POST", "/goals/decompose", {"title": "两个月内把英语口语练到能开会", "use_llm": False}
)
plan = body["data"]
TEMP_PLANS.append(plan["id"])
after = decisions(kind="decompose", limit=100)
check("新增一条拆解决策", decision_head("decompose") > before, f"最新 #{before} → #{decision_head('decompose')}")
if after:
    top = after[0]
    check("写明领域判断", any("领域判为" in r for r in top["rationale"]), top["rationale"][0][:40])
    check("写明任务与习惯数量", any("任务" in r for r in top["rationale"]), "")
    check("关联到计划", top["ref_type"] == "plan" and top["ref_id"] == plan["id"], f"plan#{top['ref_id']}")
    check("模板路径置信度偏低", top["confidence"] <= 0.6, str(top["confidence"]))

print()
print("=" * 70)
print(" H8. 会诊决策")
print("=" * 70)
before = decision_head("consult")
status, body = call("POST", "/team/solve", {"question": "最近总是熬夜，白天效率很低，该怎么调？"})
after = decisions(kind="consult", limit=100)
check("新增一条会诊决策", decision_head("consult") > before, f"最新 #{before} → #{decision_head('consult')}")
if after:
    top = after[0]
    check("写明为什么派这个人", any("主责是" in r for r in top["rationale"]), top["rationale"][0][:44])
    check("写明参战名单", any("参战" in r for r in top["rationale"]), "")
    check("关联到会诊记录", top["ref_type"] == "agent_run", top["ref_type"])

print()
print("=" * 70)
print(" H9. 计划执行 → 采纳 / 撤销 → 改判")
print("=" * 70)
status, body = call("POST", f"/plans/{plan['id']}/execute")
check("执行成功", status == 200, body.get("message", ""))
linked = [d for d in decisions(kind="decompose", limit=100) if d["ref_id"] == plan["id"]]
check("拆解决策自动标采纳", all(d["outcome"] == "accepted" for d in linked), f"{len(linked)} 条")
check("备注写明原因", all("已执行" in d["outcome_note"] for d in linked), linked[0]["outcome_note"] if linked else "")

status, body = call("POST", f"/plans/{plan['id']}/undo")
check("撤销成功", status == 200, body.get("message", ""))
linked = [d for d in decisions(kind="decompose", limit=100) if d["ref_id"] == plan["id"]]
check("撤销后改判否决", all(d["outcome"] == "rejected" for d in linked), f"{len(linked)} 条")
check("备注写明撤销", all("撤销" in d["outcome_note"] for d in linked), linked[0]["outcome_note"] if linked else "")

print()
print("=" * 70)
print(" H10. 取消计划 → 否决")
print("=" * 70)
status, body = call(
    "POST", "/goals/decompose", {"title": "半年内把体脂降到 18%", "use_llm": False}
)
plan2 = body["data"]
TEMP_PLANS.append(plan2["id"])
status, body = call("POST", f"/plans/{plan2['id']}/cancel")
check("取消成功", status == 200, body.get("message", ""))
linked = [d for d in decisions(kind="decompose", limit=100) if d["ref_id"] == plan2["id"]]
check("记为否决", all(d["outcome"] == "rejected" for d in linked), f"{len(linked)} 条")
check("备注写取消", all("取消" in d["outcome_note"] for d in linked), linked[0]["outcome_note"] if linked else "")

print()
print("=" * 70)
print(" 清理测试数据")
print("=" * 70)
for tid in TEMP_TRIGGERS:
    call("DELETE", f"/triggers/{tid}")
# 计划与决策记录留着：它们是可撤销 / 可改判的真实历史，
# 删掉反而会让采纳率统计失真，交给 prune_test_data.py 统一收
print(f"  已删除 {len(TEMP_TRIGGERS)} 条临时触发规则")
print(f"  保留 {len(TEMP_PLANS)} 份测试计划（已撤销或已取消）与对应决策，供复盘查看")

print()
print("=" * 70)
if FAILS:
    print(f" 失败 {len(FAILS)} 项：")
    for f in FAILS:
        print(f"   - {f}")
else:
    print(" 全部通过")
print("=" * 70)
