"""前后端契约检查：后端路由 vs 前端 api.ts 调用点。

不依赖服务启动，直接读 FastAPI app 的路由表；前端用一个小解析器
逐字符读 `get<T>(...)` / `post<T>(...)` 这类调用，正确跳过嵌套模板字符串
（`/plans${status ? `?status=${status}` : ''}` 这种套娃是纯正则的死穴）。

用法：
    cd backend
    .venv\\Scripts\\python scripts/check_contract.py

退出码 0 表示前端没有调用任何不存在的接口。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
API_TS = ROOT / "frontend" / "src" / "api.ts"

VERBS = {"get": "GET", "post": "POST", "patch": "PATCH", "del": "DELETE", "put": "PUT"}


# ---------- 后端 ----------


def backend_routes() -> set[tuple[str, str]]:
    """走 OpenAPI 而不是遍历 app.routes：新版 FastAPI 把 include_router 包成
    _IncludedRouter，遍历拿不到 path。"""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.main import app  # noqa: PLC0415

    out: set[tuple[str, str]] = set()
    for path, ops in app.openapi()["paths"].items():
        if not path.startswith("/api"):
            continue
        for m in ops:
            if m.upper() in {"HEAD", "OPTIONS"}:
                continue
            out.add((m.upper(), path[len("/api") :] or "/"))
    return out


# ---------- 前端 ----------


def _read_call_arg(src: str, start: int) -> str | None:
    """从 `(` 之后开始，读第一个字符串字面量（'x'、"x" 或 `x`），允许嵌套 ${...}。"""
    i, n = start, len(src)
    while i < n and src[i] in " \t\r\n":
        i += 1
    if i >= n or src[i] not in "'\"`":
        return None
    quote = src[i]
    i += 1
    depth = 0
    buf: list[str] = []
    while i < n:
        ch = src[i]
        if quote == "`" and ch == "$" and i + 1 < n and src[i + 1] == "{":
            depth += 1
            buf.append("${")
            i += 2
            continue
        if depth and ch == "}":
            depth -= 1
            buf.append(ch)
            i += 1
            continue
        if not depth and ch == quote:
            return "".join(buf)
        buf.append(ch)
        i += 1
    return None


CALL_RE = re.compile(r"\b(get|post|patch|del|put)\s*<[^<>]*(?:<[^<>]*>[^<>]*)*>\s*\(")
# 流式接口走的是裸函数 `streamSSE(path, body, ...)`，没有 post<T> 那层包装，
# 但语义就是 POST。不认它的话，新加的 SSE 端点会被误报成「后端有、前端未调用」。
SSE_RE = re.compile(r"\bstreamSSE\s*\(")


def frontend_calls() -> list[tuple[str, str, int]]:
    src = API_TS.read_text(encoding="utf-8")
    out: list[tuple[str, str, int]] = []
    for m in CALL_RE.finditer(src):
        verb = VERBS[m.group(1)]
        path = _read_call_arg(src, m.end())
        if path and path.startswith("/"):
            line = src.count("\n", 0, m.start()) + 1
            out.append((verb, path, line))
    for m in SSE_RE.finditer(src):
        path = _read_call_arg(src, m.end())
        if path and path.startswith("/"):
            line = src.count("\n", 0, m.start()) + 1
            out.append(("POST", path, line))
    return out


def canon(path: str) -> str:
    """归一：`/goals/${id}` 与 `/goals/{goal_id}` 都变成 `/goals/{}`；
    拼接查询串用的 `${q}` 直接丢弃；查询串本身丢弃。"""
    p = re.sub(r"/\$\{[^}]*\}", "/{}", path)  # /goals/${id} → /goals/{}
    prev = None
    while prev != p:  # 从里往外剥嵌套模板
        prev = p
        p = re.sub(r"\$\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", "", p)
    p = p.split("?")[0]
    p = re.sub(r"\{[^}]*\}", "{}", p)
    return p.strip().rstrip("/") or "/"


def main() -> int:
    be = {(m, canon(p)) for m, p in backend_routes()}
    fe_raw = frontend_calls()
    fe = {(m, canon(p)) for m, p, _ in fe_raw}

    ghosts = sorted(fe - be)
    only_api = sorted(be - fe)

    print(f"后端操作数 {len(be)} | 前端调用点 {len(fe_raw)}（去重 {len(fe)}）")
    print(f"\n[1] 前端调用了不存在的接口：{len(ghosts)}")
    for m, p in ghosts:
        lines = [str(ln) for v, pp, ln in fe_raw if v == m and canon(pp) == p]
        print(f"    {m:6} {p}   (api.ts:{','.join(lines)})")

    print(f"\n[2] 后端有、前端未调用：{len(only_api)}")
    for m, p in only_api:
        print(f"    {m:6} {p}")

    if ghosts:
        print("\n结论：存在幽灵调用，需要修。")
        return 1
    print("\n结论：前端全部命中后端，无幽灵调用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
