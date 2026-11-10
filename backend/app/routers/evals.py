"""Agent 行为评测接口。

和 `/knowledge/eval` 的分工：那边评的是「检索链路」，这里评的是
「一句话进来，路由 / 解析 / 工具选择对不对」。两套指标互补，缺一不可。
"""
from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ..agents import eval_harness
from ..schemas import Envelope
from .common import ok

router = APIRouter(prefix="/evals", tags=["evals"])


class EvalRunIn(BaseModel):
    engine: str = Field(default="auto", description="auto / rule / llm")
    kinds: list[str] | None = Field(default=None, description="只跑某几类：intent / parse / action")


@router.get("/cases", response_model=Envelope[dict])
def list_cases():
    """看评测集本身。用例是代码里的常量，不做增删接口——
    能被随手改掉的评测集，等于没有评测集。"""
    return ok(
        {
            "intent": [
                {"id": c["id"], "input": c["input"], "expect": c["expect"],
                 "strict": c["strict"], "note": c["note"]}
                for c in eval_harness.INTENT_CASES
            ],
            "parse": [
                {"id": c["id"], "input": c["input"], "expect": c["expect"],
                 "strict": c["strict"], "note": c["note"]}
                for c in eval_harness.PARSE_CASES
            ],
            "action": [
                {"id": c["id"], "input": c["input"], "expect": c["expect"],
                 "strict": c["strict"], "note": c["note"]}
                for c in eval_harness.ACTION_CASES
            ],
            "total": len(eval_harness.INTENT_CASES)
            + len(eval_harness.PARSE_CASES)
            + len(eval_harness.ACTION_CASES),
            "fixture_tasks": len(eval_harness.FIXTURE_CTX["tasks_todo"]),
            "fixture_habits": len(eval_harness.FIXTURE_CTX["habits"]),
        }
    )


@router.post("/run", response_model=Envelope[dict])
def run_eval(body: EvalRunIn):
    """跑一遍评测。只读，不碰数据库，不产生任何副作用。"""
    if body.engine not in ("auto", "rule", "llm"):
        body.engine = "auto"
    return ok(eval_harness.run(body.engine, body.kinds))


@router.get("/compare", response_model=Envelope[dict])
def compare_engines(with_llm: bool = Query(default=True)):
    """规则 / 线上 / 纯模型并排跑，回答「模型到底值不值这个钱」。

    `with_llm=false` 时只跑规则和线上策略，避免每次打开页面都烧一遍 token。
    """
    if not with_llm:
        auto = eval_harness.run("auto")
        rule = eval_harness.run("rule")
        gain = round(auto["accuracy"] - rule["accuracy"], 4)
        return ok(
            {
                "rows": [
                    {"engine": "rule", "label": "纯规则（零成本）", "accuracy": rule["accuracy"],
                     "passed": rule["passed"], "scored": rule["scored"], "llm_calls": 0},
                    {"engine": "auto", "label": "线上策略（规则优先）", "accuracy": auto["accuracy"],
                     "passed": auto["passed"], "scored": auto["scored"], "llm_calls": auto["llm_calls"]},
                ],
                "rule": rule,
                "auto": auto,
                "llm": None,
                "llm_enabled": eval_harness.llm.available(),
                "verdict": f"未跑纯模型对比。线上策略比纯规则高 {gain * 100:.1f} 个百分点。",
            }
        )
    return ok(eval_harness.compare())
