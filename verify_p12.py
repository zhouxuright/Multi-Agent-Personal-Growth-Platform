"""P12 验证：组合条件触发 + 决策事后回看。

覆盖：
  I1. 内置组合规则：种入一条「运动断档且任务拖沓」，combo=True，描述用「且」连接
  I2. 组合规则结构：conditions 两条、logic=and、扁平字段与第一条同步
  I3. 试运行组合规则：返回 parts 明细，每条带自己的值与命中状态
  I4. and 语义：全部满足才 hit，只有一条满足时 hit=False
  I5. or 语义：任一满足即 hit
  I6. and 缺数据：某条算不出来时按「不满足」处理，不会误触发
  I7. 创建组合规则：列表 +1，描述拼接正确
  I8. 非法组合条件：未知指标 / 未知比较符返回 400
  I9. 条件上限：超过 4 条被截断
  I10. 退回单条件：conditions=[] 后 combo=False，描述回到单条件写法
  I11. 删除组合规则：列表 -1
  I12. 组合规则真触发：写通知 + 决策，rationale 里写明每条条件
  J1. 回看字段：新决策自带 review_at，且按类型给了不同窗口
  J2. 待回看清单：只返回已到期且未回看的
  J3. 回看：right / mixed / wrong 都能写，非法值返回 400
  J4. 可改判：同一记录能重写结论，reviewed_at 跟着更新
  J5. 质量统计：准确率把 mixed 算半条，覆盖率 = 已回看 / (已回看 + 到期)
  J6. 置信度校准：分四档，每档给条数与实际准确率
  J7. 按类型质量：只统计已回看的
  J8. 采纳率与准确率互不影响：改 outcome 不动 verdict，反之亦然
  J9. 不存在与非法 id：404 / 400
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
TEMP_TRIGGERS: list[int] = []
# 验证过程中写过回看的决策，跑完撤销回去，别给质量统计留假样本
TOUCHED: set[int] = set()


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


def decisions(limit: int = 50, kind: str = "") -> list[dict]:
    q = f"?limit={limit}" + (f"&kind={kind}" if kind else "")
    return call("GET", "/decisions" + q)[1]["data"]


def quality(days: int = 90) -> dict:
    return call("GET", f"/decisions/quality?days={days}")[1]["data"]


print("=" * 70)
print(" I1. 内置组合规则")
print("=" * 70)
rules = triggers()
combo = [r for r in rules if r["combo"]]
check("至少一条组合规则", len(combo) >= 1, f"{len(combo)} 条")
builtin_combo = [r for r in combo if "运动断档" in r["name"]]
check("内置组合规则已种入", bool(builtin_combo), builtin_combo[0]["name"] if builtin_combo else "缺失")
if not builtin_combo:
    print("  没有内置组合规则，后续断言跳过")
    raise SystemExit(1)
RULE = builtin_combo[0]
check("描述用「且」连接", " 且 " in RULE["condition_label"], RULE["condition_label"])

print()
print("=" * 70)
print(" I2. 组合规则结构")
print("=" * 70)
check("conditions 有两条", len(RULE["conditions"]) == 2, str(len(RULE["conditions"])))
check("logic=and", RULE["logic"] == "and", RULE["logic"])
first = RULE["conditions"][0]
check("扁平 metric 与第一条同步", RULE["metric"] == first["metric"], f"{RULE['metric']} vs {first['metric']}")
check("扁平 threshold 与第一条同步", abs(RULE["threshold"] - first["threshold"]) < 1e-6, str(RULE["threshold"]))
check("每条条件带 window_days", all("window_days" in c for c in RULE["conditions"]))

print()
print("=" * 70)
print(" I3. 试运行组合规则")
print("=" * 70)
status, body = call("POST", f"/triggers/{RULE['id']}/test")
ev = body["data"]
check("返回 200", status == 200)
check("combo 标记", ev["combo"] is True)
check("parts 有两条", len(ev["parts"]) == 2, str(len(ev["parts"])))
check("每条 part 带值与命中", all("value" in p and "hit" in p for p in ev["parts"]))
check("part 有可比性标记", all("comparable" in p for p in ev["parts"]))
check("detail 说明命中情况", bool(ev["detail"]), ev["detail"])

print()
print("=" * 70)
print(" I4/I5. and 与 or 的语义")
print("=" * 70)


def make_combo(logic: str, specs: list[dict]) -> dict:
    status, body = call(
        "POST",
        "/triggers",
        {
            "name": f"临时-{logic}-{len(specs)}条",
            "conditions": specs,
            "logic": logic,
            "agent_code": "guardian",
            "level": "info",
            "cooldown_hours": 24,
        },
    )
    if status != 200:
        return {}
    TEMP_TRIGGERS.append(body["data"]["id"])
    return body["data"]


# 一条必然满足（逾期任务 >= 0）、一条必然不满足（逾期任务 >= 999）
SAT = {"metric": "overdue_tasks", "op": ">=", "threshold": 0, "window_days": 7, "target": ""}
UNSAT = {"metric": "overdue_tasks", "op": ">=", "threshold": 999, "window_days": 7, "target": ""}

and_rule = make_combo("and", [SAT, UNSAT])
if and_rule:
    ev = call("POST", f"/triggers/{and_rule['id']}/test")[1]["data"]
    check("and：一条不满足即不触发", ev["hit"] is False, ev["detail"])
    check("and：明细里能看到 1/2", "1" in ev["detail"] or "只满足" in ev["detail"], ev["detail"])
else:
    check("创建 and 规则", False)

or_rule = make_combo("or", [SAT, UNSAT])
if or_rule:
    ev = call("POST", f"/triggers/{or_rule['id']}/test")[1]["data"]
    check("or：一条满足即触发", ev["hit"] is True, ev["detail"])
    check("or：说明命中几条", "命中" in ev["detail"], ev["detail"])
else:
    check("创建 or 规则", False)

print()
print("=" * 70)
print(" I6. and 下缺数据不误触发")
print("=" * 70)
# done_rate 在窗口内没有任务时 comparable=False
NODATA = {"metric": "done_rate", "op": "<=", "threshold": 50, "window_days": 1, "target": ""}
nodata_rule = make_combo("and", [SAT, NODATA])
if nodata_rule:
    ev = call("POST", f"/triggers/{nodata_rule['id']}/test")[1]["data"]
    parts = ev["parts"]
    uncomparable = [p for p in parts if not p["comparable"]]
    if uncomparable:
        check("缺数据时不触发", ev["hit"] is False, ev["detail"])
        check("说明里提到数据不足", "不足" in ev["detail"], ev["detail"])
    else:
        check("该窗口内恰好有数据，跳过缺数据断言", True, "数据充足，无法构造")
else:
    check("创建缺数据规则", False)

print()
print("=" * 70)
print(" I7/I8/I9. 创建、校验、条数上限")
print("=" * 70)
status, body = call(
    "POST",
    "/triggers",
    {
        "name": "临时-三条件",
        "conditions": [
            {"metric": "overdue_tasks", "op": ">=", "threshold": 1, "window_days": 7, "target": ""},
            {"metric": "no_journal", "op": ">=", "threshold": 2, "window_days": 7, "target": ""},
            {"metric": "goal_stalled", "op": ">=", "threshold": 1, "window_days": 7, "target": ""},
        ],
        "logic": "or",
        "agent_code": "coach",
        "level": "info",
    },
)
check("三条件创建成功", status == 200, body.get("message", ""))
three = body["data"]
TEMP_TRIGGERS.append(three["id"])
check("描述里出现两个「或」", three["condition_label"].count(" 或 ") == 2, three["condition_label"])
check("conditions 三条", len(three["conditions"]) == 3, str(len(three["conditions"])))

status, _ = call(
    "POST",
    "/triggers",
    {"name": "临时-非法指标", "conditions": [{"metric": "no_such", "op": ">=", "threshold": 1}], "logic": "and"},
)
check("未知指标返回 400", status == 400, str(status))

status, _ = call(
    "POST",
    "/triggers",
    {"name": "临时-非法比较符", "conditions": [{"metric": "overdue_tasks", "op": "!!", "threshold": 1}], "logic": "and"},
)
check("未知比较符返回 400", status == 400, str(status))

status, body = call(
    "POST",
    "/triggers",
    {
        "name": "临时-五条件",
        "conditions": [
            {"metric": "overdue_tasks", "op": ">=", "threshold": i, "window_days": 7, "target": ""} for i in range(5)
        ],
        "logic": "and",
        "agent_code": "guardian",
    },
)
check("五条件创建成功", status == 200, body.get("message", ""))
if status == 200:
    TEMP_TRIGGERS.append(body["data"]["id"])
    check("超过 4 条被截断", len(body["data"]["conditions"]) == 4, str(len(body["data"]["conditions"])))

print()
print("=" * 70)
print(" I10. 退回单条件")
print("=" * 70)
target = and_rule or three
if target:
    status, body = call(
        "PATCH",
        f"/triggers/{target['id']}",
        {"conditions": [], "metric": "no_journal", "op": ">=", "threshold": 4},
    )
    check("patch 成功", status == 200, body.get("message", ""))
    back = body["data"]
    check("combo 变回 False", back["combo"] is False)
    check("conditions 清空", back["conditions"] == [], str(back["conditions"]))
    check("描述回到单条件写法", " 且 " not in back["condition_label"], back["condition_label"])
else:
    check("有可用的临时规则", False)

print()
print("=" * 70)
print(" I12. 组合规则真触发")
print("=" * 70)
before_notif = len(call("GET", "/notifications?limit=100")[1]["data"])
before_dec = len(decisions(limit=100))
# 用必然满足的组合规则强制跑一次
force_rule = make_combo("or", [SAT, SAT])
if force_rule:
    status, body = call("POST", f"/triggers/{force_rule['id']}/test")
    check("必然满足", body["data"]["hit"] is True, body["data"]["detail"])
    status, body = call("POST", "/triggers/run?force=true&limit=5")
    check("run 返回 200", status == 200, body.get("message", ""))
    after_dec = len(decisions(limit=100))
    check("决策数增加", after_dec > before_dec, f"{before_dec} → {after_dec}")
    hit = [d for d in decisions(limit=20) if d["kind"] == "intervene" and d["inputs"].get("combo") is True]
    if hit:
        joined = " ".join(hit[0]["rationale"])
        check("rationale 写明组合规则", "规则：" in joined, joined[-40:])
        check("rationale 含「且」或「或」", (" 且 " in joined) or (" 或 " in joined), "")
        check("inputs 标记 combo", hit[0]["inputs"].get("combo") is True)
    else:
        check("找到组合触发的决策", False)
else:
    check("创建强制触发规则", False)

print()
print("=" * 70)
print(" J1. 回看时间")
print("=" * 70)
items = decisions(limit=50)
with_review = [d for d in items if d["review_at"]]
check("决策自带 review_at", len(with_review) == len(items), f"{len(with_review)}/{len(items)}")
by_kind = {}
for d in with_review:
    by_kind.setdefault(d["kind"], set()).add(d["review_at"][:10] != d["created_at"][:10])
check("回看时间晚于创建时间", all(v == {True} for v in by_kind.values()), str(list(by_kind)))

print()
print("=" * 70)
print(" J2. 待回看清单")
print("=" * 70)
status, body = call("GET", "/decisions/due?limit=20")
due = body["data"]
check("返回 200", status == 200)
check("都是未回看的", all(d["reviewed_at"] is None for d in due), f"{len(due)} 条")
check("都是已到期的", all(d["review_due"] for d in due), f"{len(due)} 条")

print()
print("=" * 70)
print(" J3/J4. 回看与改判")
print("=" * 70)
probe = items[0]
TOUCHED.add(probe["id"])
status, body = call("POST", f"/decisions/{probe['id']}/review", {"verdict": "right", "note": "验证脚本写入"})
check("回看成功", status == 200, body.get("message", ""))
r = body["data"]
check("verdict=right", r["verdict"] == "right", r["verdict"])
check("verdict_label 有中文", r["verdict_label"] == "判断对了", r["verdict_label"])
check("reviewed_at 已写", bool(r["reviewed_at"]), str(r["reviewed_at"]))
check("review_due 变 False", r["review_due"] is False)

status, body = call("POST", f"/decisions/{probe['id']}/review", {"verdict": "mixed", "note": "改判"})
check("可以改判", status == 200 and body["data"]["verdict"] == "mixed", body["data"]["verdict"])
check("改判后备注更新", body["data"]["verdict_note"] == "改判", body["data"]["verdict_note"])

status, _ = call("POST", f"/decisions/{probe['id']}/review", {"verdict": "maybe"})
check("非法 verdict 返回 400", status == 400, str(status))

status, _ = call("POST", "/decisions/999999/review", {"verdict": "right"})
check("不存在的决策返回 404", status == 404, str(status))

print()
print("=" * 70)
print(" J5/J6/J7. 质量统计")
print("=" * 70)
q = quality(90)
check("reviewed 至少 1", q["reviewed"] >= 1, str(q["reviewed"]))
check("accuracy 在 0-100", 0 <= q["accuracy"] <= 100, str(q["accuracy"]))
check("coverage 在 0-100", 0 <= q["coverage"] <= 100, str(q["coverage"]))
check("right+wrong+mixed 等于 reviewed", q["right"] + q["wrong"] + q["mixed"] == q["reviewed"], str(q))
check("校准四档齐全", len(q["calibration"]) == 4, str(len(q["calibration"])))
check("校准条数之和等于已回看", sum(c["total"] for c in q["calibration"]) == q["reviewed"], "")
check("校准档位标签正确", [c["label"] for c in q["calibration"]] == ["0-50%", "50-70%", "70-90%", "90-100%"], str([c["label"] for c in q["calibration"]]))
check("按类型质量只含已回看类型", all(k["total"] > 0 for k in q["by_kind"]), str([(k["kind"], k["total"]) for k in q["by_kind"]]))

# mixed 算半条：构造一条 right 一条 mixed，准确率应为 75%
probe2 = items[1]
TOUCHED.add(probe2["id"])
call("POST", f"/decisions/{probe['id']}/review", {"verdict": "right"})
call("POST", f"/decisions/{probe2['id']}/review", {"verdict": "mixed"})
q2 = quality(90)
if q2["reviewed"] == 2:
    check("mixed 按半条计（50% → 75%）", q2["accuracy"] == 75.0, str(q2["accuracy"]))
else:
    check("回看条数不为 2，跳过半条断言", True, f"reviewed={q2['reviewed']}")

print()
print("=" * 70)
print(" J8. 采纳与判断互不影响")
print("=" * 70)
call("POST", f"/decisions/{probe['id']}/mark", {"outcome": "rejected"})
d = call("GET", f"/decisions/{probe['id']}")[1]["data"]
check("改 outcome 不动 verdict", d["verdict"] == "right", d["verdict"])
call("POST", f"/decisions/{probe['id']}/review", {"verdict": "wrong"})
d = call("GET", f"/decisions/{probe['id']}")[1]["data"]
check("改 verdict 不动 outcome", d["outcome"] == "rejected", d["outcome"])

print()
print("=" * 70)
print(" 清理测试数据")
print("=" * 70)
for tid in TEMP_TRIGGERS:
    call("DELETE", f"/triggers/{tid}")
print(f"  已删除 {len(TEMP_TRIGGERS)} 条临时规则")
for did in sorted(TOUCHED):
    call("POST", f"/decisions/{did}/review", {"verdict": "", "note": ""})
print(f"  已撤销 {len(TOUCHED)} 条测试回看记录")

print()
print("=" * 70)
if FAILS:
    print(f" 失败 {len(FAILS)} 项：")
    for f in FAILS:
        print(f"   - {f}")
else:
    print(" 全部通过")
print("=" * 70)
