"""认证原语：密码哈希 + 无状态令牌。

两样都只用标准库，不引入 `passlib` / `pyjwt` / `bcrypt`：
- 密码用 `hashlib.scrypt`（RFC 7914，抗 GPU 暴力破解，Python 3.6+ 内置）
- 令牌用 HMAC-SHA256 自签，格式 `<base64url(payload)>.<base64url(sig)>`

自签 JWT 常被诟病「算法混淆攻击」，根源是允许 token 头里声明算法（`alg: none`）。
这里**不读头、不协商算法**，签名算法写死在代码里，攻击面比通用 JWT 库小。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time

from .config import settings

# scrypt 参数。n 必须是 2 的幂；2^14 约 16MB 内存、50~100ms，
# 足够拖慢离线爆破，又不会让登录接口明显卡顿。
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
DKLEN = 32

MIN_PASSWORD = 8


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    # 补回被 rstrip 掉的 padding，否则长度不是 4 的倍数会抛 binascii.Error
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# ---------------------------------------------------------------- 密码


def hash_password(password: str) -> str:
    """返回 `scrypt$n$r$p$salt$hash`。

    参数一起存进字符串，是为了以后调高强度时老密码仍能校验——
    如果只存 hash，改参数就等于让所有存量用户无法登录。
    """
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=DKLEN
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    """校验失败一律返回 False，不抛异常。

    调用方要能对「密码错」和「哈希格式坏」给出同一个响应，
    否则错误信息本身就泄露了「这个邮箱注册过」。
    """
    if not stored:
        return False
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        expected = _unb64(hash_b64)
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
        # compare_digest 防时序攻击：普通 == 会在第一个不同字节处提前返回，
        # 攻击者能靠响应时间差逐字节猜出哈希
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError, MemoryError):
        return False


# ---------------------------------------------------------------- 令牌


def _secret() -> bytes:
    return settings.auth_secret.encode("utf-8")


def issue_token(uid: int, ttl: int | None = None) -> tuple[str, int]:
    """签发令牌，返回 (token, 过期时间戳)。"""
    now = int(time.time())
    exp = now + (ttl if ttl is not None else settings.TOKEN_TTL)
    payload = {"sub": int(uid), "iat": now, "exp": exp}
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _b64(hmac.new(_secret(), body.encode("utf-8"), hashlib.sha256).digest())
    return f"{body}.{sig}", exp


def verify_token(token: str) -> dict | None:
    """校验令牌，失败返回 None（不区分「过期」和「伪造」，避免给攻击者提示）。"""
    if not token or token.count(".") != 1:
        return None
    try:
        body, sig = token.split(".")
        expected = _b64(hmac.new(_secret(), body.encode("utf-8"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(_unb64(body))
        if int(payload.get("exp") or 0) < int(time.time()):
            return None
        uid = payload.get("sub")
        return payload if isinstance(uid, int) and uid > 0 else None
    except (ValueError, TypeError, KeyError):
        return None


def bearer_token(header: str | None) -> str:
    """从 `Authorization: Bearer xxx` 里取 token。大小写不敏感。"""
    if not header:
        return ""
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()
