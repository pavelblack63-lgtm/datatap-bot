import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { clearAdminToken, setAdminToken } from "../lib/api";
import type { AdminPlayerDetailOut } from "../lib/types";
import { PlayerDetail } from "./PlayerDetail";

const DETAIL: AdminPlayerDetailOut = {
  player: {
    id: 7,
    tg_id: 111,
    username: "player",
    first_name: "Игрок",
    balance: 5_000,
    total_earned: 9_000,
    total_spent: 4_000,
    suspicion_score: 30,
    suspicion_level: "low",
    is_restricted: false,
    restricted_reason: null,
    tap_count: 1_200,
    is_active: true,
    created_at: "2026-01-01T00:00:00Z",
    last_login_at: "2026-06-01T00:00:00Z",
    last_tap_at: "2026-06-02T00:00:00Z",
  },
  restriction: null,
  transactions: [],
  events: [],
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

type FetchCall = { url: string; init?: RequestInit };

function renderDetail() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const calls: FetchCall[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, init });
      if (url.endsWith("/players/7") && (!init || !init.method || init.method === "GET")) {
        return jsonResponse(DETAIL);
      }
      if (url.endsWith("/players/7/adjust")) {
        const body = JSON.parse(String(init?.body)) as { amount: number };
        return jsonResponse({
          transaction_id: 55,
          amount: body.amount,
          balance: 5_000 + body.amount,
          audit_id: 9,
          replayed: false,
        });
      }
      if (url.endsWith("/players/7/restrict")) {
        return jsonResponse({
          restriction: {
            id: 3,
            user_id: 7,
            restriction_type: "READ_ONLY",
            reason: "тест",
            expires_at: null,
            created_by: 1,
            created_at: "2026-06-07T00:00:00Z",
            lifted_at: null,
            lifted_by: null,
          },
          audit_id: 10,
        });
      }
      return jsonResponse({ error: { code: "not_found", message: url } }, 404);
    }),
  );

  const utils = render(
    <QueryClientProvider client={client}>
      <PlayerDetail userId={7} onClose={() => undefined} />
    </QueryClientProvider>,
  );
  return { ...utils, calls };
}

beforeEach(() => {
  localStorage.clear();
  clearAdminToken();
  setAdminToken("test-token");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  clearAdminToken();
});

test("карточка игрока загружается и показывает баланс", async () => {
  renderDetail();

  await waitFor(() => {
    expect(screen.getByText("TG 111")).toBeTruthy();
  });
  expect(screen.getByText(/баланс 50\.00/)).toBeTruthy();
  expect(screen.getByText("подозрение 30 (low)")).toBeTruthy();
});

test("корректировка: короткая причина блокирует отправку", async () => {
  renderDetail();
  await waitFor(() => expect(screen.getByText("TG 111")).toBeTruthy());

  fireEvent.change(screen.getByPlaceholderText("например: 100 или -500"), {
    target: { value: "100" },
  });
  fireEvent.change(screen.getByPlaceholderText("Компенсация за инцидент"), {
    target: { value: "abc" },
  });

  expect(screen.getByText("Причина слишком короткая (минимум 5 символов)")).toBeTruthy();
  expect((screen.getByText("Применить") as HTMLButtonElement).disabled).toBe(true);
});

