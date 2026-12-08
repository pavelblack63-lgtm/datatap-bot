import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Прокси /api: локально — uvicorn на 127.0.0.1:8000, в docker dev —
// сервис backend (API_PROXY_TARGET=http://backend:8000).
const apiTarget = process.env.API_PROXY_TARGET || "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  // VITE_BASE задаётся только сборкой в образе (frontend всегда корневой путь).
  base: process.env.VITE_BASE || "/",
  server: {
    host: true, //0.0.0.0 — доступ из контейнера/по сети
    port: 5173,
    allowedHosts: true,
    proxy: {
      "/api": { target: apiTarget, changeOrigin: true },
    },
  },
  preview: {
    port: 5173,
  },
  test: {
    environment: "jsdom",
    globals: true,
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
