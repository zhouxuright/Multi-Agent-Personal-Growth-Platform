"""幻觉审计：找出「代码里访问了不存在的模型字段 / Schema 字段」这类静态检查发现不了的问题。

思路不是靠猜，而是真的把 app.models 与 app.schemas 导进来，拿到字段白名单，
再用 AST 扫源码，逐个比对。核心难点是**变量是哪个类的实例**要靠自己推：
`t = Task(...)` 之后 `t.title` 才能被判成 Task.title。

检查四类高置信度问题：
1. 构造时传了不存在的关键字参数   Task(bogus=1)
2. 读了不存在的属性               task.bogus
3. setattr 写了不存在的字段       setattr(task, "bogus", 1)
4. 同模块内调用了不存在的函数      foo() 但既没定义也没导入

跑法：cd backend && ./.venv/Scripts/python.exe scripts/audit_hallucination.py
退出码 1 表示有问题，可直接接进 CI。
"""

from __future__ import annotations

import ast
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
sys.path.insert(0, str(ROOT))

from pydantic import BaseModel  # noqa: E402
from sqlalchemy import inspect as sa_inspect  # noqa: E402

from app import models, schemas  # noqa: E402

# ---------------------------------------------------------------- 白名单构建

FIELD_MAP: dict[str, set[str]] = {}  # 类名 -> 合法字段集合

for name, obj in vars(models).items():
    if inspect.isclass(obj) and hasattr(obj, "__table__"):
        try:
            mapper = sa_inspect(obj).mapper
        except Exception:
            continue
        FIELD_MAP[name] = {c.key for c in mapper.column_attrs} | {r.key for r in mapper.relationships}

for name, obj in vars(schemas).items():
    if inspect.isclass(obj) and issubclass(obj, BaseModel) and obj is not BaseModel:
        FIELD_MAP[name] = set(obj.model_fields)

ORM_COUNT = sum(1 for n, o in vars(models).items() if inspect.isclass(o) and hasattr(o, "__table__"))
SCHEMA_COUNT = sum(1 for n, o in vars(schemas).items() if inspect.isclass(o) and issubclass(o, BaseModel))

# SQLAlchemy / Pydantic 自带属性，不属于幻觉
SKIP_ATTRS = {
    "metadata",
    "registry",
    "__table__",
    "__tablename__",
    "model_fields",
    "model_config",
    "model_dump",
    "model_validate",
    "model_validate_json",
    "model_copy",
    "model_json_schema",
    "model_construct",
    "model_fields_set",
    "query",
}

issues: list[str] = []


def _class_of(node: ast.expr, local: dict[str, str]) -> str | None:
    """尽力推断一个表达式属于哪个已知类。推不出来就返回 None，宁漏不错。"""
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Name) and f.id in FIELD_MAP:
            return f.id
        # TaskOut.model_validate(task) / TaskOut.model_construct(...) 返回同类实例
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            if f.value.id in FIELD_MAP and f.attr in ("model_validate", "model_construct", "model_copy"):
                return f.value.id
        return None
    if isinstance(node, ast.Name):
        return local.get(node.id)
    return None


def _collect_locals(scope: ast.AST) -> dict[str, str]:
    """在一个作用域内收集「变量名 -> 类名」。只看本层，不钻进嵌套函数。

    同一个变量名在本作用域里被赋成两种类时（少见但存在），标记为歧义并丢弃，
    宁可漏报也不误报——审计脚本天天误报就没人看了。
    """
    local: dict[str, str] = {}
    ambiguous: set[str] = set()

    def put(name: str, cls: str) -> None:
        if name in local and local[name] != cls:
            ambiguous.add(name)
        local[name] = cls

    for node in _shallow_walk(scope):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            ann = node.annotation
            if isinstance(ann, ast.Name) and ann.id in FIELD_MAP:
                put(node.target.id, ann.id)
            elif node.value is not None:
                got = _class_of(node.value, local)
                if got:
                    put(node.target.id, got)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            got = _class_of(node.value, local)
            if got:
                put(node.targets[0].id, got)

    for name in ambiguous:
        local.pop(name, None)
    return local


def _shallow_walk(root: ast.AST):
    """遍历本作用域的节点，遇到嵌套的函数/类定义就不再往下走。"""
    stack = list(ast.iter_child_nodes(root))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))


def _scopes(tree: ast.Module):
    """模块本身 + 每个函数/方法，各自独立推断局部类型。"""
    yield tree
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


for py in sorted(APP.rglob("*.py")):
    rel = py.relative_to(ROOT).as_posix()
    tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))

    for scope in _scopes(tree):
        local = _collect_locals(scope)
        for node in _shallow_walk(scope):
            # 1) 构造时传了不存在的关键字参数
            if isinstance(node, ast.Call):
                owner = _class_of(node, local)
                if owner:
                    allowed = FIELD_MAP[owner]
                    for kw in node.keywords:
                        if kw.arg is not None and kw.arg not in allowed:
                            issues.append(f"[构造传错字段] {rel}:{node.lineno}  {owner}({kw.arg}=...)")

                # 3) setattr 写了不存在的字段
                if isinstance(node.func, ast.Name) and node.func.id == "setattr" and len(node.args) >= 2:
                    target, field = node.args[0], node.args[1]
                    owner = _class_of(target, local)
                    if owner and isinstance(field, ast.Constant) and isinstance(field.value, str):
                        if field.value not in FIELD_MAP[owner]:
                            issues.append(
                                f"[setattr 写错字段] {rel}:{node.lineno}  {owner}.{field.value}"
                            )

            # 2) 读了不存在的属性
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                owner = local.get(node.value.id)
                if owner and node.attr not in SKIP_ATTRS and not node.attr.startswith("_"):
                    if node.attr not in FIELD_MAP[owner]:
                        issues.append(f"[读了不存在的字段] {rel}:{node.lineno}  {owner}.{node.attr}")

