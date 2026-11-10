"""认证接口：注册 / 登录 / 当前用户 / 登出。

阶段 1 的定位是「地基」——身份能立住，但业务数据还没隔离。
也就是说：这里注册出来的账号可以登录、可以拿到自己的档案，
但 `/goals`、`/tasks` 这些接口读的仍是同一份全库数据。
真正的隔离在阶段 3 打开。**在此之前不要把注册接口暴露给外部用户。**
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.trigger import ensure_builtin
from ..auth import hash_password, issue_token, verify_password
from ..config import settings
from ..database import get_db
from ..deps import get_token_user
from ..models import User, now
from ..schemas import Envelope, LoginIn, RegisterIn, TokenOut, UserOut
from ..tenancy import current_user_id, reset_current_user, set_current_user
from .common import ok

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/status", response_model=Envelope[dict])
def auth_status():
    """前端用它决定要不要显示登录页。

    硬编码 `AUTH_REQUIRED` 到前端会导致前后端各写一份，早晚不一致；
    让后端说了算。
    """
    return ok(
        {
            "required": settings.AUTH_REQUIRED,
            "register_open": True,
            "token_ttl": settings.TOKEN_TTL,
        }
    )


@router.post("/register", response_model=Envelope[TokenOut])
def register(body: RegisterIn, db: Session = Depends(get_db)):
    exists = db.scalar(select(User).where(User.email == body.email))
    if exists is not None:
        raise HTTPException(status_code=400, detail="该邮箱已注册")

    user = User(
        email=body.email,
        password_hash=hash_password(body.password),
        name=(body.name or "").strip() or "探索者",
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    # 新用户初始化：只建内置触发规则，不灌 demo 假数据。
    # 假数据是 1 号的演示内容，真实用户登录看到「三个月跑完全程马拉松」
    # 会莫名其妙；但「一条自动化规则都没有」等于产品功能缺失，所以规则要给。
    # 必须先切上下文：`ensure_builtin` 里 `select(Trigger.name)` 会判重，
    # 不切的话它会拿 1 号的规则名去比，新用户一条都建不出来。
    ctx = set_current_user(user.id)
    try:
        ensure_builtin(db)
    finally:
        reset_current_user(ctx)

    token, exp = issue_token(user.id)
    return ok(
        {"token": token, "expires_at": exp, "user": UserOut.model_validate(user)},
        "注册成功",
    )


@router.post("/login", response_model=Envelope[TokenOut])
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email))
    # 「邮箱不存在」和「密码错误」必须返回同一句话。
    # 分开提示等于送攻击者一个账号枚举接口——先试出哪些邮箱注册过，再专攻密码。
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="邮箱或密码错误")
    if user.status != "active":
        raise HTTPException(status_code=403, detail="账号已停用")

    user.last_login = now()
    db.commit()
    db.refresh(user)

    token, exp = issue_token(user.id)
    return ok(
        {"token": token, "expires_at": exp, "user": UserOut.model_validate(user)},
        "登录成功",
    )


@router.get("/me", response_model=Envelope[UserOut])
def me(user: User = Depends(get_token_user)):
    return ok(UserOut.model_validate(user))


@router.get("/context", response_model=Envelope[dict])
def context(request: Request, user: User = Depends(get_token_user)):
    """诊断：确认中间件写下的身份能一路传到下游。

    `request.state` 给依赖注入用，`ContextVar` 给 Agent 层用（工具函数、事件回调
    那里只有 `db`，拿不到 `Request`）。两者必须一致——不一致说明 context 在
    「async 中间件 → 线程池里的 sync 路由」这一步丢了，
    后果是所有工具调用都会写进错误用户的数据里，而且极难排查。
    """
    from_state = getattr(request.state, "user_id", None)
    from_ctx = current_user_id()
    return ok(
        {
            "request_state": from_state,
            "context_var": from_ctx,
            "consistent": from_state == from_ctx,
            "user_id": user.id,
        }
    )


@router.post("/deactivate", response_model=Envelope[dict])
def deactivate(user: User = Depends(get_token_user), db: Session = Depends(get_db)):
    """停用账号（软删除）。

    刻意不做硬删除，两个原因：

    1. **误操作无法恢复**。删数据是一次性的，而停用可以再启用。
    2. **硬删会造出孤儿数据**。阶段 2 验收时撞到过：删掉用户后，
       `events` 里还留着 `user_id=8` 的行——阶段 3 的过滤打开后，
       这些数据谁都看不见，却一直占空间。

    真正需要「彻底删除」的场景（合规的删除权）应该走延迟任务 + 人工确认，
    不是点一下按钮就立刻执行。

    停用后：登录被拒（403）、已签发令牌失效（`get_current_user` 查状态）、
    调度器跳过（只遍历 `status='active'`）。数据全部保留。
    """
    user.status = "disabled"
    db.commit()
    return ok({"user_id": user.id}, "账号已停用，数据保留")


@router.post("/logout", response_model=Envelope[dict])
def logout(user: User = Depends(get_token_user)):
    """无状态令牌没有服务端会话可销毁，登出只是前端丢掉 token。

    真要立刻失效，得维护黑名单或改成有状态会话——那是阶段 3 的取舍，
    现在不做，避免为 MVP 引入一张需要定期清理的表。
    """
    return ok({"user_id": user.id}, "已登出")
