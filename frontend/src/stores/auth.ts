/** Auth-store: вход по initData Telegram, выход, состояние сессии. */

import { create } from "zustand";
import { apiRequest, setUnauthorizedHandler } from "../lib/api";
import { clearTokens, getTokens, setTokens } from "../lib/session";
import type { AuthOut, MeOut, TokenPair } from "../lib/types";

export type AuthStatus =
  | "unknown" // ещё не пробовали входить
  | "loading"
  | "authed"
  | "unauthorized"; // токены истекли / нет initData

interface AuthState {
  status: AuthStatus;
  /** Сообщение для экрана unauthorized (почему разлогинились). */
  reason: string | null;
  login: (initData: string) => Promise<void>;
  logout: () => Promise<void>;
  /** Повторная попытка после unauthorized (пересобрать initData). */
  retry: () => Promise<void>;
  markUnauthorized: (reason?: string) => void;
  bootstrap: () => void;
}

/** initData для повторного входа храним отдельно (localStorage). */
const INIT_DATA_KEY = "datatap.init_data";

function storeInitData(initData: string): void {
  try {
    localStorage.setItem(INIT_DATA_KEY, initData);
  } catch {
    // Игнорируем: без storage повторный вход возможен только из Telegram.
  }
}

function loadInitData(): string {
  try {
    return localStorage.getItem(INIT_DATA_KEY) ?? "";
  } catch {
    return "";
  }
}

async function performLogin(initData: string): Promise<void> {
  const data = await apiRequest<AuthOut>("/auth/telegram", {
    method: "POST",
    body: { initData },
    auth: false,
  });
  setTokens(data.tokens);
  storeInitData(initData);
}

export const useAuth = create<AuthState>((set, get) => ({
  status: "unknown",
  reason: null,

  bootstrap: () => {
    setUnauthorizedHandler(() =>
      get().markUnauthorized("Сессия истекла — войдите снова"),
    );
    if (getTokens()) set({ status: "authed", reason: null });
  },

  login: async (initData: string) => {
    set({ status: "loading", reason: null });
    try {
      await performLogin(initData);
      set({ status: "authed", reason: null });
    } catch (error) {
      clearTokens();
      set({
        status: "unauthorized",
        reason: error instanceof Error ? error.message : "Ошибка входа",
      });
      throw error;
    }
  },

  logout: async () => {
    try {
      if (getTokens()) {
        await apiRequest("/auth/revoke", { method: "POST" });
      }
    } catch {
      // Выход локален даже при недоступности сервера.
    }
    clearTokens();
    set({ status: "unauthorized", reason: null });
  },

  retry: async () => {
    const saved = loadInitData();
    if (!saved) {
      set({ status: "unauthorized", reason: "Откройте приложение в Telegram" });
      return;
    }
    await get().login(saved);
  },

  markUnauthorized: (reason) => {
    clearTokens();
    set({ status: "unauthorized", reason: reason ?? null });
  },
}));

export type { TokenPair, MeOut };
