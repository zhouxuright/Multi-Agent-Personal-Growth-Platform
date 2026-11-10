"""LLM 客户端：OpenAI 兼容协议，统一超时与降级。"""
from __future__ import annotations

import json
import threading

import httpx

from ..config import settings

# ---------------------------------------------------------------- 用量采集
# 一次 HTTP 请求内可能调用多次 LLM（意图路由 → 工具循环 → 总结），
# 逐次写库既慢又碎，所以在请求维度累加，最后一次性落到 `agent_runs`。
#
# 用线程本地而不是 ContextVar：FastAPI 的同步路由跑在线程池里，
# 一个请求全程在同一线程，threading.local 正好对应「一次请求」。
# ContextVar 在 sync 路由里不会跨线程传播，反而会串味。
_local = threading.local()


def _slot() -> dict:
    if not hasattr(_local, "u"):
        _local.u = {"in": 0, "out": 0, "calls": 0, "failed": 0, "reason": ""}
    return _local.u


def reset_usage() -> None:
    """每个请求开始时清零。由 `main.py` 的中间件统一调用。"""
    _local.u = {"in": 0, "out": 0, "calls": 0, "failed": 0, "reason": ""}


def record_usage(data: dict) -> None:
    """从一次成功的响应里累加 token。`usage` 缺失时按 0 计，不猜。"""
    u = _slot()
    usage = (data or {}).get("usage") or {}
    u["in"] += int(usage.get("prompt_tokens") or 0)
    u["out"] += int(usage.get("completion_tokens") or 0)
    u["calls"] += 1


def record_failure(reason: str = "") -> None:
    """记录一次「想用 LLM 但没成功」。

    这个计数是降级率的唯一依据。不能用「`engine == 'rule'`」反推——
    事件触发的规则调用本来就不打算用模型，算进去会让降级率虚高十倍。
    """
    u = _slot()
    u["failed"] += 1
    if reason and not u["reason"]:
        u["reason"] = reason[:118]


def usage() -> dict:
    """当前请求的累计用量 + 估算成本。"""
    u = _slot()
    cost = (
        u["in"] * settings.LLM_PRICE_IN / 1_000_000
        + u["out"] * settings.LLM_PRICE_OUT / 1_000_000
    )
    return {
        "tokens_in": u["in"],
        "tokens_out": u["out"],
        "llm_calls": u["calls"],
        "llm_failed": u["failed"],
        "cost_cny": round(cost, 8),
        "degraded": u["failed"] > 0,
        "degrade_reason": u["reason"],
    }


def apply_usage(run) -> None:
    """把当前请求的用量写到一条 `AgentRun` 上。

    所有写 `AgentRun` 的地方都该调一次。漏调不会报错，只是那条记录的
    token 是 0——所以宁可多调，不能少调。
    """
    u = usage()
    run.tokens_in = u["tokens_in"]
    run.tokens_out = u["tokens_out"]
    run.cost_cny = u["cost_cny"]
    run.degraded = u["degraded"]
    run.degrade_reason = u["degrade_reason"]


def available() -> bool:
    return settings.llm_enabled


def chat_completion(
    messages: list[dict],
    temperature: float = 0.6,
    max_tokens: int = 900,
    json_mode: bool = False,
) -> str | None:
    """返回模型文本，失败返回 None（调用方负责降级）。"""
    if not settings.llm_enabled:
        return None
    body: dict = {
        "model": settings.LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    try:
        resp = httpx.post(
            f"{settings.LLM_BASE_URL.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.LLM_API_KEY}",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=settings.LLM_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        record_usage(data)
        text = data["choices"][0]["message"]["content"]
        return (text or "").strip() or None
    except Exception as exc:
        record_failure(f"{type(exc).__name__}: {exc}")
        return None


def chat_message(
    messages: list[dict],
    temperature: float = 0.6,
    max_tokens: int = 900,
    tools: list[dict] | None = None,
) -> dict | None:
    """返回完整的 assistant message（可能带 tool_calls），失败返回 None。"""
    if not settings.llm_enabled:
        return None
    body: dict = {
        "model": settings.LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    try:
        resp = httpx.post(
            f"{settings.LLM_BASE_URL.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.LLM_API_KEY}",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=settings.LLM_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        record_usage(data)
        return data["choices"][0]["message"]
    except Exception as exc:
        record_failure(f"{type(exc).__name__}: {exc}")
        return None


def extract_json(text: str) -> dict | None:
    """从模型输出里稳健地抠出 JSON 对象。"""
    if not text:
        return None
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1] if "```" in text[3:] else text
        text = text.replace("json", "", 1).strip()
    try:
        return json.loads(text)
    except Exception:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except Exception:
                return None
    return None


# ---------------------------------------------------------------- 流式
def _merge_tool_call(acc: dict[int, dict], piece: dict) -> None:
    """把流式返回的 tool_calls 增量拼成完整调用。

    OpenAI 协议里 `delta.tool_calls` 是**分片**的：第一片带 `id` 和 `function.name`，
    后面的片只带 `function.arguments` 的片段，靠 `index` 归组。所以不能每片
    当成一个新调用，必须按 index 累积——否则一次工具调用会被当成五六次。
    """
    idx = int(piece.get("index") or 0)
    slot = acc.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
    if piece.get("id"):
        slot["id"] = piece["id"]
    fn = piece.get("function") or {}
    if fn.get("name"):
        slot["function"]["name"] = fn["name"]
    if fn.get("arguments"):
        slot["function"]["arguments"] += fn["arguments"]


def stream_chat_message(
    messages: list[dict],
    temperature: float = 0.7,
    max_tokens: int = 800,
    tools: list[dict] | None = None,
):
    """流式调用，逐块产出。

    产出三元组 `(kind, payload)`：
    - `("delta", "一段文本")` —— 边生成边给，前端据此做打字机
    - `("tool_calls", [...])` —— 本轮没有文本、只有工具调用时，在结尾一次性给出
    - `("done", None)` —— 正常结束

    调用方要自己兜住异常：这个函数在 HTTP 层失败时抛 `RuntimeError`，
    因为流已经开始了，没法再「返回 None 让上层降级」——上层只能把错误
    推给前端，然后自己走规则兜底。
    """
    if not settings.llm_enabled:
        raise RuntimeError("LLM 未启用")

    body: dict = {
        "model": settings.LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
        # 让服务端在最后一个 chunk 带上 usage，否则流式下统计不到 token
        "stream_options": {"include_usage": True},
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"

    calls: dict[int, dict] = {}
    try:
        with httpx.stream(
            "POST",
            f"{settings.LLM_BASE_URL.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.LLM_API_KEY}",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=settings.LLM_TIMEOUT,
        ) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    break
                try:
                    chunk = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                # usage 可能出现在任意 chunk（通常最后一个），有就记
                if chunk.get("usage"):
                    record_usage(chunk)

                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    for piece in delta.get("tool_calls") or []:
                        _merge_tool_call(calls, piece)
                    text = delta.get("content")
                    if text:
                        yield "delta", text
    except Exception as exc:
        record_failure(f"{type(exc).__name__}: {exc}")
        raise RuntimeError(f"流式调用失败：{type(exc).__name__}: {exc}") from exc

    if calls:
        yield "tool_calls", [calls[i] for i in sorted(calls)]
    yield "done", None

