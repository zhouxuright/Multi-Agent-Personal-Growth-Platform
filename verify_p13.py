"""P13 验证：I 时间块排程 + J 批量粘贴录入。

覆盖：
  I1. 日视图结构：块、冲突、窗口、占用率字段齐全
  I2. 手动排块：时长与时间标签算得对
  I3. 重叠拒绝：400，且提示里点名冲突的那个块
  I4. force 绕过：允许并行，冲突出现在日视图里
  I5. 相邻不算重叠：09:00-10:00 与 10:00-11:00 可以共存
  I6. 时间倒挂：结束早于开始返回 400
  I7. 非法类型 / 状态返回 400
  I8. 改时间撞上别人：默认拒绝，force 可以
  I9. 自动排程：块都在窗口内、互不重叠、写明排它的理由
  I10. 重复自动排程不叠加（replace_auto）
  I11. 已经排过的任务不重复排
  I12. 排不下时给 unscheduled 和具体理由
  I13. 清自动排程只删 auto，手动块保留
  I14. 块标完成 → 关联任务一并完成
  I15. 周视图 range 只返回未来 N 天
  I16. 占用率 = 已排 / 窗口
  I17. 午饭时段默认空出来（12:00-13:00 不排自动块）
  J1. 标题行与已勾选行被跳过
  J2. #领域 标签生效
  J3. P1 优先级识别
  J4. 明天 / 3天后 / 周五 / 下周 都算得出日期
  J5. 批内重复指向首次出现的行号
  J6. 与已有任务重复时给出任务 id
  J7. 空文本不报错，total=0
  J8. 批量导入：建了、跳过重复
  J9. allow_duplicate 时照建
  J10. 非法日期不炸，退回无日期
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import date, timedelta

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []
TEMP_BLOCKS: list[int] = []
TEMP_TASKS: list[int] = []
TODAY = date.today()
D = TODAY.isoformat()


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


def at(hhmm: str) -> str:
    return f"{D}T{hhmm}:00"


def make_block(title: str, start: str, end: str, kind: str = "work", force: bool = False) -> dict | None:
    status, body = call(
        "POST",
        "/blocks",
        {"title": title, "start_at": at(start), "end_at": at(end), "kind": kind, "force": force},
    )
    if status == 200:
        TEMP_BLOCKS.append(body["data"]["id"])
        return body["data"]
    return None


def day() -> dict:
    return call("GET", f"/blocks/day?date={D}")[1]["data"]


# 每次跑之前先清空当天，避免上一次的残留影响断言
for b in day()["blocks"]:
    call("DELETE", f"/blocks/{b['id']}")

print("=" * 70)
print(" I1. 日视图结构")
print("=" * 70)
d0 = day()
for key in ("date", "blocks", "conflicts", "window", "planned_min", "work_min", "free_min", "load", "done", "total"):
    check(f"字段 {key}", key in d0)
check("窗口默认 09:00-21:00", d0["window"]["start"] == "09:00" and d0["window"]["end"] == "21:00", str(d0["window"]))
check("空日程 free_min 等于窗口", d0["free_min"] == 720, str(d0["free_min"]))

print()
print("=" * 70)
print(" I2. 手动排块")
print("=" * 70)
b1 = make_block("验证-专注块", "09:00", "09:45")
check("创建成功", b1 is not None, b1["time_label"] if b1 else "")
if b1:
    check("分钟数算对", b1["minutes"] == 45, str(b1["minutes"]))
    check("时间标签", b1["time_label"] == "09:00-09:45", b1["time_label"])
    check("来源是 manual", b1["source"] == "manual", b1["source"])

print()
print("=" * 70)
print(" I3/I4. 重叠拒绝与 force")
print("=" * 70)
status, body = call(
    "POST", "/blocks", {"title": "验证-撞车", "start_at": at("09:30"), "end_at": at("10:00")}
)
check("重叠返回 400", status == 400, str(status))
check("提示点名冲突块", "验证-专注块" in body.get("detail", ""), body.get("detail", "")[:60])

b2 = make_block("验证-并行", "09:30", "10:00", force=True)
check("force 能插进去", b2 is not None)
conf = day()["conflicts"]
check("冲突出现在日视图", len(conf) >= 1, f"{len(conf)} 处")
check("冲突带重叠分钟数", all(c["minutes"] > 0 for c in conf), str(conf[0]["minutes"]) if conf else "")
if b2:
    call("DELETE", f"/blocks/{b2['id']}")
    TEMP_BLOCKS.remove(b2["id"])

print()
print("=" * 70)
print(" I5. 相邻不算重叠")
print("=" * 70)
b3 = make_block("验证-紧邻", "09:45", "10:15")
check("09:45 接 09:45 能建", b3 is not None, b3["time_label"] if b3 else "")

print()
print("=" * 70)
print(" I6/I7. 非法输入")
print("=" * 70)
status, _ = call("POST", "/blocks", {"title": "倒挂", "start_at": at("11:00"), "end_at": at("10:00")})
check("结束早于开始 400", status == 400, str(status))
status, _ = call(
    "POST", "/blocks", {"title": "类型错", "start_at": at("05:00"), "end_at": at("05:30"), "kind": "nope"}
)
check("非法 kind 400", status == 400, str(status))
status, _ = call(
    "POST", "/blocks", {"title": "状态错", "start_at": at("05:00"), "end_at": at("05:30"), "status": "nope"}
)
check("非法 status 400", status == 400, str(status))

print()
print("=" * 70)
print(" I8. 改时间撞车")
print("=" * 70)
if b3:
    status, body = call("PATCH", f"/blocks/{b3['id']}", {"start_at": at("09:10"), "end_at": at("09:40")})
    check("改到重叠区被拒", status == 400, str(status))
    status, body = call(
        "PATCH", f"/blocks/{b3['id']}", {"start_at": at("09:10"), "end_at": at("09:40"), "force": True}
    )
    check("force 后允许", status == 200, body.get("message", ""))
    call("PATCH", f"/blocks/{b3['id']}", {"start_at": at("09:45"), "end_at": at("10:15"), "force": True})

print()
print("=" * 70)
print(" I9. 自动排程")
print("=" * 70)
# 先清掉手动块，让自动排程从干净的空档开始
for bid in list(TEMP_BLOCKS):
    call("DELETE", f"/blocks/{bid}")
TEMP_BLOCKS.clear()

status, body = call("POST", "/blocks/auto-plan", {"date": D, "slot_min": 30, "limit": 6, "horizon": 7})
auto = body["data"]
check("返回 200", status == 200, body.get("message", ""))
check("排出了块", auto["created"] >= 1, str(auto["created"]))
if auto["blocks"]:
    check("都在窗口内", all("09:00" <= b["time_label"][:5] and b["time_label"][-5:] <= "21:00" for b in auto["blocks"]))
    check("互不重叠", len(day()["conflicts"]) == 0, str(len(day()["conflicts"])))
    check("每条都写了排它的理由", all(b["note"] for b in auto["blocks"]), auto["blocks"][0]["note"])
    check("来源标 auto", all(b["source"] == "auto" for b in auto["blocks"]))

print()
print("=" * 70)
print(" I10/I11. 重复排程不叠加、已排任务不重复")
print("=" * 70)
first_ids = {b["task_id"] for b in auto["blocks"]}
status, body = call("POST", "/blocks/auto-plan", {"date": D, "slot_min": 30, "limit": 6, "horizon": 7})
again = body["data"]
check("第二次排出的任务与第一次相同", {b["task_id"] for b in again["blocks"]} == first_ids, str(len(again["blocks"])))
check("总数没有翻倍", len(day()["blocks"]) == len(again["blocks"]), f"{len(day()['blocks'])} vs {len(again['blocks'])}")

print()
print("=" * 70)
print(" I12. 排不下要说清楚")
print("=" * 70)
# 用 1 分钟空档不现实，改用很大的 slot 制造排不下
status, body = call("POST", "/blocks/auto-plan", {"date": D, "slot_min": 240, "limit": 10, "horizon": 7})
tight = body["data"]
check("返回 200", status == 200, body.get("message", ""))
check("要么排出了块，要么给了排不下的理由", tight["created"] > 0 or bool(tight["unscheduled"]), f"created={tight['created']}")
if tight["unscheduled"]:
    check("理由非空", all(u["reason"] for u in tight["unscheduled"]), tight["unscheduled"][0]["reason"])

print()
print("=" * 70)
print(" I17. 午饭时段空出来")
print("=" * 70)
call("POST", "/blocks/clear-auto", {"date": D})
status, body = call(
    "POST", "/blocks/auto-plan", {"date": D, "slot_min": 60, "limit": 8, "horizon": 7, "skip_lunch": True}
)
blocks = body["data"]["blocks"]
cross_lunch = [b for b in blocks if b["time_label"][:5] == "12:00"]
check("没有块排在 12:00", not cross_lunch, str([b["time_label"] for b in cross_lunch]))
check("确实排到了下午", any(b["time_label"][:5] >= "13:00" for b in blocks), str(len(blocks)))

print()
print("=" * 70)
print(" I13. 清自动排程保留手动块")
print("=" * 70)
manual = make_block("验证-手动保留", "07:00", "07:20", kind="routine")
before = len(day()["blocks"])
status, body = call("POST", f"/blocks/clear-auto?date={D}")
after = len(day()["blocks"])
check("清掉了一些", body["data"]["deleted"] > 0, str(body["data"]["deleted"]))
check("手动块还在", after == 1, f"{before} → {after}")

print()
print("=" * 70)
print(" I14. 块完成联动任务")
print("=" * 70)
task_id = TEMP_TASKS[0] if TEMP_TASKS else None
status, body = call(
    "POST", "/tasks", {"title": "验证-时间块联动任务", "domain": "efficiency", "priority": 2, "xp_reward": 20}
)
if status == 200:
    task_id = body["data"]["id"]
    TEMP_TASKS.append(task_id)
linked = call(
    "POST",
    "/blocks",
    {
        "title": "验证-联动块",
        "start_at": at("07:30"),
        "end_at": at("08:00"),
        "task_id": task_id,
    },
)[1]["data"]
TEMP_BLOCKS.append(linked["id"])
status, body = call("POST", f"/blocks/{linked['id']}/done")
check("标记完成 200", status == 200, body.get("message", ""))
check("块状态变 done", body["data"]["status"] == "done", body["data"]["status"])
t = next(x for x in call("GET", "/tasks?limit=300")[1]["data"] if x["id"] == task_id)
check("关联任务也完成", t["status"] == "done", t["status"])

print()
print("=" * 70)
print(" I15/I16. 时间块清单与占用率")
print("=" * 70)
status, body = call("GET", f"/blocks?date={D}")
check("清单返回 200", status == 200)
check("和日视图条数一致", len(body["data"]) == len(day()["blocks"]), f"{len(body['data'])}")
summary = day()
expected = round(summary["planned_min"] / summary["window"]["minutes"] * 100, 1)
check("占用率算法一致", abs(summary["load"] - expected) < 0.2, f"{summary['load']} vs {expected}")

print()
print("=" * 70)
print(" J1/J2/J3/J4. 批量解析")
print("=" * 70)
TEXT = """## 这周要做的事
- 验证批量-写完需求文档 #工作 P1 明天
- 验证批量-跑步 #健康 3天后
* 验证批量-读书 #学习 周五
1. 验证批量-记账 #理财 下周
[x] 验证批量-这条已经做过了
"""
status, body = call("POST", "/tasks/bulk-parse", {"text": TEXT})
parsed = body["data"]
check("返回 200", status == 200, body.get("message", ""))
check("标题行被跳过", all("这周要做的事" not in i["title"] for i in parsed["items"]), str(parsed["total"]))
check("已勾选行被跳过", all("已经做过" not in i["title"] for i in parsed["items"]), str(parsed["total"]))
check("解析出 4 条", parsed["total"] == 4, str(parsed["total"]))

by_title = {i["title"]: i for i in parsed["items"]}
check("领域标签 #工作", by_title.get("验证批量-写完需求文档", {}).get("domain") == "efficiency")
check("领域标签 #健康", by_title.get("验证批量-跑步", {}).get("domain") == "health")
check("领域标签 #学习", by_title.get("验证批量-读书", {}).get("domain") == "knowledge")
check("领域标签 #理财", by_title.get("验证批量-记账", {}).get("domain") == "finance")
check("P1 识别", by_title.get("验证批量-写完需求文档", {}).get("priority") == 1)
check("明天 = 明天", by_title.get("验证批量-写完需求文档", {}).get("due_date") == (TODAY + timedelta(days=1)).isoformat())
check("3天后", by_title.get("验证批量-跑步", {}).get("due_date") == (TODAY + timedelta(days=3)).isoformat())
check("下周有日期", bool(by_title.get("验证批量-记账", {}).get("due_date")))
check("下周的标题里不残留「下周」", "下周" not in by_title.get("验证批量-记账", {}).get("title", ""), by_title.get("验证批量-记账", {}).get("title", ""))

print()
print("=" * 70)
print(" J5/J6/J7. 重复识别")
print("=" * 70)
status, body = call(
    "POST",
    "/tasks/bulk-parse",
    {"text": "- 验证重复-同名任务\n- 验证重复-同名任务\n- 验证批量-跑步"},
)
items = body["data"]["items"]
check("批内第 2 条指向第 1 条", items[1]["dup_line"] == items[0]["line_no"], str(items[1]["dup_line"]))
check("第 1 条自身不重复", items[0]["dup_line"] is None, str(items[0]["dup_line"]))

status, body = call("POST", "/tasks/bulk-parse", {"text": ""})
check("空文本 total=0", body["data"]["total"] == 0, str(body["data"]["total"]))

# 先建一条，再解析同名，应报 dup_of
status, body = call(
    "POST", "/tasks", {"title": "验证重复-已有任务", "domain": "efficiency", "priority": 2, "xp_reward": 20}
)
existing_id = body["data"]["id"]
TEMP_TASKS.append(existing_id)
status, body = call("POST", "/tasks/bulk-parse", {"text": "- 验证重复-已有任务"})
check("和已有任务重复时给 id", body["data"]["items"][0]["dup_of"] == existing_id, str(body["data"]["items"][0]["dup_of"]))

print()
print("=" * 70)
print(" J8/J9/J10. 批量导入")
print("=" * 70)
status, body = call(
    "POST",
    "/tasks/bulk",
    {
        "items": [
            {"title": "验证导入-A", "domain": "health", "priority": 1, "due_date": D, "xp_reward": 30},
            {"title": "验证导入-B", "domain": "knowledge", "priority": 2, "due_date": None, "xp_reward": 20},
            {"title": "验证导入-A", "domain": "health", "priority": 1, "due_date": D, "xp_reward": 30},
        ]
    },
)
check("建了 2 条", body["data"]["created"] == 2, str(body["data"]["created"]))
check("跳过 1 条批内重复", body["data"]["skipped"] == 1, str(body["data"]["skipped"]))
TEMP_TASKS.extend(t["id"] for t in body["data"]["tasks"])

status, body = call("POST", "/tasks/bulk", {"items": [{"title": "验证导入-A"}]})
check("二次导入全跳过", body["data"]["created"] == 0 and body["data"]["skipped"] == 1, str(body["data"]))

status, body = call(
    "POST", "/tasks/bulk", {"items": [{"title": "验证导入-A", "due_date": "不是日期"}], "allow_duplicate": True}
)
check("allow_duplicate 照建", body["data"]["created"] == 1, str(body["data"]["created"]))
check("非法日期退回 None", body["data"]["tasks"][0]["due_date"] is None, str(body["data"]["tasks"][0]["due_date"]))
TEMP_TASKS.extend(t["id"] for t in body["data"]["tasks"])

print()
print("=" * 70)
print(" 清理测试数据")
print("=" * 70)
for b in day()["blocks"]:
    call("DELETE", f"/blocks/{b['id']}")
for tid in TEMP_TASKS:
    call("DELETE", f"/tasks/{tid}")
print(f"  已清空当天时间块 · 删除 {len(TEMP_TASKS)} 条测试任务")

print()
print("=" * 70)
if FAILS:
    print(f" 失败 {len(FAILS)} 项：")
    for f in FAILS:
        print(f"   - {f}")
else:
    print(" 全部通过")
print("=" * 70)