# ------------------------------------- 同模块内调用了不存在的函数（局部变量也要认）

for py in sorted(APP.rglob("*.py")):
    rel = py.relative_to(ROOT).as_posix()
    tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
    known: set[str] = set()
    called: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            known.add(node.name)
            if hasattr(node, "args"):
                for arg in node.args.args + node.args.kwonlyargs + node.args.posonlyargs:
                    known.add(arg.arg)
        elif isinstance(node, ast.Import):
            for a in node.names:
                known.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                known.add(a.asname or a.name)
        elif isinstance(node, (ast.Assign, ast.For, ast.AsyncFor, ast.comprehension, ast.withitem)):
            for field in ("targets", "target", "optional_vars"):
                v = getattr(node, field, None)
                if v is None:
                    continue
                items = v if isinstance(v, list) else [v]
                for it in items:
                    for n in ast.walk(it):
                        if isinstance(n, ast.Name):
                            known.add(n.id)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            called.setdefault(node.func.id, node.lineno)
    builtins = set(dir(__builtins__))
    for fn, line in called.items():
        if fn not in known and fn not in builtins:
            issues.append(f"[调用了未定义的函数] {rel}:{line}  {fn}()")

# ------------------------------------- LLM 工具声明 vs 处理函数实际读的参数
#
# 最阴的一类幻觉：schema 里写 `due_date`，handler 里读 `args.get("due")`。
# 模型完全按 schema 传参，这个字段永远是 None，功能静默失效，日志里还全是 200。

TOOLS_PY = APP / "agents" / "tools.py"
if TOOLS_PY.exists():
    from app.agents.tools import TOOLS  # noqa: E402

    tsrc = TOOLS_PY.read_text(encoding="utf-8")
    ttree = ast.parse(tsrc, filename=str(TOOLS_PY))

    # 收集每个函数读了 args 的哪些 key
    reads: dict[str, set[str]] = {}
    calls_local: dict[str, set[str]] = {}
    local_funcs = {
        n.name for n in ast.walk(ttree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for fn in [n for n in ast.walk(ttree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        keys: set[str] = set()
        callees: set[str] = set()
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if isinstance(f, ast.Name) and f.id in local_funcs and f.id != fn.name:
                callees.add(f.id)
            # args.get("k")
            if isinstance(f, ast.Attribute) and f.attr == "get" and isinstance(f.value, ast.Name):
                if f.value.id == "args" and node.args and isinstance(node.args[0], ast.Constant):
                    if isinstance(node.args[0].value, str):
                        keys.add(node.args[0].value)
            # args["k"]
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "args":
                sl = node.slice
                if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                    keys.add(sl.value)
        reads[fn.name] = keys
        calls_local[fn.name] = callees

    def reads_of(fn_name: str, seen: set[str] | None = None) -> set[str]:
        """把辅助函数读的 key 也算进来：_find_task(db, args) 读的就是 handler 的参数。"""
        seen = seen or set()
        if fn_name in seen:
            return set()
        seen.add(fn_name)
        out = set(reads.get(fn_name, set()))
        for callee in calls_local.get(fn_name, set()):
            out |= reads_of(callee, seen)
        return out

    # 内部调用（goal_plan 之类直接调 handler）会传 schema 之外的参数，这些不算幻觉
    internal_keys: set[str] = set()
    for py in sorted(APP.rglob("*.py")):
        src = py.read_text(encoding="utf-8")
        if "TOOLS" in src and py.name == "tools.py":
            continue
        try:
            tree2 = ast.parse(src, filename=str(py))
        except SyntaxError:
            continue
        handler_names = {t.handler.__name__ for t in TOOLS.values()}
        for node in ast.walk(tree2):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in handler_names and len(node.args) >= 2 and isinstance(node.args[1], ast.Dict):
                    for k in node.args[1].keys:
                        if isinstance(k, ast.Constant) and isinstance(k.value, str):
                            internal_keys.add(k.value)

    # 内部参数：不来自模型，而是执行器或其它 Agent 注入的。写清理由，别用「静默忽略」糊过去。
    ALLOWED_INTERNAL = {
        "goal_id": "目标反推计划执行时由 plans.py 把 link_goal 换成真实 goal_id",
        "xp_reward": "同上，计划步骤可指定 XP，模型侧不暴露",
        "title": "create_habit 兼容 title/name 两种写法，取到哪个都行",
    }

    # 内部字段（以 _ 开头）由框架注入，不需要模型传
    for name, tool in TOOLS.items():
        declared = set(tool.params)
        handler_reads = reads_of(tool.handler.__name__)
        undeclared = {
            k
            for k in handler_reads
            if not k.startswith("_") and k not in declared and k not in internal_keys and k not in ALLOWED_INTERNAL
        }
        if undeclared:
            issues.append(
                f"[工具读了没声明的参数] {name} -> {tool.handler.__name__} 读了 {sorted(undeclared)}，"
                f"但 schema 只声明 {sorted(declared)}"
            )
        never_read = {k for k in declared if k not in handler_reads}
        if never_read and handler_reads:
            issues.append(
                f"[工具声明了从不读的参数] {name} -> {tool.handler.__name__} 声明 {sorted(never_read)} 但从未读取"
            )

# ---------------------------------------------------------------- 输出

if not issues:
    print(f"审计通过：ORM 模型 {ORM_COUNT} 个 / Schema {SCHEMA_COUNT} 个，未发现字段幻觉。")
    sys.exit(0)

print(f"发现 {len(issues)} 处可疑：\n")
for i in dict.fromkeys(issues):
    print(" -", i)
sys.exit(1)
