import { beforeEach, describe, expect, test, vi, type Mock } from "vitest";
import { ApiError } from "./api";
import { TapBuffer, type TapBufferCallbacks } from "./tapBuffer";
import type { TapOut } from "./types";

type SendFn = (batchId: string, taps: number, sequence: number) => Promise<TapOut>;

function tapOut(overrides: Partial<TapOut> = {}): TapOut {
  return {
    batch_id: "b",
    accepted_taps: 3,
    requested_taps: 3,
    reward: 3,
    balance: 100,
    energy: 97,
    max_energy: 1000,
    tap_power: 1,
    status: "ok",
    replayed: false,
    clamped: false,
    reject_reason: null,
    success: true,
    ...overrides,
  };
}

interface Harness {
  send: Mock<SendFn>;
  callbacks: TapBufferCallbacks;
  buffer: TapBuffer;
}

const defaultImpl: SendFn = (batchId, taps) =>
  Promise.resolve(
    tapOut({ batch_id: batchId, accepted_taps: taps, requested_taps: taps }),
  );

function harness(impl: SendFn = defaultImpl): Harness {
  const send = vi.fn<SendFn>(impl);
  const callbacks: TapBufferCallbacks = {
    onSuccess: vi.fn(),
    onRejected: vi.fn(),
    onNetworkError: vi.fn(),
  };
  return { send, callbacks, buffer: new TapBuffer(send, callbacks) };
}

describe("TapBuffer", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  test("успешный пакет закрывается НОВЫМ batchId (повтор не должен быть replayed)", async () => {
    const h = harness();
    h.buffer.add(3);
    const firstBatch = h.buffer.currentBatchId;

    await h.buffer.flush();

    expect(h.send).toHaveBeenCalledWith(firstBatch, 3, 1);
    expect(h.buffer.currentBatchId).not.toBe(firstBatch);
    expect(h.buffer.pendingCount).toBe(0);
    expect(h.callbacks.onSuccess).toHaveBeenCalledTimes(1);
  });

  test("сетевая ошибка: batchId и тапы сохраняются для идемпотентного повтора", async () => {
    const h = harness();
    h.buffer.add(2);
    const batch = h.buffer.currentBatchId;

    h.send.mockRejectedValueOnce(ApiError.network());
    await h.buffer.flush();

    expect(h.buffer.currentBatchId).toBe(batch);
    expect(h.buffer.pendingCount).toBe(2);
    expect(h.callbacks.onNetworkError).toHaveBeenCalledTimes(1);
    expect(h.callbacks.onRejected).not.toHaveBeenCalled();

    // Повтор после восстановления сети — тот же batchId и та же последовательность.
    await h.buffer.flush();
    expect(h.send).toHaveBeenLastCalledWith(batch, 2, 1);
    expect(h.buffer.pendingCount).toBe(0);
  });

  test("отказ сервера: пакет обнуляется, накопитель начинается заново", async () => {
    const h = harness();
    h.buffer.add(5);
    const batch = h.buffer.currentBatchId;

    h.send.mockRejectedValueOnce(new ApiError(409, "rate_limited", "Слишком часто"));
    await h.buffer.flush();

    expect(h.buffer.currentBatchId).not.toBe(batch);
    expect(h.buffer.pendingCount).toBe(0);
    expect(h.callbacks.onRejected).toHaveBeenCalledTimes(1);
    expect(h.callbacks.onSuccess).not.toHaveBeenCalled();
  });

  test("параллельный flush не отправляет второй пакет", async () => {
    const pending: { resolve: (() => void) | null } = {
      resolve: null,
    };
    const h = harness(
      (batchId, taps) =>
        new Promise<TapOut>((resolve) => {
          pending.resolve = () =>
            resolve(
              tapOut({
                batch_id: batchId,
                accepted_taps: taps,
                requested_taps: taps,
              }),
            );
        }),
    );

    h.buffer.add(1);
    const first = h.buffer.flush();
    await h.buffer.flush(); // пока inFlight — должен быть no-op
    expect(h.send).toHaveBeenCalledTimes(1);

    if (!pending.resolve) throw new Error("отправка не стартовала");
    pending.resolve();
    await first;
    expect(h.buffer.inFlight).toBe(false);
  });

  test("тапы, накопленные во время отправки, уходят в следующем пакете", async () => {
    const h = harness();
    h.buffer.add(2);
    const first = h.buffer.flush();
    h.buffer.add(4); // пока первый пакет в полёте
    await first;

    expect(h.buffer.pendingCount).toBe(4);
    await h.buffer.flush();
    expect(h.send).toHaveBeenLastCalledWith(expect.any(String), 4, 2);
    expect(h.buffer.pendingCount).toBe(0);
  });
});