test("корректировка: валидные данные уходят с правильным телом", async () => {
  const { calls } = renderDetail();
  await waitFor(() => expect(screen.getByText("TG 111")).toBeTruthy());

  fireEvent.change(screen.getByPlaceholderText("например: 100 или -500"), {
    target: { value: "-250" },
  });
  fireEvent.change(screen.getByPlaceholderText("Компенсация за инцидент"), {
    target: { value: "Корректировка за дубль" },
  });

  const button = screen.getByText("Применить") as HTMLButtonElement;
  expect(button.disabled).toBe(false);
  fireEvent.click(button);

  await waitFor(() => {
    expect(
      screen.getByText(/Готово: -2\.50 → баланс 47\.50 \(транзакция #55\)/),
    ).toBeTruthy();
  });

  const adjustCall = calls.find((call) => call.url.endsWith("/adjust"));
  expect(adjustCall).toBeTruthy();
  expect(adjustCall?.init?.method).toBe("POST");
  const body = JSON.parse(String(adjustCall?.init?.body)) as Record<string, unknown>;
  expect(body.amount).toBe(-250);
  expect(body.reason).toBe("Корректировка за дубль");
  // Ключ идемпотентности обязателен: ретрай не должен списать дважды.
  expect(typeof body.idempotencyKey).toBe("string");
  expect(String(body.idempotencyKey).length).toBeGreaterThan(8);
  expect(new Headers(adjustCall?.init?.headers).get("X-Admin-Token")).toBe(
    "test-token",
  );
});

test("ретрай после сетевой ошибки уходит с ТЕМ ЖЕ ключом идемпотентности", async () => {
  const calls: { url: string; init?: RequestInit }[] = [];
  let adjustAttempts = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, init });
      if (url.endsWith("/players/7") && (!init?.method || init.method === "GET")) {
        return jsonResponse(DETAIL);
      }
      if (url.endsWith("/players/7/adjust")) {
        adjustAttempts += 1;
        if (adjustAttempts === 1) {
          throw new TypeError("fetch failed"); // первый запрос «потерялся»
        }
        const body = JSON.parse(String(init?.body)) as { amount: number };
        return jsonResponse({
          transaction_id: 77,
          amount: body.amount,
          balance: 5_000 + body.amount,
          audit_id: 11,
          replayed: true,
        });
      }
      return jsonResponse({ error: { code: "not_found", message: url } }, 404);
    }),
  );

  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <PlayerDetail userId={7} onClose={() => undefined} />
    </QueryClientProvider>,
  );
  await waitFor(() => expect(screen.getByText("TG 111")).toBeTruthy());

  fireEvent.change(screen.getByPlaceholderText("например: 100 или -500"), {
    target: { value: "75" },
  });
  fireEvent.change(screen.getByPlaceholderText("Компенсация за инцидент"), {
    target: { value: "Повтор после обрыва" },
  });

  fireEvent.click(screen.getByText("Применить"));
  await waitFor(() => {
    expect(screen.getByText("Нет связи с сервером")).toBeTruthy();
  });

  // Повторная отправка без правок формы.
  fireEvent.click(screen.getByText("Применить"));
  await waitFor(() => {
    expect(screen.getByText(/Готово: \+0\.75 → баланс 50\.75/)).toBeTruthy();
  });

  const adjustCalls = calls.filter((call) => call.url.endsWith("/adjust"));
  expect(adjustCalls).toHaveLength(2);
  const keyOf = (call: { init?: RequestInit }) =>
    (JSON.parse(String(call.init?.body)) as { idempotencyKey: string })
      .idempotencyKey;
  expect(keyOf(adjustCalls[0])).toBeTruthy();
  expect(keyOf(adjustCalls[1])).toBe(keyOf(adjustCalls[0]));
});

test("наложение ограничения требует причину от 5 символов", async () => {
  renderDetail();
  await waitFor(() => expect(screen.getByText("TG 111")).toBeTruthy());

  fireEvent.click(screen.getByText("Ограничение"));
  expect(screen.getByText("Наложить ограничение")).toBeTruthy();

  fireEvent.change(screen.getByPlaceholderText("Накрутка тапов по подозрению"), {
    target: { value: "бот" },
  });
  expect(
    (screen.getByText("Наложить ограничение") as HTMLButtonElement).disabled,
  ).toBe(true);

  fireEvent.change(screen.getByPlaceholderText("Накрутка тапов по подозрению"), {
    target: { value: "Массовая накрутка тапов" },
  });
  expect(
    (screen.getByText("Наложить ограничение") as HTMLButtonElement).disabled,
  ).toBe(false);
});
