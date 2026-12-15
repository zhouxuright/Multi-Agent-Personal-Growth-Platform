# LifeOS 后端镜像
#
# 单 worker 是硬约束，不是保守选择：
#   - `lifespan` 里跑 create_all + 迁移 + 种子，多 worker 会并发执行同一套 DDL
#   - 调度器是进程内 asyncio task（每 5 分钟一轮），多 worker 等于多个调度器
#     同时扫同一批用户。它靠「是否已生成」做幂等，但两个进程同时判断「还没生成」
#     就会都写一遍，用户收到两条一样的简报
# 要横向扩容得先把调度器拆成独立进程（或用分布式锁），那是另一件事。
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=CST-8

# 这个镜像里一个系统包都不装。
#
# TZ 写成 POSIX 的 `CST-8` 而不是 `Asia/Shanghai`：后者要靠 tzdata 包和
# /usr/share/zoneinfo 才能解析，而 slim 镜像里没有，装它就必须 apt-get——
# 在有代理或受限网络的机器上，apt 连 deb.debian.org 会直接失败（实测报的是
# `Connection failed [IP: 198.18.0.151]`，一个代理用的保留段地址）。
# POSIX 写法是 glibc 内置规则，不需要任何文件；中国不用夏令时，UTC+8 固定，
# 精度上没有任何损失。
#
# 健康检查同理，用 Python 自带的 urllib 而不是 curl，省掉一次 apt 安装。

WORKDIR /app

# 依赖单独一层：改业务代码不会触发重新安装
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . ./

# 非 root 运行。容器逃逸的代价取决于逃出去之后是谁，root 是最贵的那种
RUN useradd --create-home --uid 10001 lifeos \
    && chown -R lifeos:lifeos /app
USER lifeos

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"]

# --proxy-headers：信任 Nginx 传来的 X-Forwarded-*，否则日志里全是容器内网 IP
# ${PORT:-8000}：Railway 会注入 PORT，Docker Compose / Fly 不设则默认 8000
CMD ["sh", "-c", "exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips '*'"]
