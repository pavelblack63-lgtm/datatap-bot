/** Корневое приложение: авторизация, нижняя навигация, тосты. */

import { useEffect, useState, type ReactNode } from "react";
import { dismissToast, useToasts } from "./lib/toast";
import { getTokens } from "./lib/session";
import { initTelegram } from "./lib/telegram";
import { useAuth } from "./stores/auth";
import { FriendsScreen } from "./screens/FriendsScreen";
import { GameScreen } from "./screens/GameScreen";
import { ProfileScreen } from "./screens/ProfileScreen";
import { TasksScreen } from "./screens/TasksScreen";
import { UpgradesScreen } from "./screens/UpgradesScreen";

type TabId = "game" | "upgrades" | "tasks" | "friends" | "profile";

const TABS: { id: TabId; label: string; icon: string }[] = [
  { id: "game", label: "Игра", icon: "🎯" },
  { id: "upgrades", label: "Апгрейды", icon: "⚡" },
  { id: "tasks", label: "Задания", icon: "✅" },
  { id: "friends", label: "Друзья", icon: "👥" },
  { id: "profile", label: "Профиль", icon: "👤" },
];

export function App() {
  const status = useAuth((state) => state.status);
  const [tab, setTab] = useState<TabId>("game");

  // Первичная авторизация: initData Telegram → dev-fallback ?initData= → инструкция.
  useEffect(() => {
    useAuth.getState().bootstrap();
    const telegram = initTelegram();
    const queryInitData = new URLSearchParams(window.location.search).get(
      "initData",
    );
    const initData = telegram.initData || queryInitData || "";
    if (useAuth.getState().status === "authed") return;
    if (initData) {
      void useAuth
        .getState()
        .login(initData)
        .catch(() => undefined); // статус уже выставлен в store
    } else if (!getTokens()) {
      useAuth
        .getState()
        .markUnauthorized("Откройте приложение внутри Telegram");
    }
  }, []);

  if (status === "authed") {
    return (
      <div className="app">
        <main className="content">{renderTab(tab)}</main>
        <nav className="tabbar" role="tablist">
          {TABS.map((item) => (
            <button
              key={item.id}
              role="tab"
              aria-selected={tab === item.id}
              className={`tab${tab === item.id ? " tab-active" : ""}`}
              onClick={() => setTab(item.id)}
            >
              <span className="tab-icon">{item.icon}</span>
              <span className="tab-label">{item.label}</span>
            </button>
          ))}
        </nav>
        <ToastLayer />
      </div>
    );
  }

  if (status === "unknown" || status === "loading") {
    return (
      <div className="app splash">
        <div className="spinner" aria-label="Загрузка" />
        <div className="muted">Загрузка…</div>
      </div>
    );
  }

  return (
    <div className="app">
      <LoginScreen />
      <ToastLayer />
    </div>
  );
}

function renderTab(tab: TabId): ReactNode {
  switch (tab) {
    case "game":
      return <GameScreen />;
    case "upgrades":
      return <UpgradesScreen />;
    case "tasks":
      return <TasksScreen />;
    case "friends":
      return <FriendsScreen />;
    case "profile":
      return <ProfileScreen />;
  }
}

/** Экран повторного входа: свежий initData из Telegram или сохранённый. */
function LoginScreen() {
  const reason = useAuth((state) => state.reason);
  const status = useAuth((state) => state.status);

  const handleLogin = () => {
    const auth = useAuth.getState();
    const telegram = initTelegram();
    const attempt = telegram.initData || null;
    const promise = attempt ? auth.login(attempt) : auth.retry();
    void promise.catch(() => undefined);
  };

  return (
    <div className="screen login-screen">
      <div className="logo">DataTap</div>
      <p className="muted">
        {reason ?? "Войдите, чтобы продолжить игру"}
      </p>
      <button
        className="btn btn-accent btn-lg"
        disabled={status === "loading"}
        onClick={handleLogin}
      >
        {status === "loading" ? "Входим…" : "Войти через Telegram"}
      </button>
      <p className="muted small">
        Откройте приложение из бота Telegram — initData подписано сервером и
        не подделаётся.
      </p>
    </div>
  );
}

function ToastLayer() {
  const toasts = useToasts();
  if (toasts.length === 0) return null;
  return (
    <div className="toasts" role="status">
      {toasts.map((toast) => (
        <button
          key={toast.id}
          className={`toast toast-${toast.kind}`}
          onClick={() => dismissToast(toast.id)}
        >
          {toast.text}
        </button>
      ))}
    </div>
  );
}
