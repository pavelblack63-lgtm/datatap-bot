/** HTTP-клиент Backend API.

- единый конверт ошибок `{"error": {code, message, details}}`;
- Bearer-токен из session; при 401 — однократный refresh (single-flight)
  и повтор запроса; неудача refresh → событие unauthorized для UI.
 */

import { clearTokens, getTokens, setTokens } from "./session";
import type { AuthOut } from "./types";

export const API_BASE = "/api/v1";

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details: Record<string, unknown> | null;

  constructor(
    status: number,
    code: string,
    message: string,
    details: Record<string, unknown> | null = null,
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }

  /** Сетевая ошибка (сервер недоступен) — статус 0. */
  static network(message = "Нет связи с сервером"): ApiError {
    return new ApiError(0, "network_error", message);
  }
}

type UnauthorizedHandler = () => void;

let onUnauthorized: UnauthorizedHandler | null = null;

/** App регистрирует обработчик: показать экран повторного входа. */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  onUnauthorized = handler;
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  /** Авторизованный запрос (по умолчанию true). */
  auth?: boolean;
  /** Только внутреннее использование: защита от зацикливания refresh. */
  _retried?: boolean;
}

async function toApiError(response: Response): Promise<ApiError> {
  let code = "http_error";
  let message = `Ошибка запроса (${response.status})`;
  let details: Record<string, unknown> | null = null;
  try {
    const body = (await response.json()) as {
      error?: { code?: string; message?: string; details?: Record<string, unknown> };
    };
    if (body.error) {
      code = body.error.code ?? code;
      message = body.error.message ?? message;
      details = body.error.details ?? null;
    }
  } catch {
    // Ответ без конверта (например, HTML от прокси) — оставляем общее сообщение.
  }
  return new ApiError(response.status, code, message, details);
}

/** Однократный refresh токенов; параллельные вызовы делят один промис. */
let refreshInFlight: Promise<boolean> | null = null;

async function refreshSession(): Promise<boolean> {
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = (async () => {
    const current = getTokens();
    if (!current) return false;
    try {
      const response = await fetch(`${API_BASE}/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refreshToken: current.refresh_token }),
      });
      if (!response.ok) {
        clearTokens();
        return false;
      }
      const data = (await response.json()) as AuthOut;
      setTokens(data.tokens);
      return true;
    } catch {
      // Сетевая ошибка: токены сохраняем — повторим при следующем запросе.
      return false;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

export async function apiRequest<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const { method = "GET", body, auth = true, _retried = false } = options;

  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (auth) {
    const tokens = getTokens();
    if (tokens) headers["Authorization"] = `Bearer ${tokens.access_token}`;
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw ApiError.network();
  }

  if (response.status === 401 && auth && !_retried) {
    const refreshed = await refreshSession();
    if (refreshed) {
      return apiRequest<T>(path, { ...options, _retried: true });
    }
    onUnauthorized?.();
    throw new ApiError(401, "unauthorized", "Сессия истекла — войдите снова");
  }

  if (!response.ok) throw await toApiError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}
