/** Экран FRIENDS: реферальная ссылка и статистика приглашений. */

import { useState } from "react";
import { formatDats } from "../lib/dats";
import { pushToast } from "../lib/toast";
import { useGameState, useLinkReferral, useReferral } from "../queries";

export function FriendsScreen() {
  const query = useReferral();
  const game = useGameState();
  const link = useLinkReferral();
  const [code, setCode] = useState("");
  const [copied, setCopied] = useState(false);

  if (query.isPending) {
    return (
      <div className="screen">
        <div className="skeleton-block" />
      </div>
    );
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

  const info = query.data;
  const botUsername = detectBotUsername();
  const inviteLink = botUsername
    ? `https://t.me/${botUsername}/start?startparam=${info.referral_code}`
    : `Код для друга: ${info.referral_code}`;

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(inviteLink);
      setCopied(true);
      pushToast("Ссылка скопирована", "success");
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      pushToast("Не удалось скопировать", "error");
    }
  };

  return (
    <div className="screen">
      <h1 className="screen-title">Друзья</h1>

      <div className="stat-row">
        <div className="stat-card">
          <div className="stat-value">{info.referred_count}</div>
          <div className="stat-label">Приглашено</div>
        </div>
        <div className="stat-card">
          <div className="stat-value">{formatDats(info.earned_total)}</div>
          <div className="stat-label">Заработано другом</div>
        </div>
        <div className="stat-card">
          <div className="stat-value">{formatDats(info.bonus_fixed)}</div>
          <div className="stat-label">Бонус за друга</div>
        </div>
      </div>

      <section className="card">
        <div className="card-title">Ваша ссылка</div>
        <div className="link-text">{inviteLink}</div>
        <button className="btn btn-accent" onClick={() => void copy()}>
          {copied ? "Скопировано ✓" : "Копировать"}
        </button>
      </section>

      <section className="card">
        <div className="card-title">Привязаться по коду друга</div>
        <div className="row">
          <input
            className="input"
            value={code}
            onChange={(event) => setCode(event.target.value)}
            placeholder="Код пригласившего"
            maxLength={32}
          />
          <button
            className="btn"
            disabled={link.isPending || !code.trim()}
            onClick={() =>
              link.mutate(code.trim(), {
                onSuccess: (result) => {
                  setCode("");
                  pushToast(
                    result.replayed
                      ? "Вы уже привязаны к этому коду"
                      : `Привязано! Бонус пригласившему: +${formatDats(result.referrer_reward)}`,
                    "success",
                  );
                },
                onError: (error) => pushToast(error.message, "error"),
              })
            }
          >
            Привязать
          </button>
        </div>
        <div className="muted">
          Бонус пригласившему: {formatDats(info.bonus_fixed)} DATS
          {info.bonus_percent > 0 && ` + ${info.bonus_percent}% с заработка`}
          {game.data ? "" : ""}
        </div>
      </section>
    </div>
  );
}

/** Имя бота из ссылки Mini App или из ?tgWebAppBot 参数 — иначе null. */
function detectBotUsername(): string | null {
  try {
    const source = window.Telegram?.WebApp?.initDataUnsafe?.start_param;
    void source;
    const url = new URL(window.location.href);
    const fromQuery = url.searchParams.get("bot");
    if (fromQuery) return fromQuery;
  } catch {
    // не в Telegram / недоступно
  }
  return null;
}
