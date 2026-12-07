import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { ApiError, apiRequest, setUnauthorizedHandler } from "./api";
import { clearTokens, setTokens } from "./session";
import type { AuthOut } from "./types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function newTokens(access: string): AuthOut {
  return {
    tokens: {
      access_token: access,
      refresh_token: "refresh-token",
      expires_in: 3600,
      refresh_expires_at: "2030-01-01T00:00:00Z",
    },
    user: {} as AuthOut["user"],
    created: false,
  };
}

describe("apiRequest", () => {
  beforeEach(() => {
    clearTokens();
    setUnauthorizedHandler(null);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    clearTokens();
    setUnauthorizedHandler(null);
  });

  test("ошибка сервера разбирается из конверта {error: {code, message}}", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse({
        error: { code: "not_found", message: "Задание не найдено" },
      }, 404),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(apiRequest("/tasks/x/claim", { method: "POST" })).rejects.toMatchObject({
      status: 404,
      code: "not_found",
      message: "Задание не найдено",
    });
  });

  test("401 → однократный refresh и повтор с новым токеном", async () => {
    setTokens({
      access_token: "old-token",
      refresh_token: "refresh-token",
      expires_in: 3600,
      refresh_expires_at: "2030-01-01T00:00:00Z",
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/auth/refresh")) {
        return jsonResponse(newTokens("new-token"));
      }
      const auth = new Headers(init?.headers).get("Authorization");
      if (auth === "Bearer old-token") {
        return jsonResponse({ error: { code: "unauthorized", message: "expired" } }, 401);
      }
      expect(auth).toBe("Bearer new-token");
      return jsonResponse({ ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);

    const result = await apiRequest<{ ok: boolean }>("/game/state");
    expect(result).toEqual({ ok: true });
    // 1) исходный запрос, 2) refresh, 3) повтор с новым токеном.
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  test("401 → неудачный refresh → событие unauthorized и отказ", async () => {
    setTokens({
      access_token: "old-token",
      refresh_token: "bad-refresh",
      expires_in: 3600,
      refresh_expires_at: "2030-01-01T00:00:00Z",
    });
    const onUnauthorized = vi.fn();
    setUnauthorizedHandler(onUnauthorized);

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/auth/refresh")) {
        return jsonResponse({ error: { code: "invalid_refresh", message: "no" } }, 401);
      }
      return jsonResponse({ error: { code: "unauthorized", message: "expired" } }, 401);
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(apiRequest("/game/state")).rejects.toMatchObject({
      status: 401,
      code: "unauthorized",
    });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  test("недоступный сервер → ApiError со статусом 0 (не путаем с отказом экономики)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("fetch failed");
      }),
    );

    const error = await apiRequest("/game/state").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(0);
    expect((error as ApiError).code).toBe("network_error");
  });
});
