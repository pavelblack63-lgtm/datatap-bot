import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { clearTokens, setTokens } from "./lib/session";
import { useAuth } from "./stores/auth";
import type { GameState } from "./lib/types";

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

/** Стаб игрового состояния — минимум полей, которые читает GAME-экран. */
function gameStateStub(): GameState {
  return {
    user: {
      id: 1,
      tg_id: 111,
      username: "player",
      first_name: "Игрок",
      last_name: null,
      language_code: "ru",
      referral_code: "REF1",
      balance: 10_50,
      total_earned: 20_00,
      total_spent: 9_50,
      energy: 950,
      max_energy: 1000,
      tap_power: 2,
      passive_income_rate: 0,
      suspicion_level: "none",
      is_restricted: false,
      restricted_reason: null,
      tap_count: 42,
      login_days: 3,
      created_at: "2026-01-01T00:00:00Z",
    },
    config: {
      dats_scale: 100,
      tap_batch_max: 100,
      tap_max_per_second: 20,
      tap_burst: 10,
      tap_cooldown_ms: 100,
      energy_restore_sec: 3,
      passive_income_enabled: true,
      daily_reward_base: 100,
      daily_reward_max_streak: 7,
    },
    daily: {
      claimed_today: false,
      streak_day: 0,
      next_streak_day: 1,
      next_amount: 100,
      last_reward_date: null,
    },
    passive: { enabled: true, rate_per_minute: 1, pending_income: 0, pending_seconds: 0 },
    play_blocked: false,
    block_reason: null,
  };
}

function renderApp() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState({}, "", "/");
  useAuth.setState({ status: "unknown", reason: null });
  // Реалистичные ответы API: экраны сразу в состоянии успеха.
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/game/state")) return jsonResponse(gameStateStub());
      if (url.endsWith("/tasks")) return jsonResponse([]);
      if (url.endsWith("/upgrades")) return jsonResponse([]);
      if (url.endsWith("/referral")) {
        return jsonResponse({
          referral_code: "REF1",
          referred_count: 0,
          earned_total: 0,
          bonus_fixed: 100,
          bonus_percent: 5,
        });
      }
      if (url.endsWith("/auth/me")) {
        return jsonResponse({ user: gameStateStub().user, sessions: [] });
      }
      return jsonResponse({});
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  clearTokens();
  useAuth.setState({ status: "unknown", reason: null });
});

test("вне Telegram без токенов — экран входа с инструкцией", async () => {
  renderApp();

  await waitFor(() => {
    expect(screen.getByText("Откройте приложение внутри Telegram")).toBeTruthy();
  });
  expect(screen.getByText("Войти через Telegram")).toBeTruthy();
});

test("с сохранёнными токенами — приложение авторизовано, навигация из 5 вкладок", async () => {
  setTokens({
    access_token: "access",
    refresh_token: "refresh",
    expires_in: 3600,
    refresh_expires_at: "2030-01-01T00:00:00Z",
  });

  renderApp();

  await waitFor(() => {
    expect(screen.getByRole("tablist")).toBeTruthy();
  });
  const tabs = screen.getAllByRole("tab");
  expect(tabs).toHaveLength(5);
  expect(tabs.map((tab) => tab.textContent)).toEqual([
    "🎯Игра",
    "⚡Апгрейды",
    "✅Задания",
    "👥Друзья",
    "👤Профиль",
  ]);
  // GAME-экран отрисован: центральная кнопка нажатия.
  await waitFor(() => {
    expect(screen.getByLabelText("Нажать")).toBeTruthy();
  });
});

test("переключение вкладок отрисовывает соответствующий экран", async () => {
  setTokens({
    access_token: "access",
    refresh_token: "refresh",
    expires_in: 3600,
    refresh_expires_at: "2030-01-01T00:00:00Z",
  });

  renderApp();
  await waitFor(() => expect(screen.getByRole("tablist")).toBeTruthy());

  screen.getByRole("tab", { name: /Задания/ }).click();

  await waitFor(() => {
    expect(screen.getByRole("heading", { name: "Задания" })).toBeTruthy();
    expect(screen.getByText("Заданий пока нет")).toBeTruthy();
  });
});
