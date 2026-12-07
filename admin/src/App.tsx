/** Оболочка админ-панели: вход по X-Admin-Token и навигация по 4 разделам. */

import { useEffect, useState, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  AdminApiError,
  adminRequest,
  clearAdminToken,
  getAdminToken,
  setAdminToken,
} from "./lib/api";
import type { AdminMeOut } from "./lib/types";
import { AuditPage } from "./pages/AuditPage";
import { DashboardPage } from "./pages/DashboardPage";
import { EventsPage } from "./pages/EventsPage";
import { PlayersPage } from "./pages/PlayersPage";
import "./styles.css";

type PageId = "dashboard" | "players" | "events" | "audit";
type Phase = "checking" | "login" | "ready";

const NAV: { id: PageId; label: string; icon: string }[] = [
  { id: "dashboard", label: "Дашборд", icon: "📊" },
  { id: "players", label: "Игроки", icon: "👥" },
  { id: "events", label: "События", icon: "🚨" },
  { id: "audit", label: "Аудит", icon: "📒" },
];

export function App() {
  const [phase, setPhase] = useState<Phase>("checking");
  const [me, setMe] = useState<AdminMeOut | null>(null);
  const [page, setPage] = useState<PageId>("dashboard");

  // Первичная проверка: токен уже есть → /me; иначе экран входа.
  useEffect(() => {
    if (!getAdminToken()) {
      setPhase("login");
      return;
    }
    adminRequest<AdminMeOut>("/me")
      .then((value) => {
        setMe(value);
        setPhase("ready");
      })
      .catch(() => {
        clearAdminToken();
        setPhase("login");
      });
  }, []);

  const handleLogin = async (token: string): Promise<void> => {
    setAdminToken(token);
    try {
      const value = await adminRequest<AdminMeOut>("/me");
      setMe(value);
      setPhase("ready");
    } catch (error) {
      clearAdminToken();
      if (error instanceof AdminApiError && error.status === 401) {
        throw new Error("Неверный токен доступа");
      }
      if (error instanceof AdminApiError && error.status === 0) {
        throw new Error(error.message);
      }
      throw new Error("Сервер отклонил токен");
    }
  };

  const handleLogout = () => {
    clearAdminToken();
    setMe(null);
    setPage("dashboard");
    setPhase("login");
  };

  if (phase === "checking") {
    return (
      <div className="admin-app center-phase">
        <div className="spinner" aria-label="Проверка токена" />
        <div className="muted">Проверяем токен…</div>
      </div>
    );
  }

  if (phase === "login") {
    return <LoginScreen onLogin={handleLogin} />;
  }

  return (
    <QueryClientProvider client={queryClient}>
      <div className="admin-app">
        <header className="topbar">
          <div className="brand">DataTap Admin</div>
          <div className="whoami muted">
            {me?.first_name ?? me?.username ?? `TG ${me?.tg_id}`} · вход:{" "}
            {me?.via === "telegram" ? "Telegram" : "токен"}
          </div>
          <button className="btn btn-ghost" onClick={handleLogout}>
            Выйти
          </button>
        </header>

        <nav className="sidenav">
          {NAV.map((item) => (
            <button
              key={item.id}
              className={`nav-item${page === item.id ? " nav-active" : ""}`}
              onClick={() => setPage(item.id)}
            >
              <span>{item.icon}</span> {item.label}
            </button>
          ))}
        </nav>

        <main className="page">
          {renderPage(page)}
        </main>
      </div>
    </QueryClientProvider>
  );
}

function renderPage(page: PageId): ReactNode {
  switch (page) {
    case "dashboard":
      return <DashboardPage />;
    case "players":
      return <PlayersPage />;
    case "events":
      return <EventsPage />;
    case "audit":
      return <AuditPage />;
  }
}

function LoginScreen({ onLogin }: { onLogin: (token: string) => Promise<void> }) {
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!token.trim()) return;
    setPending(true);
    setError(null);
    try {
      await onLogin(token.trim());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Ошибка входа");
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="admin-app center-phase">
      <form className="login-card" onSubmit={submit}>
        <div className="brand">DataTap Admin</div>
        <p className="muted">
          Введите токен администратора (переменная <code>ADMIN_TOKEN</code> на
          сервере).
        </p>
        <input
          className="input"
          type="password"
          value={token}
          onChange={(event) => setToken(event.target.value)}
          placeholder="ADMIN_TOKEN"
          autoFocus
          autoComplete="off"
        />
        {error && <div className="error-text">{error}</div>}
        <button className="btn btn-accent" disabled={pending || !token.trim()}>
          {pending ? "Проверяем…" : "Войти"}
        </button>
      </form>
    </div>
  );
}

/** Один QueryClient на всё приложение. */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false },
  },
});
