/** Обёртка Telegram Mini App SDK (@twa-dev/sdk).

Инкапсулирует доступ к window.Telegram.WebApp: если SDK отсутствует
(обычный браузер), приложение не падает — возвращается null-объект
с пустым initData, а UI показывает инструкцию «откройте в Telegram».
 */

import WebApp from "@twa-dev/sdk";

export interface TelegramInfo {
  /** Подписанная строка initData (пусто вне Telegram). */
  initData: string;
  /** Доступен ли реальный Mini App (открыт внутри Telegram). */
  available: boolean;
  username: string | null;
}

export function initTelegram(): TelegramInfo {
  const available = typeof WebApp.initData === "string" && WebApp.initData.length > 0;
  try {
    WebApp.ready();
    WebApp.expand();
  } catch {
    // Не в Telegram — продолжаем без SDK-вызовов.
  }
  applyTheme();
  return {
    initData: available ? WebApp.initData : "",
    available,
    username: null,
  };
}

/** Применяет тему Telegram как CSS-переменные (--tg-*). */
export function applyTheme(): void {
  const params = (WebApp as unknown as { themeParams?: Record<string, string> })
    .themeParams;
  if (!params) return;
  const root = document.documentElement;
  const map: Record<string, string> = {
    bg_color: "--tg-bg",
    text_color: "--tg-text",
    hint_color: "--tg-hint",
    button_color: "--tg-button",
    button_text_color: "--tg-button-text",
    secondary_bg_color: "--tg-secondary",
    accent_text_color: "--tg-accent",
  };
  for (const [from, to] of Object.entries(map)) {
    const value = params[from];
    if (value) root.style.setProperty(to, value);
  }
}

/** Haptic-отклик (если доступен) — безопасно вне Telegram. */
export function haptic(style: "light" | "medium" | "heavy" = "light"): void {
  try {
    WebApp.HapticFeedback?.impactOccurred(style);
  } catch {
    // Нет SDK — тихо пропускаем.
  }
}
