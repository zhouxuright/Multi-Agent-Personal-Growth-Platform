"""P20 验收：账号体系地基（阶段 1）。

这一轮验的是「身份立不立得住」，不是「数据隔没隔离」——
隔离要到阶段 3。所以这里刻意不测跨用户数据，只测：

1. **注册登录链路**：能不能稳定拿到人，失败路径会不会泄露信息
2. **令牌安全性**：篡改、过期、格式错，是不是都拒绝
3. **上下文传递**：中间件写的身份，能不能一路传到线程池里的路由
4. **兼容性**：现有前端不带 token，207 项冒烟不能挂

第 3 条最容易被忽略但最要命：如果 `ContextVar` 在 async 中间件到 sync 路由
这一步丢了，依赖注入那条路还是好的，看起来一切正常；但 Agent 层（工具函数、
事件回调只有 db，拿不到 Request）会拿不到用户，将来写库时全部写进 1 号用户，
而且没有任何报错。

用法：python verify_p20.py
"""
from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from app.auth import issue_token
from app.database import SessionLocal
from app.models import TENANT_MODELS, User
from sqlalchemy import select, text

BASE = "http://127.0.0.1:8000/api"
TIMEOUT = 60.0
TAG = f"verify20_{int(time.time())}"

passed: list[str] = []
failed: list[str] = []


def check(tag: str, ok: bool, detail: str = "") -> None:
    if ok:
        passed.append(tag)
        print(f"  [PASS] {tag}" + (f" — {detail}" if detail else ""))
    else:
        failed.append(f"{tag} — {detail}")
        print(f"  [FAIL] {tag} — {detail}")


