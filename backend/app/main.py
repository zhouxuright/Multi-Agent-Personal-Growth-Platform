"""LifeOS 后端入口。"""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import func, select

from .agents import llm
from .agents.decision import backfill as decision_backfill
from .agents.scheduler import run_scheduler
from .agents.trigger import ensure_builtin
from .auth import bearer_token, verify_token
from .config import settings
from .database import Base, SessionLocal, engine
from .migrate import ensure_columns, ensure_indexes
from .models import User
from .routers import (
    agents,
    automations,
    backup,
    blocks,
    chat,
    cost,
    dashboard,
    debates,
    decisions,
    evals,
    events,
    goals,
    habits,
    insights,
    interview,
    journals,
    knowledge,
    notifications,
    plans,
    quality,
    reflections,
    simulate,
    system,
    tasks,
    team,
    tools,
    triggers,
    users,
)
from .routers import auth as auth_api
from .seed import ensure_agents, seed_if_empty
from .tenancy import reset_current_user, set_current_user

logger = logging.getLogger("lifeos")


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    # create_all 不会给已有表补列，老库靠这里升级
    applied = ensure_columns()
    if applied:
        print(f"[migrate] 新增列：{', '.join(applied)}")
    # 索引要单独补：create_all 只对新建的表生效，老库的 users.email 没有唯一约束
    added_idx = ensure_indexes()
    if added_idx:
        print(f"[migrate] 新增索引：{', '.join(added_idx)}")
    with SessionLocal() as db:
        # Agent 花名册是系统必需数据（所有 Agent 接口按 code 查它），
        # 和演示数据无关，任何环境都要补齐
        added_agents = ensure_agents(db)
        if added_agents:
            print(f"[seed] 补齐 Agent 花名册 {added_agents} 个")
        if settings.SEED_DEMO_DATA:
            seed_if_empty(db)
        # 有用户才补内置规则。空库（生产首次部署）时没有归属上下文，
        # 靠数据库 DEFAULT 1 兜底会写出一批 user_id=1 的孤儿行——
        # 而 1 号用户在强制登录模式下根本不存在，这些规则永远没人能看见。
        if db.scalar(select(func.count()).select_from(User)):
            # 条件触发的内置规则：老库也会补齐，按名字判重不覆盖用户改过的
            added = ensure_builtin(db)
            if added:
                print(f"[seed] 新增内置触发规则 {added} 条")
            # 事后回看是后加的功能，老决策没有回看时间，补一下才有「待回看」可看
            filled = decision_backfill(db)
            if filled:
                print(f"[migrate] 补记回看时间 {filled} 条")
    task = asyncio.create_task(run_scheduler())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="多 Agent 个人成长操作系统 · MVP",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception):
    """未捕获异常统一返回 JSON。

    不加这一层的话，Starlette 会返回纯文本 `Internal Server Error`，
    前端 `JSON.parse` 失败，用户看到的是「响应解析失败 (500)」——
    真实错误在传递过程中被完全吃掉，只能去翻服务端日志。

    返回异常类型名而不是完整堆栈：类型名足够定位方向（TypeError / KeyError /
    IntegrityError），堆栈只写进日志。把堆栈返回给前端等于把代码结构送出去。
    """
    logger.exception("未处理异常 %s %s", request.method, request.url.path)
    return JSONResponse(
        {
            "success": False,
            "code": 500,
            "message": f"服务器内部错误：{type(exc).__name__}",
        },
        status_code=500,
    )


@app.middleware("http")
async def reset_llm_usage(request: Request, call_next):
    """每个请求开始时清零 LLM 用量累加器。

    放在中间件而不是各个路由里，是因为会调 LLM 的入口太散：对话、意图路由、
    工具循环、圆桌、团队会诊、日志回应、RAG 重排。漏一个，那个入口的成本就
    串到下一个请求头上——账目错乱比没有账目更难查。
    """
    llm.reset_usage()
    return await call_next(request)


# 不需要登录就能访问的路径。用精确匹配而不是前缀匹配：
# 前缀匹配会把 `/api/auth/login-anything` 也放行，等于开了个口子。
PUBLIC_PATHS = {
    "/",
    "/docs",
    "/redoc",
    "/openapi.json",
    f"{settings.API_PREFIX}/health",
    f"{settings.API_PREFIX}/auth/status",
    f"{settings.API_PREFIX}/auth/login",
    f"{settings.API_PREFIX}/auth/register",
}


@app.middleware("http")
async def auth_context(request: Request, call_next):
    """解析令牌，把「当前是谁」写进 request.state 和 ContextVar。

    只做解析，不做拦截——拦不拦由 `AUTH_REQUIRED` 和路由自己的依赖决定。
    把「解析」和「拦截」分开，是因为登录接口本身不能被拦截，
    而白名单一旦散落在各路由里，早晚有人漏加。
    """
    # CORS 预检不带 Authorization 头，拦了会让前端所有请求先挂一步
    if request.method == "OPTIONS":
        return await call_next(request)

    path = request.url.path
    token = bearer_token(request.headers.get("authorization"))
    payload = verify_token(token) if token else None
    uid = payload["sub"] if payload else None

    # 带了令牌但无效：直接拒绝，不静默降级成匿名。
    # 静默降级会让用户以为自己在自己的账号里，实际写进了别人的数据。
    if token and payload is None and path not in PUBLIC_PATHS:
        return JSONResponse(
            {"detail": "登录已过期，请重新登录"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 兼容期：没带令牌就当成默认用户，让现有前端和 207 项冒烟继续工作。
    # 阶段 3 把 AUTH_REQUIRED 翻成 true 后，这段不再生效。
    if uid is None and not settings.AUTH_REQUIRED:
        uid = settings.DEFAULT_USER_ID

    if settings.AUTH_REQUIRED and uid is None and path not in PUBLIC_PATHS:
        return JSONResponse(
            {"detail": "未登录或登录已过期"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    request.state.user_id = uid
    request.state.authenticated = payload is not None
    ctx = set_current_user(uid)
    try:
        return await call_next(request)
    finally:
        # 必须复位：线程池会复用线程，残留的 uid 会串到下一个请求
        reset_current_user(ctx)

for module in (
    system,
    dashboard,
    agents,
    chat,
    team,
    goals,
    tasks,
    habits,
    journals,
    insights,
    events,
    users,
    notifications,
    debates,
    backup,
    tools,
    quality,
    automations,
    plans,
    triggers,
    decisions,
    blocks,
    reflections,
    knowledge,
    interview,
    simulate,
    cost,
    evals,
    auth_api,
):
    app.include_router(module.router, prefix=settings.API_PREFIX)


@app.get("/", tags=["system"])
def root():
    return {
        "success": True,
        "code": 200,
        "message": "LifeOS API is running",
        "data": {
            "app": settings.APP_NAME,
            "version": settings.APP_VERSION,
            "docs": "/docs",
            "health": f"{settings.API_PREFIX}/health",
        },
    }
