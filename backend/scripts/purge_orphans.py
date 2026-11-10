"""清理「账号已不存在、数据还留着」的孤儿行。

正常路径下不会产生孤儿：`/auth/deactivate` 是软删除（`status=disabled`），
数据原样保留，账号还在 `users` 表里。孤儿只会出现在有人真的把 `users`
那一行删掉的时候 —— 手写 SQL、跑验证脚本、将来做「彻底注销」功能。

孤儿不会报错，只会安静地错：

- 备份导出会带上别人的数据（`_dump_rows` 按 user_id 过滤，孤儿行没有主人）
- 统计口径被撑大（`COUNT(*)` 把不存在的人算进去）
- 阶段 2 的「无孤儿数据」检查变红，而红的原因跟被测代码无关

默认 **dry-run**，只打印清单。确认后加 `--apply` 才真删。

    cd backend
    .venv\\Scripts\\python scripts/purge_orphans.py            # 看清单
    .venv\\Scripts\\python scripts/purge_orphans.py --apply    # 执行

删除顺序按「子表先、父表后」：`messages` → `habit_logs` → `doc_chunks` →
`tasks` → 其余。顺序错了会被外键挡住，报的错跟孤儿无关，很难查。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from app.database import engine  # noqa: E402
from app.models import TENANT_MODELS  # noqa: E402

# 有外键指向父表的，必须排在前面
CHILD_FIRST = ("messages", "habit_logs", "doc_chunks", "tasks")


def ordered_tables() -> list[str]:
    names = [m.__tablename__ for m in TENANT_MODELS]
    head = [t for t in CHILD_FIRST if t in names]
    return head + [t for t in names if t not in head]


def find_orphans(conn) -> dict[str, list[int]]:
    live = {row[0] for row in conn.execute(text("SELECT id FROM users"))}
    found: dict[str, list[int]] = {}
    for table in ordered_tables():
        rows = conn.execute(text(f"SELECT id, user_id FROM {table}")).all()
        bad = [rid for rid, uid in rows if uid not in live]
        if bad:
            found[table] = bad
    return found


def main() -> int:
    apply = "--apply" in sys.argv
    with engine.begin() as conn:
        orphans = find_orphans(conn)
        total = sum(len(v) for v in orphans.values())

        print("执行" if apply else "预览（加 --apply 才会真删）")
        if not orphans:
            print("  没有孤儿行，数据是干净的。")
            return 0
        for table, ids in orphans.items():
            preview = ", ".join(str(i) for i in ids[:8])
            more = f" …共 {len(ids)} 条" if len(ids) > 8 else ""
            print(f"  {table:16} {len(ids):4} 条（id: {preview}{more}）")
        print(f"  合计 {total} 条")

        if not apply:
            print("\n预览结束，未改动任何数据。")
            return 0

        for table, ids in orphans.items():
            # id 来自库里的整数主键，转成 int 再拼，不存在注入面
            marks = ",".join(str(int(i)) for i in ids)
            conn.execute(text(f"DELETE FROM {table} WHERE id IN ({marks})"))

    with engine.connect() as conn:
        left = sum(len(v) for v in find_orphans(conn).values())
    print(f"\n清理后剩余孤儿：{left} 条")
    return 0 if left == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
