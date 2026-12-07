/** Буфер нажатий: накапливает тапы и отправляет их пакетами.

Правила идемпотентности (зеркало серверной логики):
- успешный пакет закрывается НОВЫМ batchId (повтор того же batchId
  вернул бы replayed и не начислил бы);
- сетевая ошибка — тот же batchId повторяется: сервер мог обработать
  пакет, и идемпотентный повтор вернёт тот же результат;
- ответ сервера с отказом (409/422 и т.п.) — пакет отклонён, тапы
  не начислены; накопитель сбрасывается, состояние игры обновляется.
 */

import { ApiError, apiRequest } from "./api";
import type { TapOut } from "./types";

export interface TapBufferCallbacks {
  onSuccess: (result: TapOut) => void;
  /** Сервер отклонил пакет (не сетевая ошибка). */
  onRejected: (error: ApiError) => void;
  /** Сеть недоступна — пакет будет повторён с тем же batchId. */
  onNetworkError?: (error: ApiError) => void;
}

const uuid = (): string =>
  typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `b-${Date.now()}-${Math.random().toString(16).slice(2)}`;

export class TapBuffer {
  private pending = 0;
  private batchId = uuid();
  private sequence = 1;
  private inflight = false;

  constructor(
    private readonly send: (
      batchId: string,
      taps: number,
      sequence: number,
    ) => Promise<TapOut>,
    private readonly callbacks: TapBufferCallbacks,
  ) {}

  get pendingCount(): number {
    return this.pending;
  }

  get inFlight(): boolean {
    return this.inflight;
  }

  /** Текущий batchId (для тестов и диагностики). */
  get currentBatchId(): string {
    return this.batchId;
  }

  add(taps = 1): void {
    if (taps > 0) this.pending += taps;
  }

  /** Отправляет накопленное; безопасно вызывать по таймеру. */
  async flush(): Promise<void> {
    if (this.inflight || this.pending === 0) return;
    this.inflight = true;
    const taps = this.pending;
    try {
      const result = await this.send(this.batchId, taps, this.sequence);
      this.pending = Math.max(0, this.pending - result.accepted_taps);
      this.sequence += 1;
      this.batchId = uuid();
      this.callbacks.onSuccess(result);
    } catch (error) {
      const apiError =
        error instanceof ApiError ? error : ApiError.network(String(error));
      if (apiError.status === 0) {
        // Сеть: сохраняем batchId и тапы — повтор при следующем flush.
        this.callbacks.onNetworkError?.(apiError);
      } else {
        // Сервер ответил отказом: пакет не начислен, начинаем заново.
        this.pending = 0;
        this.sequence += 1;
        this.batchId = uuid();
        this.callbacks.onRejected(apiError);
      }
    } finally {
      this.inflight = false;
    }
  }
}

/** Стандартный отправитель через API. */
export function sendTaps(
  batchId: string,
  taps: number,
  sequence: number,
): Promise<TapOut> {
  return apiRequest<TapOut>("/game/tap", {
    method: "POST",
    body: { batchId, taps, sequence },
  });
}
