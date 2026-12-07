/** Хранилище пары токенов: память + localStorage.

Отдельный модуль без зависимостей от api/auth — чтобы не было циклов
(api → auth → api). Обновляется из auth-store и из refresh-потока в api.
 */

import type { TokenPair } from "./types";

const STORAGE_KEY = "datatap.tokens";

function load(): TokenPair | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as TokenPair;
    return parsed.access_token && parsed.refresh_token ? parsed : null;
  } catch {
    return null;
  }
}

let tokens: TokenPair | null = load();

export function getTokens(): TokenPair | null {
  return tokens;
}

export function setTokens(next: TokenPair | null): void {
  tokens = next;
  try {
    if (next) {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } else {
      localStorage.removeItem(STORAGE_KEY);
    }
  } catch {
    // Приватный режим браузера: работаем только в памяти.
  }
}

export function clearTokens(): void {
  setTokens(null);
}
