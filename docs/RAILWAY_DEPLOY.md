# Railway 部署指南

> Fly.io 需要绑信用卡，当前账号没有可用的卡，因此改用 Railway（已登录账号 `2649487604@qq.com`，Trial 额度可用，无需绑卡）。

## 架构

三个 Railway 服务，同一项目 `lifeos`，走 Railway 私有网络（IPv6）：

```
用户浏览器
   │  https://web-production-e05979dc.up.railway.app
   ▼
┌──────────────────────┐
│ web  (nginx)         │  唯一公网入口，Railway 自动 TLS
│ 监听 $PORT           │  /api → http://api.railway.internal:8080
└──────────┬───────────┘
           │ Railway 私有网络（fd12::/16）
           ▼
┌──────────────────────┐
│ api  (uvicorn)       │  不分配公网域名，单 worker
│ 监听 $PORT (8080)    │
└──────────┬───────────┘
           │ Railway 私有网络
           ▼
┌──────────────────────┐
│ MySQL (mysql:9)      │  railway 库，root 用户
└──────────────────────┘
```

## 前置条件

1. Railway 账号（GitHub 或邮箱登录即可，**不需要信用卡**）
2. Railway CLI：`npm install -g @railway/cli`
3. 登录：`railway login`（浏览器授权）

## 已完成的部署步骤

```bash
# 1. 创建项目
railway init --name lifeos

# 2. 添加 MySQL
railway add --database mysql

# 3. 创建 api / web 服务
railway add --service api
railway add --service web

# 4. 设置 api 变量（引用 MySQL 服务变量）
railway variable set --service api --skip-deploys \
  'DB_HOST=${{MySQL.MYSQLHOST}}' \
  'DB_PORT=${{MySQL.MYSQLPORT}}' \
  'DB_USER=${{MySQL.MYSQLUSER}}' \
  'DB_PASSWORD=${{MySQL.MYSQLPASSWORD}}' \
  'DB_NAME=${{MySQL.MYSQLDATABASE}}' \
  'AUTH_REQUIRED=true' \
  "AUTH_SECRET=$AUTH_SECRET" \
  'TOKEN_TTL=604800' \
  'SEED_DEMO_DATA=false' \
  "LLM_API_KEY=$LLM_API_KEY" \
  'LLM_BASE_URL=https://api.deepseek.com/v1' \
  'LLM_MODEL=deepseek-chat'

# 5. 设置 web 变量（内网地址 + Railway DNS）
railway variable set --service web --skip-deploys \
  'API_UPSTREAM=http://api.railway.internal:8080' \
  'RESOLVER=[fd12::10]:53 valid=10s ipv6=on'

# 6. 部署（--path-as-root 关键：否则 Railway 会拿仓库根目录当构建上下文）
railway up backend --path-as-root --service api -y
railway up frontend --path-as-root --service web -y

# 7. 生成公网域名
railway domain --service web
```

## 关键配置说明

### 为什么 `--path-as-root`

`railway up` 默认以 **git 仓库根目录** 作为上传与构建上下文。不加该参数时，
`backend/Dockerfile` 里的 `COPY requirements.txt ./` 会找不到文件，Railpack
还会误把根目录的 `verify_p*.py` 当成入口。

### 为什么强制 Dockerfile 构建

`backend/railway.toml` 与 `frontend/railway.toml` 都声明了：

```toml
[build]
builder = "DOCKERFILE"
dockerfilePath = "Dockerfile"
```

Railpack 自动检测在 Python 项目上误判（把 `verify_p*.py` 当入口）。

### 端口注入

Railway 给每个服务注入 `PORT` 环境变量，服务必须监听它：

- `backend/Dockerfile` 的 CMD 改为 `--port ${PORT:-8000}`
- `frontend/nginx.conf` 的 `listen` 改为 `listen ${PORT}`，`frontend/Dockerfile` 给 `ENV PORT=80` 默认值

### 为什么 `API_UPSTREAM` 硬编码 8080

Railway 的 `PORT` 是运行时注入的，**不是可引用的服务变量**——写
`${{api.PORT}}` 会解析成空字符串，nginx 报 `invalid port in upstream "api.railway.internal:"`。
实测 api 监听 8080，直接写死即可。

### Railway 内网 DNS

容器内 `/etc/resolv.conf` 的 nameserver 是 `fd12::10`，`api.railway.internal`
解析为 IPv6 地址。nginx 必须 `ipv6=on`，否则解析不到。

## 验证

```bash
curl https://web-production-e05979dc.up.railway.app/api/health
# 期望 {"success":true,...,"database":"connected",...}

curl -o /dev/null -w "%{http_code}\n" https://web-production-e05979dc.up.railway.app/api/agents
# 期望 401（AUTH_REQUIRED=true 门禁生效）
```

## 运维

```bash
railway status                              # 查看服务状态
railway logs --service api                  # 看 api 日志
railway logs --service web                  # 看 nginx 日志
railway variables --service api             # 查看变量
railway variable set --service api KEY=VAL  # 改变量（会自动重新部署）
railway up backend --path-as-root --service api -y   # 重新部署 api
railway ssh --service api                   # 进容器
railway ssh --service MySQL "mysql -uroot -p\$MYSQL_ROOT_PASSWORD railway -e 'SHOW TABLES;'"
```

## 成本

Railway 按用量计费，当前账号有 Trial 额度（部署后账单约 $0.4）。
三个服务 + MySQL 大约每月 $5–10，具体看流量与运行时长。

## 已知限制

- **MySQL 是 mysql:9**（Railway 模板），认证方式 `caching_sha2_password` 需要 `cryptography`，requirements 里已有。
- **单实例**：api 不能多副本（调度器是进程内 asyncio task，多副本会重复跑）。
- **数据库无备份**：Railway MySQL 的 volume 随服务存在，删服务会丢数据，需自行 `mysqldump`。
- **Trial 额度有限**：用完需绑定支付方式；没有信用卡时可能只能短期演示。
- **国内访问**：Railway 的 `*.up.railway.app` 走 Cloudflare，部分网络可能慢。
