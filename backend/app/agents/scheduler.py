"""轻量调度器：每 5 分钟心跳一次，按时间窗口补齐应推送的通知。

不依赖 APScheduler：用「是否已生成」做幂等，服务重启后会自动补上当天缺的推送。
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select

from ..database import SessionLocal
from ..models import User
from ..tenancy import reset_current_user, set_current_user
from .automation import tick as automation_tick
from .plan_store import expire_stale
from .proactive import tick
from .trigger import run_due

logger = logging.getLogger("lifeos.scheduler")

INTERVAL_SECONDS = 300
STARTUP_DELAY = 4


def _run_tick() -> None:
    """按用户逐个跑一轮。

    必须逐个用户执行，不能一次跑全量。原因在写入侧：`before_flush` 只在
    有上下文时填 `user_id`，无上下文就靠数据库 `DEFAULT 1` 兜底。
    一次跑全量的话，所有用户的通知都会写进 1 号——2 号用户永远收不到简报，
    而且没有任何报错，只能靠人发现「怎么一直没收到」。

    每个用户独立 session + 独立 try：2 号的数据有问题（比如某条 JSON 坏了），
    不该让 3 号也跟着收不到简报。
    """
    # User 不在 TENANT_MODELS 里，这个查询不受租户过滤，能拿到全部活跃用户
    with SessionLocal() as db:
        uids = db.scalars(
            select(User.id).where(User.status == "active").order_by(User.id)
        ).all()

    for uid in uids:
        token = set_current_user(uid)
        try:
            with SessionLocal() as db:
                created = tick(db)
                if created:
                    logger.info("user %s 主动推送 %s 条", uid, created)
                expired = expire_stale(db)
                if expired:
                    logger.info("user %s 过期计划 %s 条", uid, expired)
                ran = automation_tick(db)
                if ran:
                    logger.info("user %s 自动化执行 %s 条", uid, ran)
                fired = run_due(db)
                if fired:
                    logger.info("user %s 触发规则 %s", uid, [f["name"] for f in fired])
        except Exception as exc:  # noqa: BLE001
            logger.warning("调度失败（user=%s）：%s", uid, exc)
        finally:
            # 必须复位。线程池会复用线程，残留的 uid 会让下一个用户的数据
            # 写进上一个人的名下——这类串号极难复现也极难查。
            reset_current_user(token)


async def run_scheduler() -> None:
    await asyncio.sleep(STARTUP_DELAY)
    while True:
        try:
            await asyncio.to_thread(_run_tick)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("scheduler tick failed: %s", exc)
        await asyncio.sleep(INTERVAL_SECONDS)
