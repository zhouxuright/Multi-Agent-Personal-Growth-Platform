# LifeOS 前端镜像：Node 构建静态包 → Nginx 托管 + 反代 /api
#
# 两阶段的意义不只是「镜像小」：最终镜像里没有 node_modules、没有 npm、
# 没有源码。能被执行的东西越少，被利用的面越小。

# ---------- 构建 ----------
FROM node:20-alpine AS build

WORKDIR /app

# 先只拷依赖清单：npm ci 这一层可以被缓存，改业务代码不必重装依赖
COPY package.json package-lock.json ./
RUN npm ci

COPY . ./
RUN npm run build

# ---------- 运行 ----------
FROM nginx:1.27-alpine

ENV TZ=Asia/Shanghai
RUN apk add --no-cache tzdata \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -q --spider http://127.0.0.1/ || exit 1

CMD ["nginx", "-g", "daemon off;"]
