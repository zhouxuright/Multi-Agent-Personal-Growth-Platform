# Fly.io 部署指南

## 架构

三个 Fly app，同一组织内走 6PN 内网（IPv6）：

```
用户浏览器
   │  https://zhouxuright-lifeos-web.fly.dev
   ▼
┌──────────────────────┐
│ web  (nginx)         │  公网 IPv4 + IPv6，唯一对外入口
│ internal_port 80     │  /api → http://zhouxuright-lifeos-api.internal:8000
└──────────┬───────────┘
           │ 6PN 内网
           ▼
┌──────────────────────┐
│ api  (uvicorn)       │  不分配公网 IP，单 worker
│ internal_port 8000   │
└──────────┬───────────┘
           │ 6PN 内网
           ▼
┌──────────────────────┐
│ db   (mysql:8.0)     │  不分配公网 IP，volume mysql_data 挂 /var/lib/mysql
│ internal_port 3306   │
└──────────────────────┘
```

## 前置条件

1. Fly.io 账号：https://fly.io/app/sign-up
2. 绑定信用卡（Fly 按用量计费，不绑卡无法创建机器）
3. 安装 flyctl：

```bash
# macOS / Linux
curl -L https://fly.io/install.sh | sh

# Windows PowerShell
iwr https://fly.io/install.ps1 -useb | iex
```

4. 登录：

```bash
fly auth login
# 或使用 API Token：
export FLY_API_TOKEN=...
```

## 成本（nrt 区域，按小时计费）

| 资源 | 规格 | 月费约 |
|---|---|---|
| web | shared-cpu-1x 256MB | $1.94 |
| api | shared-cpu-1x 512MB | $3.19 |
| db | shared-cpu-1x 1GB | $5.70 |
| volume | 1GB | $0.15 |
| IPv4 (web) | 1 个 | $2.00 |
| **合计** | | **约 $13/月** |

web 配了 `auto_stop_machines = "stop"`，闲置时会停机，实际略低。

## 部署

根目录 `.env` 已包含 `DB_PASSWORD`、`DB_ROOT_PASSWORD`、`AUTH_SECRET`、`LLM_API_KEY`，脚本会读取。

```bash
./deploy/fly_deploy.sh          # 全流程
./deploy/fly_deploy.sh db       # 只部署某一层
REGION=sin ./deploy/fly_deploy.sh  # 换区域（默认 nrt）
```

脚本做的事（幂等）：

1. `fly apps create` 三个 app
2. db：`fly volumes create mysql_data --size 1` + secrets + deploy
3. api：secrets + deploy
4. web：deploy + `fly ips allocate-v4`

## 手动部署（脚本不可用时）

```bash
# db
fly apps create zhouxuright-lifeos-db
fly volumes create mysql_data -a zhouxuright-lifeos-db --region nrt --size 1 --yes
fly secrets set -a zhouxuright-lifeos-db --stage \
  MYSQL_ROOT_PASSWORD="$(grep ^DB_ROOT_PASSWORD= .env | cut -d= -f2-)" \
  MYSQL_PASSWORD="$(grep ^DB_PASSWORD= .env | cut -d= -f2-)"
(cd db && fly deploy -c fly.toml --ha=false)

# api
fly apps create zhouxuright-lifeos-api
fly secrets set -a zhouxuright-lifeos-api --stage \
  DB_PASSWORD="$(grep ^DB_PASSWORD= .env | cut -d= -f2-)" \
  AUTH_SECRET="$(grep ^AUTH_SECRET= .env | cut -d= -f2-)" \
  LLM_API_KEY="$(grep ^LLM_API_KEY= .env | cut -d= -f2-)"
(cd backend && fly deploy -c fly.toml --ha=false)

# web
fly apps create zhouxuright-lifeos-web
(cd frontend && fly deploy -c fly.toml --ha=false)
fly ips allocate-v4 -a zhouxuright-lifeos-web
```

## 验证

```bash
curl https://zhouxuright-lifeos-web.fly.dev/api/health
# 期望 {"success":true,...,"database":"connected",...}
```

## 运维

```bash
fly logs -a zhouxuright-lifeos-api        # 看 api 日志
fly status -a zhouxuright-lifeos-web      # 看机器状态
fly ssh console -a zhouxuright-lifeos-db  # 进 db 容器
fly secrets list -a zhouxuright-lifeos-api # 看已设置的 secret 名
fly apps destroy zhouxuright-lifeos-web   # 删 app（先确认）
```

## 与 Docker Compose 的差异

| 项 | Docker Compose | Fly.io |
|---|---|---|
| nginx 上游 | `http://api:8000` | `http://zhouxuright-lifeos-api.internal:8000` |
| DNS resolver | `127.0.0.11` | `[fdaa::3]:53` |
| 数据库 host | `db` | `zhouxuright-lifeos-db.internal` |
| 公网入口 | 宿主机 18081 | `*.fly.dev` + 自动 TLS |
| 数据库数据 | named volume | Fly volume（按机器绑定，单实例） |

nginx 的 `API_UPSTREAM` / `RESOLVER` 由 `frontend/Dockerfile` 的 `ENV` 提供 Compose 默认值，
Fly 在 `frontend/fly.toml` 的 `[env]` 覆盖。

## 已知限制

- **MySQL 单实例**：Fly volume 绑定单台机器，不能横向扩容。要冗余需改用 Fly Managed Postgres 或外部托管 MySQL。
- **api 不能多实例**：调度器是进程内 asyncio task，多实例会重复跑。
- **db 重建会丢数据**：除非 volume 还在；`fly apps destroy` 会删 volume，务必先备份。
- **国内访问**：`*.fly.dev` 走 Anycast，国内部分网络可能慢或不稳定。
