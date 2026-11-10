"""P17 验证：Agent 端到端评测台 / 成本与降级看板 / 沙盘反向求解。

覆盖：
  J1. 评测集可获取，三类用例齐全
  J2. 纯规则能跑，返回结构完整
  J3. 线上策略准确率不低于纯规则（模型只在规则拿不准时才被叫）
  J4. 歧义样例不计分（scored < total）
  J5. 分类成绩三项齐全且 accuracy 在 0~1
  J6. 纯模型模式跳过工具选择类（模型版会写库）
  J7. 评测是只读的：跑完任务/目标数不变
  J8. 非法引擎名回落到 auto，不 500
  J9. 逐条结果带 expect / got / detail，失败项能定位
  J10. compare 的 verdict 是一句人话

  K1. 成本汇总字段齐全
  K2. 总花费 = 各 Agent 花费之和（口径一致）
  K3. token 总量 = 入 + 出
  K4. 降级率在 0~1，且 degraded 数不超过总调用数
  K5. 按天趋势的 runs 之和等于总数
  K6. price_note 说明单价来源（不让人误当账单）
  K7. 最近调用明细可查，字段齐全
  K8. days 越界被拒
  K9. 降级采集：record_failure 会让 degraded=True 且带原因
  K10. 用量采集：record_usage 正确累加 prompt/completion token 并算出成本
  K11. apply_usage 把用量写进 AgentRun
  K12. 降级判定不靠 engine 反推（rule 引擎但没失败，不算降级）

  L1. 反向求解：可达时给出投入
  L2. 目标已达标时 required 为 0
  L3. 目标超过天花板时 reachable=False
  L4. 不可达时带 why_not，且说明卡在哪一项
  L5. 不可达时 required 为 None（不硬凑数字）
  L6. 天花板 <= 100 且 >= 当前分
  L7. 目标越高，需要的投入越多（单调性）
  L8. 参数越界被拒
  L9. 有习惯的维度给出替代路径
  L10. 反向求解只读：跑完任务数不变
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = "http://127.0.0.1:8000/api"
FAILS: list[str] = []

# 有几条断言要看后端的采集逻辑（降级 / 用量），光靠 HTTP 测不出来，
# 所以把 backend 加进 sys.path 直接调模块。这里不连库，只调纯函数。
sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))
from app.agents import llm  # noqa: E402
from app.models import AgentRun  # noqa: E402

STAMP = datetime.now().strftime("%H%M%S")


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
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


def count(path: str, key: str) -> int:
    st, got = call("GET", path)
    data = got.get("data") or {}
    rows = data if isinstance(data, list) else data.get(key) or []
    return len(rows)


# ======================================================================
head("J. Agent 端到端评测台")
# ======================================================================
st, got = call("GET", "/evals/cases")
cs = got.get("data") or {}
check(
    "J1 评测集可获取，三类用例齐全",
    st == 200 and all(k in cs for k in ("intent", "parse", "action")) and cs.get("total", 0) >= 20,
    f"total={cs.get('total')} 夹具 {cs.get('fixture_tasks')} 任务 / {cs.get('fixture_habits')} 习惯",
)

st, rule = call("POST", "/evals/run", {"engine": "rule"})
r = rule.get("data") or {}
check(
    "J2 纯规则能跑，返回结构完整",
    st == 200
    and all(k in r for k in ("accuracy", "passed", "scored", "by_kind", "cases", "elapsed_ms"))
    and r.get("llm_calls") == 0,
    f"accuracy={r.get('accuracy')} llm_calls={r.get('llm_calls')} {r.get('elapsed_ms')}ms",
)

st, auto = call("POST", "/evals/run", {"engine": "auto"})
a = auto.get("data") or {}
check(
    "J3 线上策略准确率不低于纯规则",
    st == 200 and float(a.get("accuracy") or 0) >= float(r.get("accuracy") or 0),
    f"rule={r.get('accuracy')} auto={a.get('accuracy')}",
)

check(
    "J4 歧义样例不计分",
    int(a.get("scored") or 0) < int(a.get("total") or 0)
    and any(not c.get("strict") for c in (a.get("cases") or [])),
    f"scored={a.get('scored')} / total={a.get('total')}",
)

kinds = a.get("by_kind") or {}
check(
    "J5 分类成绩三项齐全且 accuracy 在 0~1",
    all(k in kinds for k in ("intent", "parse", "action"))
    and all(0.0 <= float(v.get("accuracy") or 0) <= 1.0 for v in kinds.values()),
    str({k: v.get("accuracy") for k, v in kinds.items()}),
)

st, model = call("POST", "/evals/run", {"engine": "llm"})
m = model.get("data") or {}
check(
    "J6 纯模型模式跳过工具选择类",
    st == 200 and "action" not in (m.get("kinds_run") or []) and "action" not in (m.get("by_kind") or {}),
    f"kinds_run={m.get('kinds_run')}",
)

# 只读：跑完前后任务数、目标数应一致
before = (count("/tasks", "tasks"), count("/goals", "goals"))
call("POST", "/evals/run", {"engine": "auto"})
after = (count("/tasks", "tasks"), count("/goals", "goals"))
check("J7 评测是只读的", before == after, f"任务/目标 {before} → {after}")

st, weird = call("POST", "/evals/run", {"engine": "不存在的引擎"})
check(
    "J8 非法引擎名回落到 auto，不 500",
    st == 200 and (weird.get("data") or {}).get("engine") == "auto",
    f"status={st} engine={(weird.get('data') or {}).get('engine')}",
)

bad_cases = [c for c in (a.get("cases") or []) if not c.get("pass")]
check(
    "J9 逐条结果带 expect / got / detail",
    all(all(k in c for k in ("expect", "got", "detail")) for c in (a.get("cases") or [])),
    f"失败 {len(bad_cases)} 条" + (f"，例：{bad_cases[0]['id']} {bad_cases[0]['detail'][:40]}" if bad_cases else ""),
)

st, cmp_data = call("GET", "/evals/compare?with_llm=false")
c = cmp_data.get("data") or {}
check(
    "J10 compare 的 verdict 是一句人话",
    st == 200 and len(str(c.get("verdict") or "")) >= 10 and len(c.get("rows") or []) >= 2,
    str(c.get("verdict"))[:60],
)

# ======================================================================
head("K. 成本与降级看板")
# ======================================================================
st, cost = call("GET", "/cost/summary?days=7")
cs2 = cost.get("data") or {}
t = cs2.get("total") or {}
check(
    "K1 成本汇总字段齐全",
    st == 200
    and all(k in t for k in ("runs", "tokens", "cost", "degrade_rate", "p95_latency", "llm_rate"))
    and all(k in cs2 for k in ("trend", "agents", "engines", "price_note")),
    f"runs={t.get('runs')} cost={t.get('cost')}",
)

agent_cost = round(sum(float(x.get("cost") or 0) for x in (cs2.get("agents") or [])), 6)
check(
    "K2 总花费 = 各 Agent 花费之和",
    abs(agent_cost - float(t.get("cost") or 0)) < 1e-6,
    f"total={t.get('cost')} sum={agent_cost}",
)

check(
    "K3 token 总量 = 入 + 出",
    int(t.get("tokens") or 0) == int(t.get("tokens_in") or 0) + int(t.get("tokens_out") or 0),
    f"{t.get('tokens_in')} + {t.get('tokens_out')} = {t.get('tokens')}",
)

check(
    "K4 降级率在 0~1，且降级数不超过总调用数",
    0.0 <= float(t.get("degrade_rate") or 0) <= 1.0
    and int(t.get("degraded") or 0) <= int(t.get("runs") or 0),
    f"{t.get('degraded')} / {t.get('runs')}",
)

trend_runs = sum(int(x.get("runs") or 0) for x in (cs2.get("trend") or []))
check(
    "K5 按天趋势的 runs 之和等于总数",
    trend_runs == int(t.get("runs") or 0),
    f"trend={trend_runs} total={t.get('runs')}",
)

check(
    "K6 price_note 说明单价来源",
    "百万 token" in str(cs2.get("price_note") or ""),
    str(cs2.get("price_note"))[:48],
)

st, recent = call("GET", "/cost/recent?limit=5")
rows = recent.get("data") or []
check(
    "K7 最近调用明细可查，字段齐全",
    st == 200
    and all(
        all(k in x for k in ("id", "agent_code", "engine", "tokens_in", "cost", "degraded"))
        for x in rows
    ),
    f"{len(rows)} 条",
)

st, _ = call("GET", "/cost/summary?days=999")
st2, _ = call("GET", "/cost/recent?limit=0")
check("K8 days / limit 越界被拒", st == 422 and st2 == 422, f"{st}/{st2}")

# 以下四条直接调模块，因为它们在 HTTP 层看不出来
llm.reset_usage()
llm.record_failure("TestTimeout: 模拟超时")
u = llm.usage()
check(
    "K9 降级采集：record_failure 会让 degraded=True 且带原因",
    u["degraded"] is True and u["llm_failed"] == 1 and "TestTimeout" in u["degrade_reason"],
    f"failed={u['llm_failed']} reason={u['degrade_reason'][:24]}",
)

llm.reset_usage()
llm.record_usage({"usage": {"prompt_tokens": 1000, "completion_tokens": 500}})
llm.record_usage({"usage": {"prompt_tokens": 2000, "completion_tokens": 300}})
u = llm.usage()
check(
    "K10 用量采集正确累加并算出成本",
    u["tokens_in"] == 3000 and u["tokens_out"] == 800 and u["llm_calls"] == 2 and u["cost_cny"] > 0,
    f"in={u['tokens_in']} out={u['tokens_out']} calls={u['llm_calls']} cost={u['cost_cny']}",
)

run = AgentRun(agent_code="planner", trigger_event="test", input_summary="", output_text="")
llm.apply_usage(run)
check(
    "K11 apply_usage 把用量写进 AgentRun",
    run.tokens_in == 3000 and run.tokens_out == 800 and run.cost_cny > 0 and run.degraded is False,
    f"{run.tokens_in}/{run.tokens_out} cost={run.cost_cny}",
)

# 关键：engine=rule 但没发生过失败，不能算降级。
# 事件触发、定时推送本来就是规则跑的，把它们算进降级率会让这个指标虚高十倍。
llm.reset_usage()
run2 = AgentRun(agent_code="guardian", trigger_event="trigger.fired", input_summary="", output_text="")
run2.engine = "rule"
llm.apply_usage(run2)
check(
    "K12 降级判定不靠 engine 反推",
    run2.degraded is False and run2.degrade_reason == "",
    f"engine={run2.engine} degraded={run2.degraded}",
)

# ======================================================================
head("L. 沙盘反向求解")
# ======================================================================
st, base = call("GET", "/simulate/baseline")
st_cur, radar = call("GET", "/dashboard/overview")
radar_rows = (radar.get("data") or {}).get("radar") or []
cur = {x.get("domain"): int(x.get("score") or 0) for x in radar_rows}
domain = "knowledge"
cur_score = cur.get(domain, 0)

st, solved = call("POST", "/simulate/solve",
                  {"domain": domain, "target_score": min(99, cur_score + 5), "horizon_days": 90})
sv = solved.get("data") or {}
check(
    "L1 反向求解：可达时给出投入",
    st == 200 and sv.get("reachable") is True and (sv.get("required") or {}).get("extra_tasks_per_week") is not None,
    f"{sv.get('current')}→{sv.get('target')} 每周 {(sv.get('required') or {}).get('extra_tasks_per_week')} 个",
)

st, done = call("POST", "/simulate/solve",
                {"domain": domain, "target_score": max(1, cur_score - 5), "horizon_days": 90})
dv = done.get("data") or {}
# 注意别写 `x or -1`：required 正常返回的就是 0.0，而 0.0 是 falsy，
# 会被 `or` 吞成 -1，然后断言永远失败。这个坑我踩了一次。
done_need = (dv.get("required") or {}).get("extra_done_total")
check(
    "L2 目标已达标时 required 为 0",
    st == 200
    and dv.get("reachable") is True
    and isinstance(done_need, (int, float))
    and float(done_need) == 0.0,
    f"current={dv.get('current')} target={dv.get('target')} need={done_need}",
)

st, far = call("POST", "/simulate/solve",
               {"domain": domain, "target_score": 100, "horizon_days": 90})
fv = far.get("data") or {}
check(
    "L3 目标超过天花板时 reachable=False",
    st == 200 and fv.get("reachable") is False,
    f"天花板 {fv.get('max_reachable')} 目标 {fv.get('target')}",
)

check(
    "L4 不可达时带 why_not，且说明卡在哪一项",
    len(str(fv.get("why_not") or "")) >= 20 and "·" in str(fv.get("why_not") or ""),
    str(fv.get("why_not"))[:56].replace("\n", " | "),
)

check(
    "L5 不可达时 required 为 None（不硬凑数字）",
    fv.get("required") is None,
    str(fv.get("required")),
)

check(
    "L6 天花板 <= 100 且 >= 当前分",
    isinstance(fv.get("max_reachable"), int)
    and int(fv.get("max_reachable")) <= 100
    and int(fv.get("max_reachable")) >= int(fv.get("current") or 0),
    f"{fv.get('current')} <= {fv.get('max_reachable')} <= 100",
)

# 单调性：目标越高，需要的投入不能更少
lo_target = min(99, cur_score + 2)
hi_target = min(99, cur_score + 8)
_, lo_got = call("POST", "/simulate/solve",
                 {"domain": domain, "target_score": lo_target, "horizon_days": 90})
_, hi_got = call("POST", "/simulate/solve",
                 {"domain": domain, "target_score": hi_target, "horizon_days": 90})
lo_need = float(((lo_got.get("data") or {}).get("required") or {}).get("extra_done_total") or 0)
hi_need = float(((hi_got.get("data") or {}).get("required") or {}).get("extra_done_total") or 0)
check(
    "L7 目标越高，需要的投入越多",
    hi_need >= lo_need,
    f"目标 {lo_target} 需要 {lo_need}，目标 {hi_target} 需要 {hi_need}",
)

st, _ = call("POST", "/simulate/solve", {"domain": domain, "target_score": 0, "horizon_days": 90})
st2, _ = call("POST", "/simulate/solve", {"domain": domain, "target_score": 90, "horizon_days": 1})
check("L8 参数越界被拒", st == 422 and st2 == 422, f"{st}/{st2}")

# 有习惯的维度才能走「提打卡率」这条路；知识域恰好有习惯，用它验证。
# 断言要收紧：只要目标没超过 habit_cap，就必须给出替代路径，否则等于白算了一遍
st, alt = call("POST", "/simulate/solve",
               {"domain": "knowledge", "target_score": min(99, cur_score + 5), "horizon_days": 90})
av = alt.get("data") or {}
alt_ok = True
if av.get("habit_cap") is not None and int(av.get("target") or 0) <= int(av.get("habit_cap")):
    alt_ok = (av.get("alternative") or {}).get("by") == "提打卡率"
check(
    "L9 有习惯的维度给出替代路径",
    alt_ok,
    f"habit_cap={av.get('habit_cap')} alt={(av.get('alternative') or {}).get('hint', '（无）')[:34]}",
)

before_tasks = count("/tasks", "tasks")
call("POST", "/simulate/solve", {"domain": domain, "target_score": 95, "horizon_days": 90})
after_tasks = count("/tasks", "tasks")
check("L10 反向求解只读", before_tasks == after_tasks, f"{before_tasks} → {after_tasks}")

# ======================================================================
print()
print("=" * 72)
if FAILS:
    print(f"结果：{len(FAILS)} 项失败")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("结果：全部通过")
print("=" * 72)
