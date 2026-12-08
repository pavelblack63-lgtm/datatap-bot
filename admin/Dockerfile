# syntax=docker/dockerfile:1
# Админ-панель: dev — Vite-сервер, prod — статика за nginx (путь /admin/).

FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM deps AS dev
COPY . .
# compose монтирует ./admin поверх /app, а named volume — /app/node_modules:
# ставим зависимости при первом старте.
EXPOSE 5174
CMD ["sh", "-c", "[ -d node_modules/vite ] || npm ci --no-audit --no-fund; exec npm run dev -- --host 0.0.0.0 --port 5174"]

FROM deps AS build
COPY . .
# В prod панель живёт под префиксом /admin/ (см. nginx.conf edge-слоя).
ARG VITE_BASE=/admin/
ENV VITE_BASE=$VITE_BASE
RUN npm run build

FROM nginx:1.27-alpine AS prod
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/admin/ || exit 1
