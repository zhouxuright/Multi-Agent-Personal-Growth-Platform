"""用户档案接口。"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..agents.stats import compute_streak, level_info
from ..database import get_db
from ..deps import get_current_user
from ..models import User
from ..schemas import Envelope, UserOut, UserUpdate
from .common import ok

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=Envelope[dict])
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # 用 `get_current_user` 而不是 `get_user(db)`：前者在令牌无效时直接 401，
    # 后者会静默退回 1 号——那样用户会看到别人的昵称和等级，还以为是自己。
    data = UserOut.model_validate(user).model_dump()
    data["level_info"] = level_info(user.xp)
    data["streak"] = compute_streak(db)
    return ok(data)


@router.patch("/me", response_model=Envelope[UserOut])
def update_me(
    body: UserUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(user, k, v)
    db.commit()
    db.refresh(user)
    return ok(UserOut.model_validate(user), "档案已更新")
