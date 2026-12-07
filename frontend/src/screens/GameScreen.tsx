/** Экран GAME: центральный кластер нажатий, ежедневка, комбо-код. */

import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../lib/api";
import { formatDats } from "../lib/dats";
import { TapBuffer, sendTaps } from "../lib/tapBuffer";
import { haptic } from "../lib/telegram";
import { pushToast } from "../lib/toast";
import { useClaimCombo, useClaimDaily, useGameState, queryKeys } from "../queries";
import type { GameState, TapOut } from "../lib/types";

const FLUSH_INTERVAL_MS = 500;

export function GameScreen() {
  const query = useGameState();
  const client = useQueryClient();
  const [offline, setOffline] = useState(false);
  const [flash, setFlash] = useState<number | null>(null);
  const [comboCode, setComboCode] = useState("");
  const [pressed, setPressed] = useState(false);

  // Буфер живёт между рендерами; колбэки читают актуальные значения через ref.
  const bufferRef = useRef<TapBuffer | null>(null);
  if (bufferRef.current === null) {
    bufferRef.current = new TapBuffer(sendTaps, {
      onSuccess: (result: TapOut) => {
        setOffline(false);
        applyTapResult(client, result);
        setFlash(result.reward);
        window.setTimeout(() => setFlash(null), 500);
      },
      onRejected: (error: ApiError) => {
        pushToast(error.message, "error");
        void client.invalidateQueries({ queryKey: queryKeys.game });
      },
      onNetworkError: () => setOffline(true),
    });
  }

  // Периодическая отправка накопленных тапов.
  useEffect(() => {
    const timer = window.setInterval(() => {
      void bufferRef.current?.flush();
    }, FLUSH_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, []);

  const claimDaily = useClaimDaily();
  const claimCombo = useClaimCombo();

  if (query.isPending) {
    return <div className="screen"><div className="skeleton-block" /></div>;
  }
  if (query.isError) {
    return (
      <div className="screen">
        <div className="error-box">
          <p>{query.error.message}</p>
          <button className="btn" onClick={() => query.refetch()}>
            Повторить
          </button>
        </div>
      </div>
    );
  }

  const game: GameState = query.data;
  const { user, config, daily, passive } = game;
  const pending = bufferRef.current?.pendingCount ?? 0;

  const addTap = () => {
    if (game.play_blocked) {
      pushToast(game.block_reason ?? "Игровая активность ограничена", "error");
      return;
    }
    if (user.energy <= pending) {
      pushToast("Энергия закончилась — дождитесь восстановления", "error");
      return;
    }
    bufferRef.current?.add(1);
    setPressed(true);
    window.setTimeout(() => setPressed(false), 80);
    haptic("light");
    if ((bufferRef.current?.pendingCount ?? 0) >= config.tap_burst) {
      void bufferRef.current?.flush();
    }
  };

  const onComboSubmit = () => {
    const code = comboCode.trim();
    if (!code) return;
    claimCombo.mutate(code, {
      onSuccess: (result) => {
        setComboCode("");
        pushToast(`Комбо +${formatDats(result.reward)}`, "success");
      },
      onError: (error) => pushToast(error.message, "error"),
    });
  };

  return (
    <div className="screen game-screen">
      {game.play_blocked && (
        <div className="banner banner-blocked">
          {game.block_reason ?? "Игровая активность ограничена"}
        </div>
      )}
      {offline && (
        <div className="banner banner-warn">Нет связи — отправим тапы позже</div>
      )}

      <div className="balance-block">
        <div className="balance">{formatDats(user.balance)}</div>
        <div className="balance-label">DATS</div>
        {flash !== null && flash > 0 && (
          <div className="balance-flash">+{formatDats(flash)}</div>
        )}
      </div>

      <div className="energy-block">
        <div className="energy-row">
          <span>⚡ Энергия</span>
          <span>
            {user.energy} / {user.max_energy}
          </span>
        </div>
        <div className="energy-bar">
          <div
            className="energy-fill"
            style={{
              width: `${Math.max(
                0,
                Math.min(100, (user.energy / user.max_energy) * 100),
              )}%`,
            }}
          />
        </div>
        <div className="muted">
          Сила тапа: {user.tap_power} · Восстановление: {config.energy_restore_sec} c
        </div>
      </div>

      <button
        className={`tap-button${pressed ? " tap-button-pressed" : ""}`}
        onPointerDown={addTap}
        aria-label="Нажать"
        disabled={game.play_blocked}
      >
        <span className="tap-inner">
          TAP
          {pending > 0 && <span className="tap-pending">{pending}</span>}
        </span>
      </button>

      <div className="stat-row">
        <div className="stat-card">
          <div className="stat-value">{user.tap_count}</div>
          <div className="stat-label">Нажатий</div>
        </div>
        <div className="stat-card">
          <div className="stat-value">{formatDats(user.total_earned)}</div>
          <div className="stat-label">Заработано</div>
        </div>
        <div className="stat-card">
          <div className="stat-value">
            {passive.enabled ? formatDats(passive.pending_income) : "—"}
          </div>
          <div className="stat-label">Пассивный доход</div>
        </div>
      </div>

      <section className="card">
        <div className="card-title">Ежедневная награда</div>
        {daily.claimed_today ? (
          <div className="muted">
            Серия: {daily.streak_day} дн. · следующая награда{" "}
            {formatDats(daily.next_amount)} завтра
          </div>
        ) : (
          <div className="row">
            <div className="muted">
              День {daily.next_streak_day} · {formatDats(daily.next_amount)}
            </div>
            <button
              className="btn btn-accent"
              disabled={claimDaily.isPending}
              onClick={() =>
                claimDaily.mutate(undefined, {
                  onSuccess: (result) =>
                    pushToast(
                      `Награда +${formatDats(result.amount)} (день ${result.streak_day})`,
                      "success",
                    ),
                  onError: (error) => pushToast(error.message, "error"),
                })
              }
            >
              {claimDaily.isPending ? "..." : "Получить"}
            </button>
          </div>
        )}
      </section>

      <section className="card">
        <div className="card-title">Комбо-код</div>
        <div className="row">
          <input
            className="input"
            value={comboCode}
            onChange={(event) => setComboCode(event.target.value)}
            placeholder="Введите код"
            maxLength={64}
          />
          <button
            className="btn"
            disabled={claimCombo.isPending || !comboCode.trim()}
            onClick={onComboSubmit}
          >
            Активировать
          </button>
        </div>
      </section>
    </div>
  );
}

/** Ответ тапа применяется в кэш состояния — баланс всегда от сервера. */
function applyTapResult(
  client: ReturnType<typeof useQueryClient>,
  result: TapOut,
): void {
  client.setQueryData<GameState>(queryKeys.game, (prev) =>
    prev
      ? {
          ...prev,
          user: {
            ...prev.user,
            balance: result.balance,
            energy: result.energy,
            max_energy: result.max_energy,
            tap_power: result.tap_power,
          },
        }
      : prev,
  );
}