def call(method: str, path: str, token: str | None = None, **kw) -> tuple[int, dict]:
    headers = kw.pop("headers", {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        r = httpx.request(method, f"{BASE}{path}", headers=headers, timeout=TIMEOUT, **kw)
        return r.status_code, r.json()
    except Exception as exc:  # noqa: BLE001
        return 0, {"detail": str(exc)}


def reg(email: str, password: str = "Str0ngPass!", name: str = "验收") -> tuple[int, dict]:
    return call("POST", "/auth/register", json={"email": email, "password": password, "name": name})


def cleanup() -> int:
    """删测试账号，连同它名下的全部租户数据。

    只删 users 会留下孤儿行：注册时 ensure_builtin 会写 6 条触发规则，
    这些行的 user_id 指向一个已经不存在的账号。阶段 2 的「无孤儿数据」
    检查会因此变红，而且从产品角度看它们确实是脏数据。
    子表先删，避免外键挡住父表。
    """
    with SessionLocal() as db:
        rows = db.scalars(select(User).where(User.email.like(f"%{TAG}%"))).all()
        uids = [row.id for row in rows]
        child_first = ("messages", "habit_logs", "doc_chunks", "tasks")
        for uid in uids:
            for name in child_first:
                db.execute(text(f"DELETE FROM {name} WHERE user_id = :u"), {"u": uid})
            for m in TENANT_MODELS:
                if m.__tablename__ in child_first:
                    continue
                db.execute(text(f"DELETE FROM {m.__tablename__} WHERE user_id = :u"), {"u": uid})
            db.delete(db.get(User, uid))
        db.commit()
        return len(rows)


def main() -> int:
    print("=" * 62)
    print("P20 · 账号体系地基")
    print("=" * 62)

    email = f"{TAG}_a@example.com"

    # ---------------- A. 注册 ----------------
    print("\nA. 注册")
    code, body = reg(email)
    token = (body.get("data") or {}).get("token") or ""
    uid = ((body.get("data") or {}).get("user") or {}).get("id")
    check("A1 注册成功并返回令牌", code == 200 and bool(token) and isinstance(uid, int), f"{code} uid={uid}")

    code, body = reg(f"{TAG}_B@EXAMPLE.COM")
    check("A2 邮箱统一转小写", code == 200 and "@example.com" in str(body.get("data", {}).get("user", {}).get("email", "")), str(body.get("detail", ""))[:60])

    code, body = reg(email)
    check("A3 重复邮箱被拒", code == 400, f"{code} {body.get('detail')}")

    code, _ = reg(f"{TAG}_short@example.com", password="1234567")
    check("A4 密码不足 8 位被拒", code == 422, str(code))

    code, _ = reg("not-an-email")
    check("A5 邮箱格式非法被拒", code == 422, str(code))

    # ---------------- B. 登录 ----------------
    print("\nB. 登录")
    code, body = call("POST", "/auth/login", json={"email": email, "password": "Str0ngPass!"})
    check("B1 正确密码可登录", code == 200 and bool((body.get("data") or {}).get("token")), str(code))

    code_wrong, body_wrong = call("POST", "/auth/login", json={"email": email, "password": "WrongPass123"})
    code_none, body_none = call("POST", "/auth/login", json={"email": f"{TAG}_nobody@example.com", "password": "Str0ngPass!"})
    check("B2 错误密码 401", code_wrong == 401, str(code_wrong))
    check("B3 不存在邮箱也 401（不泄露账号是否存在）", code_none == 401, str(code_none))
    check(
        "B4 两种失败返回同一句话（防账号枚举）",
        body_wrong.get("detail") == body_none.get("detail"),
        f"{body_wrong.get('detail')} / {body_none.get('detail')}",
    )

    with SessionLocal() as db:
        row = db.scalar(select(User).where(User.email == email))
        hashed = row.password_hash if row else ""
        logged = row.last_login if row else None
    check("B5 密码不是明文入库", hashed.startswith("scrypt$") and "Str0ngPass" not in hashed, hashed[:22] + "…")
    check("B6 登录时间已记录", logged is not None, str(logged))

    # 同一密码两次哈希必须不同（盐随机），否则彩虹表一击即中
    from app.auth import hash_password

    check("B7 同密码两次哈希不同（加盐生效）", hash_password("abc12345") != hash_password("abc12345"))

    # ---------------- C. 令牌 ----------------
    print("\nC. 令牌")
    code, body = call("GET", "/auth/me", token=token)
    check("C1 有效令牌可读本人", code == 200 and (body.get("data") or {}).get("id") == uid, f"{code}")

    code, _ = call("GET", "/auth/me")
    check("C2 无令牌 401", code == 401, str(code))

    code, _ = call("GET", "/auth/me", token=token[:-4] + "abcd")
    check("C3 篡改签名被拒", code == 401, str(code))

    expired, _ = issue_token(uid, ttl=-60)
    code, _ = call("GET", "/auth/me", token=expired)
    check("C4 过期令牌被拒", code == 401, str(code))

    for bad in ("abc", "a.b.c", "", "..."):
        code, _ = call("GET", "/auth/me", token=bad)
        if code != 401:
            check(f"C5 畸形令牌被拒（{bad!r}）", False, f"{code}")
            break
    else:
        check("C5 畸形令牌一律 401", True)

    # payload 里不能夹带密码或邮箱
    raw = token.split(".")[0]
    payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    check(
        "C6 令牌载荷只含 uid/时间戳",
        set(payload.keys()) <= {"sub", "iat", "exp"},
        str(sorted(payload.keys())),
    )

    # ---------------- D. 上下文传递 ----------------
    print("\nD. 上下文传递")
    code, body = call("GET", "/auth/context", token=token)
    data = body.get("data") or {}
    check("D1 诊断接口可访问", code == 200, str(code))
    check("D2 request.state 与 ContextVar 一致", data.get("consistent") is True, json.dumps(data, ensure_ascii=False))
    check("D3 上下文里的 uid 正确", data.get("context_var") == uid, f"{data.get('context_var')} vs {uid}")

    # ---------------- E. 停用账号 ----------------
    print("\nE. 停用账号")
    with SessionLocal() as db:
        row = db.scalar(select(User).where(User.email == email))
        if row:
            row.status = "disabled"
            db.commit()
    code, body = call("POST", "/auth/login", json={"email": email, "password": "Str0ngPass!"})
    check("E1 停用账号不能登录", code == 403, f"{code} {body.get('detail')}")

    code, _ = call("GET", "/auth/me", token=token)
    check("E2 停用后旧令牌也失效", code == 401, str(code))

    # ---------------- F. 兼容性 ----------------
    print("\nF. 兼容性（现有前端不带 token）")
    code, body = call("GET", "/auth/status")
    status = body.get("data") or {}
    check("F1 默认不强制鉴权", status.get("required") is False, str(status))

    code, body = call("GET", "/goals")
    check("F2 无令牌仍可读业务接口", code == 200, f"{code} {len(body.get('data') or [])} 条")

    code, body = call("GET", "/users/me")
    check("F3 无令牌仍可读档案", code == 200, f"{code}")

    code, body = call("GET", "/dashboard/overview")
    check("F4 无令牌仍可读看板", code == 200, str(code))

    # ---------------- 清理 ----------------
    print("\n清理")
    removed = cleanup()
    check("G1 测试账号已清理", True, f"删除 {removed} 个")

    print("\n" + "=" * 62)
    print(f"通过 {len(passed)} / {len(passed) + len(failed)}")
    if failed:
        print("\n失败项：")
        for item in failed:
            print(f"  - {item}")
        print("\n注意：阶段 1 只验身份，数据隔离由 verify_p22.py 覆盖。")
        return 1
    print("阶段 1 完成：身份立住了（数据隔离的验收在 verify_p22.py）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
