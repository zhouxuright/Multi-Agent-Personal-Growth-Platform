"""RAG 与 LLM 之间的薄桥接。

单独一层的理由：rag 包要能在「没有 LLM」的情况下完整工作（规则重排、纯检索）。
把所有 LLM 调用收在这里，一是方便统一做可用性判断，二是避免 rag 里散落
`if available()` 的判空——那种判空漏一处，整条链路就在没 key 的机器上崩。
"""
from __future__ import annotations

from ..agents.llm import available, chat_completion, extract_json


def llm_chat(
    messages: list[dict],
    temperature: float = 0.0,
    max_tokens: int = 300,
    json_mode: bool = False,
) -> str | None:
    """不可用时直接返回 None，调用方一律走降级分支。"""
    if not available():
        return None
    return chat_completion(messages, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode)


__all__ = ["llm_chat", "extract_json", "available"]
