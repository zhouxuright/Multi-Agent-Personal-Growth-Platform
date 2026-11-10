"""前后端字段对齐检查：TS interface vs Pydantic model。

`tsc` 只能保证前端内部自洽，保证不了「前端读的字段后端真的返回」。
这类错最典型的形态是：接口 200、数据也在，但前端读 `doc.chunkCount`，
后端返回的是 `chunk_count`，页面上一片空白——网络面板里看着一切正常。

所以这里把 types.ts 的 interface 和后端 schemas 的 model_fields 摆在一起比。

判读规则：
- **后端独有** → 前端可能漏了字段。不一定是错（用不到就可以不声明），
  但要人工确认一遍，因为它也可能是「该显示却没显示」。
- **前端独有** → 前端声明了后端不存在的字段。这个更危险，
  运行时会读到 undefined。除非它是前端自己拼的计算字段。

用法：python scripts/check_types.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND = ROOT / "backend"
TYPES_TS = ROOT / "frontend" / "src" / "types.ts"

sys.path.insert(0, str(BACKEND))

from app import schemas  # noqa: E402

# 前端 interface 名 → 后端 Schema 名
PAIRS: list[tuple[str, str]] = [
    ("FaithReport", "FaithCheckOut"),
    ("InterviewGap", "InterviewGapOut"),
    ("InterviewStats", "InterviewStats"),
    ("DocumentBrief", "DocumentBrief"),
    ("KnowledgeDoc", "DocumentOut"),
    ("DocChunk", "ChunkOut"),
    ("KnowledgeStats", "KnowledgeStats"),
    ("EvalCase", "EvalCaseOut"),
    ("RagTrace", "RagTraceOut"),
    ("RagRecallRoute", "RagRecallRoute"),
    ("RagReranked", "RagReranked"),
    ("TimeBlock", "TimeBlockOut"),
    ("Trigger", "TriggerOut"),
    ("Decision", "DecisionOut"),
    ("Journal", "JournalOut"),
    ("Task", "TaskOut"),
    ("Habit", "HabitOut"),
    ("Goal", "GoalOut"),
    ("Memory", "MemoryOut"),
    ("Reflection", "ReflectionOut"),
    ("Notification", "NotificationOut"),
]

# 前端自己拼的计算字段，后端不该有
FRONTEND_ONLY_OK = {
    "RagTrace": {"chunk_id", "heading", "ordinal"},
}

IFACE_RE = re.compile(r"export interface (\w+)(?:\s+extends\s+([\w,\s]+?))?\s*\{")


def parse_interface(text: str, name: str, _seen: set[str] | None = None) -> set[str] | None:
    """取 interface 的**顶层**字段名，含 extends 继承来的字段。

    缩进超过 2 空格的是嵌套对象，跳过——否则 `embedder: { provider: string }`
    里的 provider 会被当成顶层字段，和后端对比时产生假差异。
    """
    _seen = _seen or set()
    if name in _seen:
        return set()
    _seen.add(name)

    start = None
    parents: list[str] = []
    for mm in IFACE_RE.finditer(text):
        if mm.group(1) == name:
            start = mm.end()
            parents = [p.strip() for p in (mm.group(2) or "").split(",") if p.strip()]
            break
    if start is None:
        return None
    depth = 1
    i = start
    body_start = start
    while i < len(text) and depth > 0:
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    body = text[body_start:i]

    fields: set[str] = set()
    depth = 0
    for raw in body.split("\n"):
        line = raw.strip()
        if not line or line.startswith("//") or line.startswith("*") or line.startswith("/*"):
            continue
        # 只认顶层：进入嵌套对象后 depth 变正
        before = depth
        depth += line.count("{") - line.count("}")
        if before > 0 or line.startswith("}"):
            continue
        fm = re.match(r"([A-Za-z_]\w*)\s*\??\s*:", line)
        if fm:
            fields.add(fm.group(1))

    for p in parents:
        sub = parse_interface(text, p, _seen)
        if sub:
            fields |= sub
    return fields


def main() -> int:
    if not TYPES_TS.exists():
        print("找不到 types.ts")
        return 1
    ts = TYPES_TS.read_text(encoding="utf-8")

    problems = 0
    for iface, schema_name in PAIRS:
        fe = parse_interface(ts, iface)
        sch = getattr(schemas, schema_name, None)
        if fe is None:
            print(f"  SKIP {iface}: types.ts 里没有这个 interface")
            continue
        if sch is None:
            print(f"  SKIP {iface}: 后端没有 {schema_name}")
            continue
        be = set(sch.model_fields)
        missing = sorted(be - fe)
        extra = sorted(fe - be - FRONTEND_ONLY_OK.get(iface, set()))
        status = "OK  " if not extra else "WARN"
        if extra:
            problems += 1
        print(f"  {status} {iface:18} 后端独有={missing or '无'}  前端独有={extra or '无'}")

    print()
    if problems:
        print(f"结论：{problems} 个接口存在前端独有字段，需人工确认是不是读错了名字。")
    else:
        print("结论：全部对齐，没有前端读了后端不返回的字段。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
