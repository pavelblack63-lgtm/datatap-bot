# syntax=docker/dockerfile:1
# Telegram Mini App: dev — Vite-сервер, prod — статика за nginx.

FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

# --- dev: горячая перезагрузка, исходники монтируются compose-файлом ---
# compose монтирует ./frontend поверх /app, а named volume — /app/node_modules
# (пустой при первом старте): ставим зависимости, если их нет.
FROM deps AS dev
COPY . .
EXPOSE 5173
CMD ["sh", "-c", "[ -d node_modules/vite ] || npm ci --no-audit --no-fund; exec npm run dev -- --host 0.0.0.0 --port 5173"]

# --- build: production-сборка (tsc -b + vite build) ---
FROM deps AS build
COPY . .
# VITE_BASE меняется только для некорневых путей (у frontend всегда "/").
ARG VITE_BASE=/
ENV VITE_BASE=$VITE_BASE
RUN npm run build

# --- prod: статика за системным nginx ---
FROM nginx:1.27-alpine AS prod
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1/ || exit 1
