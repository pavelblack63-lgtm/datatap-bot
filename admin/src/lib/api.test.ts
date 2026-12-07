import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import {
  AdminApiError,
  adminRequest,
  clearAdminToken,
  getAdminToken,
  setAdminToken,
} from "./api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("adminRequest", () => {
  beforeEach(() => {
    clearAdminToken();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    clearAdminToken();
  });

  test("запрос уходит с заголовком X-Admin-Token", async () => {
    setAdminToken("secret-token-value");
    expect(getAdminToken()).toBe("secret-token-value");

    const fetchMock = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>(
      async () => jsonResponse({ tg_id: 1, via: "token" }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const result = await adminRequest<{ tg_id: number }>("/me");
    expect(result.tg_id).toBe(1);

    const [url, init] = fetchMock.mock.calls[0];
    const headers = new Headers(init?.headers);
    expect(headers.get("X-Admin-Token")).toBe("secret-token-value");
    expect(url).toBe("/api/v1/admin/me");
  });

  test("401 разбирается из конверта ошибок сервера", async () => {
    setAdminToken("wrong");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({ error: { code: "invalid_token", message: "Токен отклонён" } }, 401),
      ),
    );

    const error = await adminRequest("/dashboard").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(AdminApiError);
    expect((error as AdminApiError).status).toBe(401);
    expect((error as AdminApiError).code).toBe("invalid_token");
    expect((error as AdminApiError).message).toBe("Токен отклонён");
  });

  test("недоступный сервер → статус 0 (network_error)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("fetch failed");
      }),
    );

    const error = await adminRequest("/dashboard").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(AdminApiError);
    expect((error as AdminApiError).status).toBe(0);
    expect((error as AdminApiError).code).toBe("network_error");
  });
});
