/** Глобальная декларация window.Telegram (SDK её не добавляет сам). */

import type { Telegram } from "@twa-dev/types";

declare global {
  interface Window {
    Telegram?: Partial<Telegram>;
  }
}

export {};
