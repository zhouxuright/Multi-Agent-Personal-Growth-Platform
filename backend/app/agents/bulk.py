"""批量录入：一次贴 20 行，逐行解析成任务，确认后再写。

手动一条条建任务的问题不是慢，是**建到第 5 条就停了**——
剩下 15 条留在脑子里，于是「记录」这件事本身变成了负担。

三件事：

1. `split_lines()` 把粘贴的文本切成行：去掉 Markdown 列表符、编号、
   复选框，跳过空行和明显是标题的行。
2. `parse_bulk()` 逐行解析，并和已有任务比对，标出重复。
3. `create_bulk()` 只写用户确认过的那些。

**为什么默认不逐行调 LLM**：20 行就是 20 次请求，慢且贵，
而且绝大多数行的规则解析已经够用（日期、优先级、领域都是显式写的）。
只在用户主动打开 `use_llm` 时，才对置信度低的那些行补一次模型调用。
"""
from __future__ import annotations

import re
from datetime import date

from ..models import Task
from .parser import parse_by_llm, parse_by_rule

# 行首的列表符号：- * • 1. 1、 [ ] [x] 等
BULLET_RE = re.compile(r"^\s*(?:[-*•·]|\d+[.)、]|\[[ xX]?\])\s*")

# 显式领域标签：#工作 #健康
TAG_DOMAIN = {
    "工作": "efficiency",
    "效率": "efficiency",
    "开发": "efficiency",
    "健康": "health",
    "运动": "health",
    "学习": "knowledge",
    "阅读": "knowledge",
    "理财": "finance",
    "财务": "finance",
    "心理": "mind",
    "情绪": "mind",
    "复盘": "mind",
}
TAG_RE = re.compile(r"#([^\s#]{1,6})")

# 明显不是任务的短行（纯标题、纯符号）
SKIP_RE = re.compile(r"^[#=\-\s]*$")

# 已勾选的复选框：这些是「已经做完的」，不该再建一条待办
DONE_ITEM_RE = re.compile(r"^\s*(?:[-*•·]\s*)?\[[xX]\]")


def split_lines(text: str) -> list[tuple[int, str]]:
    """切成 (行号, 内容)。行号保留是为了报错时能指回原文第几行。"""
    out: list[tuple[int, str]] = []
    for idx, raw in enumerate((text or "").splitlines(), start=1):
        if DONE_ITEM_RE.match(raw):
            continue
        line = BULLET_RE.sub("", raw).strip()
        if not line or SKIP_RE.match(line):
            continue
        # Markdown 标题（## 这周要做的事）不是任务。但如果这个 # 是领域标签
        # （#工作），整行就是一条任务，不能跳。
        if line.startswith("#") and not any(t in TAG_DOMAIN for t in TAG_RE.findall(line)):
            continue
        if len(line) > 160:
            line = line[:160]
        out.append((idx, line))
    return out


def _tag_domain(line: str) -> tuple[str | None, str]:
    """吃掉行里的 #领域 标签，返回 (领域, 去掉标签的文本)。"""
    domain = None
    for tag in TAG_RE.findall(line):
        if tag in TAG_DOMAIN:
            domain = TAG_DOMAIN[tag]
    cleaned = TAG_RE.sub(" ", line)
    return domain, re.sub(r"\s{2,}", " ", cleaned).strip()


def _norm(title: str) -> str:
    return re.sub(r"[\s，,。.、；;：:!！?？\-—_/]+", "", title or "").lower()


def _find_dup(title: str, known: dict[str, int]) -> int | None:
    """和已知标题比。完全相同或包含度很高就算重复。

    用包含度而不是编辑距离：用户新写的「写周报」和已有的
    「写周报并发给团队」应该判重，但两者编辑距离并不小。
    `known` 的值是任务 id（对已有任务）或行号（对本批前面的行），
    两种都能直接回传，调用方不用区分。
    """
    key = _norm(title)
    if not key:
        return None
    if key in known:
        return known[key]
    for other, ref in known.items():
        if len(other) < 4 or len(key) < 4:
            continue
        shorter, longer = (other, key) if len(other) <= len(key) else (key, other)
        if len(shorter) / len(longer) >= 0.8 and shorter in longer:
            return ref
    return None


def parse_bulk(text: str, existing: list[Task], use_llm: bool = False) -> dict:
    """逐行解析。返回预览，不写库。"""
    titles = {_norm(t.title): t.id for t in existing}
    items: list[dict] = []
    # 本批里已经出现过的标题 → 首次出现的行号
    seen: dict[str, int] = {}

    for line_no, line in split_lines(text):
        domain_tag, cleaned = _tag_domain(line)
        parsed = parse_by_rule(cleaned or line)

        # 规则解析没把握、且用户允许，才补一次模型
        if use_llm and (parsed["confidence"] < 0.6 or len(parsed["title"]) < 3):
            llm = parse_by_llm(cleaned or line, date.today())
            if llm:
                parsed = llm

        if domain_tag:
            parsed["domain"] = domain_tag

        title = parsed["title"]
        dup_existing = _find_dup(title, titles)
        dup_self = _find_dup(title, seen)
        seen.setdefault(_norm(title), line_no)

        items.append(
            {
                "line_no": line_no,
                "raw": line,
                "title": title,
                "domain": parsed["domain"],
                "priority": parsed["priority"],
                "due_date": parsed["due_date"].isoformat() if parsed["due_date"] else None,
                "xp_reward": parsed["xp_reward"],
                "confidence": parsed["confidence"],
                "source": parsed["source"],
                "matched": parsed["matched"],
                "dup_of": dup_existing,
                "dup_line": dup_self,
            }
        )

    dup_count = sum(1 for i in items if i["dup_of"] or i["dup_line"])
    return {
        "items": items,
        "total": len(items),
        "duplicates": dup_count,
        "skipped": len((text or "").splitlines()) - len(items),
    }
