/** HTTP-клиент Admin API.

Единственный механизм входа — заголовок `X-Admin-Token` (значение
настраивается через переменную окружения ADMIN_TOKEN на сервере).
Конверт ошибок сервера: `{"error": {code, message, details}}`.
 */

export const API_BASE = "/api/v1/admin";

const TOKEN_KEY = "datatap.admin_token";

export function getAdminToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setAdminToken(token: string): void {
  try {
    localStorage.setItem(TOKEN_KEY, token);
  } catch {
    // Приватный режим — держим токен только в памяти модуля.
    memoryToken = token;
  }
}

export function clearAdminToken(): void {
  memoryToken = null;
  try {
    localStorage.removeItem(TOKEN_KEY);
  } catch {
    // ignore
  }
}

let memoryToken: string | null = null;

export class AdminApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "AdminApiError";
    this.status = status;
    this.code = code;
  }
}

interface RequestOptions {
  method?: "GET" | "POST";
  body?: unknown;
}

export async function adminRequest<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const { method = "GET", body } = options;
  const token = getAdminToken() ?? memoryToken;

  const headers: Record<string, string> = {};
  if (token) headers["X-Admin-Token"] = token;
  if (body !== undefined) headers["Content-Type"] = "application/json";

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new AdminApiError(0, "network_error", "Нет связи с сервером");
  }

  if (!response.ok) {
    let code = "http_error";
    let message = `Ошибка запроса (${response.status})`;
    try {
      const parsed = (await response.json()) as {
        error?: { code?: string; message?: string };
      };
      if (parsed.error) {
        code = parsed.error.code ?? code;
        message = parsed.error.message ?? message;
      }
    } catch {
      // Ответ без конверта — оставляем общее сообщение.
    }
    throw new AdminApiError(response.status, code, message);
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}
