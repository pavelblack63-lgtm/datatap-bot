import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App, queryClient } from "./App";
import { clearAdminToken, getAdminToken } from "./lib/api";
import type { AdminDashboardOut, AdminMeOut } from "./lib/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const ME: AdminMeOut = {
  tg_id: 42,
  username: "boss",
  first_name: "Босс",
  via: "token",
};

const DASHBOARD: AdminDashboardOut = {
  players_total: 150,
  players_active_day: 20,
  players_active_week: 60,
  players_new_day: 3,
  players_new_week: 12,
  balance_total: 1_234_500,
  earned_total: 2_000_000,
  spent_total: 765_500,
  turnover_day_credits: 12_300,
  turnover_day_debits: 4_100,
  turnover_day_ops: 57,
  events_day: 9,
  events_day_high: 2,
  restricted_now: 4,
  suspicion_by_level: { none: 140, low: 8, high: 2 },
};

function stubFetch(
  impl: (url: string, init?: RequestInit) => Response | Promise<Response>,
) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
      impl(String(input), init),
    ),
  );
}

beforeEach(() => {
  localStorage.clear();
  clearAdminToken();
  queryClient.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  clearAdminToken();
  queryClient.clear();
});

test("без токена показывается экран входа", () => {
  render(<App />);

  expect(screen.getByText("DataTap Admin")).toBeTruthy();
  expect(screen.getByPlaceholderText("ADMIN_TOKEN")).toBeTruthy();
  expect(screen.queryByRole("navigation")).toBeNull();
});

test("неверный токен → понятная ошибка, панель не открывается", async () => {
  stubFetch(() =>
    jsonResponse({ error: { code: "invalid_token", message: "nope" } }, 401),
  );

  render(<App />);
  const input = screen.getByPlaceholderText("ADMIN_TOKEN");
  fireEvent.change(input, { target: { value: "wrong-token" } });
  fireEvent.click(screen.getByText("Войти"));

  await waitFor(() => {
    expect(screen.getByText("Неверный токен доступа")).toBeTruthy();
  });
  expect(getAdminToken()).toBeNull();
  expect(screen.getByPlaceholderText("ADMIN_TOKEN")).toBeTruthy();
});

test("верный токен → панель с 4 разделами и метриками дашборда", async () => {
  stubFetch((url) => {
    if (url.endsWith("/admin/me")) return jsonResponse(ME);
    if (url.endsWith("/admin/dashboard")) return jsonResponse(DASHBOARD);
    return jsonResponse({ error: { code: "not_found", message: url } }, 404);
  });

  render(<App />);
  fireEvent.change(screen.getByPlaceholderText("ADMIN_TOKEN"), {
    target: { value: "correct-token" },
  });
  fireEvent.click(screen.getByText("Войти"));

  await waitFor(() => {
    expect(screen.getByRole("heading", { name: "Дашборд" })).toBeTruthy();
  });

  // Токен сохранён для последующих запросов.
  expect(getAdminToken()).toBe("correct-token");

  // Метрики дашборда отрисованы.
  await waitFor(() => {
    expect(screen.getByText("150")).toBeTruthy();
  });
  expect(screen.getByText("Совокупный баланс")).toBeTruthy();
  expect(screen.getByText("12345.00 DATS")).toBeTruthy();

  // Все 4 раздела в навигации.
  for (const label of ["Дашборд", "Игроки", "События", "Аудит"]) {
    expect(screen.getByRole("button", { name: new RegExp(label) })).toBeTruthy();
  }

  // Кто вошёл.
  expect(screen.getByText(/вход: токен/)).toBeTruthy();
});

test("навигация между разделами работает", async () => {
  stubFetch((url) => {
    if (url.endsWith("/admin/me")) return jsonResponse(ME);
    if (url.endsWith("/admin/dashboard")) return jsonResponse(DASHBOARD);
    if (url.includes("/admin/players")) {
      return jsonResponse({ items: [], total: 0, limit: 20, offset: 0 });
    }
    if (url.includes("/admin/events") || url.includes("/admin/audit")) {
      return jsonResponse({ items: [], total: 0, limit: 30, offset: 0 });
    }
    return jsonResponse({ error: { code: "not_found", message: url } }, 404);
  });

  render(<App />);
  fireEvent.change(screen.getByPlaceholderText("ADMIN_TOKEN"), {
    target: { value: "correct-token" },
  });
  fireEvent.click(screen.getByText("Войти"));
  await waitFor(() => expect(screen.getByText("Дашборд")).toBeTruthy());

  fireEvent.click(screen.getByText(/Игроки/));
  await waitFor(() => expect(screen.getByText("Игроки не найдены")).toBeTruthy());

  fireEvent.click(screen.getByText(/События/));
  await waitFor(() => expect(screen.getByText("Событий не найдено")).toBeTruthy());

  fireEvent.click(screen.getByText(/Аудит/));
  await waitFor(() => expect(screen.getByText("Записей пока нет")).toBeTruthy());
});
