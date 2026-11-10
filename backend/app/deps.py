"""请求级依赖：当前登录用户。

两条通道同时维护，各有各的用途：
- `request.state.user_id` —— 给依赖注入用。中间件直接写在 request 上，
  不受 context 传播影响，最可靠。
- `tenancy.current_user_id()` —— 给 Agent 层用。那里拿不到 `Request`
  （工具函数、事件回调、调度器都只有 `db`），只能读 ContextVar。

阶段 1 只做「能拿到人」，不做过滤。业务路由仍走 `stats.get_user(db)`（永远 1 号），
所以现有 207 项冒烟不受影响。
"""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .database import get_db
from .models import User


def _uid_of(request: Request) -> int | None:
    uid = getattr(request.state, "user_id", None)
    return uid if isinstance(uid, int) and uid > 0 else None


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """必须登录。未登录直接 401。"""
    uid = _uid_of(request)
    if uid is None:
        raise HTTPException(
            status_code=401,
            detail="未登录或登录已过期",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = db.get(User, uid)
    # 账号被停用后，已签发的 token 仍然有效——所以每次都要查一次状态，
    # 不能只信 token 里的 sub
    if user is None or user.status != "active":
        raise HTTPException(status_code=401, detail="账号不存在或已停用")
    return user


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    """有登录态就返回，没有返回 None。用于「登录后体验更好，但不登录也能用」的接口。"""
    uid = _uid_of(request)
    if uid is None:
        return None
    user = db.get(User, uid)
    return user if user is not None and user.status == "active" else None


def get_token_user(request: Request, db: Session = Depends(get_db)) -> User:
    """必须携带有效令牌。

    和 `get_current_user` 的区别：兼容期里中间件会把「没带令牌」的请求
    当成 1 号用户，所以 `get_current_user` 也能返回人。但那不是「登录」，
    只是「默认档案」。`/auth/me` 的语义是「我登录后是谁」，必须走这个严格版本，
    否则用户没登录也能看到别人的档案。
    """
    if not getattr(request.state, "authenticated", False):
        raise HTTPException(
            status_code=401,
            detail="未登录或登录已过期",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return get_current_user(request, db)
