"""P18 验证：多轮对话的追问按钮。

改之前是每个 Agent 写死三条静态字符串，问「我这周状态怎么样」和问「帮我拆目标」
返回的追问一模一样——点了必然答非所问。这里验的是「追问真的跟这一轮有关」。

覆盖：
  N1. 每轮都返回 3~5 条，且都是非空字符串
  N2. 动作后置：刚建的任务会出现在追问里（带标题）
  N3. 缺口追问钉在真实目标上，并带真实数字
  N3b. 追问带真实数字（进度 / 分数 / 次数）
  N4. 问题点了名就钉在它身上：问 FastAPI 目标，追问必须提到这个目标
  N5. 不把本轮问题原样推回来
  N6. 不推最近几轮已经问过的
  N7. 同一个对象不被追问两次
  N8. 不同 Agent 问不同问题，追问集合要不一样（不是静态三条）
  N9. 完全没有动作、没有引用的纯问答也至少 3 条
  N10. /route 分派后也带追问（总览页那张卡片要用）
  N11. weekly_stats 工具真的能跑通（此前一直 KeyError，靠降级掩盖）
  N12. 追问不以问号结尾以外的怪字符收尾，长度在可点范围
  N13. 连续追问三轮，每轮追问都跟着变
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode() or "{}"
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {}


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'OK  ' if ok else 'FAIL'} {label}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILS.append(label)


def head(title: str) -> None:
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


def chat(code: str, message: str, conv_id: int | None = None) -> dict:
    body: dict = {"message": message}
    if conv_id:
        body["conversation_id"] = conv_id
    _, got = call("POST", f"/agents/{code}/chat", body)
    return got.get("data") or {}


# ======================================================================
head("N. 追问按钮")
# ======================================================================

# ---- N1 数量与形状 ----
cases = [
    ("planner", "帮我记一下明天下午三点前写完接口文档"),
    ("planner", "我这周状态怎么样"),
    ("guardian", "记账这个习惯最近怎么样"),
    ("coach", "我这个 FastAPI 目标进展如何"),
    ("banker", "这个月储蓄率怎么样"),
    ("reviewer", "帮我复盘一下这周"),
]
results: dict[str, dict] = {}
for code, q in cases:
    results[f"{code}|{q}"] = chat(code, q)

counts = {k: len(v.get("suggestions") or []) for k, v in results.items()}
ok_count = all(3 <= n <= 5 for n in counts.values())
check("N1 每轮 3~5 条追问", ok_count, str(counts))

all_sug = [s for v in results.values() for s in (v.get("suggestions") or [])]
ok_shape = all(isinstance(s, str) and 4 <= len(s) <= 40 for s in all_sug)
check("N12 追问都是 4~40 字的短句", ok_shape, f"共 {len(all_sug)} 条")

# ---- N2 动作后置 ----
create = results["planner|帮我记一下明天下午三点前写完接口文档"]
sug = create.get("suggestions") or []
actions = [a for a in (create.get("actions") or []) if a.get("ok")]
task_title = ""
for action in actions:
    if action.get("name") == "create_task":
        task_title = (action.get("args") or {}).get("title") or ""
check(
    "N2 刚建的任务出现在追问里",
    bool(task_title) and any(task_title in s for s in sug),
    f"任务「{task_title}」/ 命中={[s for s in sug if task_title in s]}",
)

# ---- N3 缺口追问要钉在真实数据上 ----
# 注意别拿 /dashboard/overview 的 overdue_count 来比：那个接口根本没有这个字段
# （逾期信息在 top_tasks 里），取回来是 None，比出来永远是 0，等于没测。
_, goals_res = call("GET", "/goals")
goal_titles = [g["title"] for g in (goals_res.get("data") or []) if g.get("status") == "active"]
pinned = [s for s in all_sug if any(t and t in s for t in goal_titles)]
numeric = [s for s in all_sug if any(ch.isdigit() for ch in s)]
check(
    "N3 缺口追问钉在真实目标上",
    len(pinned) >= 2,
    f"命中 {len(pinned)} 条：{pinned[:2]}",
)
check(
    "N3b 追问带真实数字（进度 / 分数 / 次数）",
    len(numeric) >= 3,
    f"{len(numeric)} 条：{numeric[:2]}",
)

# ---- N4 问题点了名就钉在它身上 ----
coach = results["coach|我这个 FastAPI 目标进展如何"]
coach_sug = coach.get("suggestions") or []
check(
    "N4 追问提到用户问的那个目标",
    any("FastAPI" in s for s in coach_sug),
    str([s for s in coach_sug if "FastAPI" in s]),
)

banker = results["banker|这个月储蓄率怎么样"]
banker_sug = banker.get("suggestions") or []
check(
    "N4b 财务问题不推健康目标",
    not any("体重" in s for s in banker_sug),
    str([s for s in banker_sug if "体重" in s]),
)

# ---- N5 不推本轮问题 ----
echo = []
for key, data in results.items():
    question = key.split("|", 1)[1]
    for s in data.get("suggestions") or []:
        if s.strip() == question.strip():
            echo.append((question, s))
check("N5 不把本轮问题原样推回来", not echo, str(echo))

# ---- N6 不推历史已问过的 ----
first = chat("planner", "帮我记一下明天下午三点前写完接口文档")
conv = first.get("conversation_id")
second = chat("planner", "那今天还剩什么", conv)
second_sug = second.get("suggestions") or []
history_echo = [s for s in second_sug if s == "帮我记一下明天下午三点前写完接口文档"]
check(
    "N6 多轮里不推上一轮问过的问题",
    not history_echo and 3 <= len(second_sug) <= 5,
    f"第 2 轮 {len(second_sug)} 条 · 回推 {len(history_echo)} 条",
)

# ---- N7 同一对象不追问两次 ----
def entities(items: list[str]) -> list[str]:
    out = []
    for s in items:
        if "「" in s and "」" in s:
            out.append(s[s.index("「") + 1 : s.index("」")])
    return out


dup = []
for key, data in results.items():
    ents = entities(data.get("suggestions") or [])
    if len(ents) != len(set(ents)):
        dup.append((key, ents))
check("N7 同一个对象不被追问两次", not dup, str(dup))

# ---- N8 不同 Agent 的追问要有区分度 ----
planner_sug = set(results["planner|我这周状态怎么样"].get("suggestions") or [])
guardian_sug = set(results["guardian|记账这个习惯最近怎么样"].get("suggestions") or [])
reviewer_sug = set(results["reviewer|帮我复盘一下这周"].get("suggestions") or [])
overlap = len(planner_sug & guardian_sug & reviewer_sug)
check(
    "N8 不同 Agent 的追问不雷同",
    len(planner_sug - guardian_sug) >= 2 and len(guardian_sug - planner_sug) >= 2,
    f"planner 独有 {len(planner_sug - guardian_sug)} 条 / guardian 独有 {len(guardian_sug - planner_sug)} 条 / 三方共现 {overlap} 条",
)

# ---- N9 纯问答也够 3 条 ----
plain = chat("planner", "随便聊两句")
plain_sug = plain.get("suggestions") or []
check(
    "N9 没有动作和引用时也至少 3 条",
    len(plain_sug) >= 3,
    f"{len(plain_sug)} 条：{plain_sug[:2]}",
)

# ---- N10 /route 也带追问 ----
_, routed = call("POST", "/route", {"message": "我这周总是熬夜，怎么办"})
route_data = routed.get("data") or {}
route_sug = route_data.get("suggestions") or []
check(
    "N10 全局分派后也返回追问",
    3 <= len(route_sug) <= 5,
    f"{len(route_sug)} 条：{route_sug[:2]}",
)

# ---- N11 weekly_stats 工具能跑通 ----
stats = chat("reviewer", "帮我统计一下这周")
stats_actions = [a for a in (stats.get("actions") or []) if a.get("name") == "weekly_stats"]
stats_ok = [a for a in stats_actions if a.get("ok")]
check(
    "N11 weekly_stats 工具能成功执行",
    bool(stats_ok),
    (stats_ok[0].get("summary") if stats_ok else str(stats_actions)),
)

# ---- N13 连续追问三轮，追问要跟着变 ----
round1 = chat("planner", "帮我记一下明天下午三点前写完接口文档")
cid = round1.get("conversation_id")
round2 = chat("planner", "今天还剩什么", cid)
round3 = chat("planner", "那我先做哪件", cid)
sets = [
    set(round1.get("suggestions") or []),
    set(round2.get("suggestions") or []),
    set(round3.get("suggestions") or []),
]
all_same = sets[0] == sets[1] == sets[2]
check(
    "N13 连续三轮追问不是同一套",
    not all_same,
    f"轮间差异 {len(sets[0] - sets[1])} / {len(sets[1] - sets[2])}",
)

print()
print("=" * 72)
if FAILS:
    print(f"结果：{len(FAILS)} 项失败")
    for item in FAILS:
        print(f"  - {item}")
    raise SystemExit(1)
print("结果：全部通过")
print("=" * 72)
