/** Карточка игрока: история и действия (adjust / restrict / lift / reset-score).

Каждое действие требует причины ≥5 символов — проверка до отправки
(сервер валидирует повторно).
 */

import { useRef, useState } from "react";
import { AdminApiError } from "../lib/api";
import { formatDats, formatDateTime, parseAmount, validateReason } from "../lib/format";
import { newIdempotencyKey } from "../lib/keys";
import {
  useAdjustBalance,
  useLiftRestriction,
  usePlayerDetail,
  useResetScore,
  useRestrict,
} from "../queries";
import type { RestrictionType } from "../lib/types";

interface Props {
  userId: number;
  onClose: () => void;
}

type TabId = "adjust" | "restrict" | "reset";

export function PlayerDetail({ userId, onClose }: Props) {
  const query = usePlayerDetail(userId);
  const [tab, setTab] = useState<TabId>("adjust");

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal"
        role="dialog"
        aria-label="Карточка игрока"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="row row-between">
          <div className="card-title">Карточка игрока</div>
          <button className="btn btn-ghost" onClick={onClose} aria-label="Закрыть">
            ✕
          </button>
        </div>

        {query.isPending && <div className="skeleton-block tall" />}
        {query.isError && (
          <div className="error-box">
            <p>{query.error.message}</p>
            <button className="btn" onClick={() => query.refetch()}>
              Повторить
            </button>
          </div>
        )}

        {query.data && (
          <>
            <div className="detail-head">
              <div>
                <div className="upgrade-name">
                  {query.data.player.first_name ?? "Игрок"}
                  {query.data.player.username
                    ? ` @${query.data.player.username}`
                    : ""}
                </div>
                <div className="muted">TG {query.data.player.tg_id}</div>
              </div>
              <div className="chips">
                <span className="chip">
                  баланс {formatDats(query.data.player.balance)}
                </span>
                <span className="chip">
                  подозрение {query.data.player.suspicion_score} (
                  {query.data.player.suspicion_level})
                </span>
                {query.data.player.is_restricted && (
                  <span className="chip chip-danger">ограничен</span>
                )}
              </div>
            </div>

            <div className="stat-row">
              <div className="stat-card">
                <div className="stat-value">
                  {formatDats(query.data.player.total_earned)}
                </div>
                <div className="stat-label">Заработано</div>
              </div>
              <div className="stat-card">
                <div className="stat-value">
                  {formatDats(query.data.player.total_spent)}
                </div>
                <div className="stat-label">Потрачено</div>
              </div>
              <div className="stat-card">
                <div className="stat-value">{query.data.player.tap_count}</div>
                <div className="stat-label">Нажатий</div>
              </div>
            </div>

            {query.data.restriction && (
              <div className="banner banner-blocked">
                {query.data.restriction.restriction_type}:{" "}
                {query.data.restriction.reason} · до{" "}
                {formatDateTime(query.data.restriction.expires_at)}
                <div className="muted">
                  наложена {formatDateTime(query.data.restriction.created_at)}
                </div>
              </div>
            )}

            <div className="tabs">
              <button
                className={`tab-btn${tab === "adjust" ? " tab-btn-active" : ""}`}
                onClick={() => setTab("adjust")}
              >
                Корректировка
              </button>
              <button
                className={`tab-btn${tab === "restrict" ? " tab-btn-active" : ""}`}
                onClick={() => setTab("restrict")}
              >
                Ограничение
              </button>
              <button
                className={`tab-btn${tab === "reset" ? " tab-btn-active" : ""}`}
                onClick={() => setTab("reset")}
              >
                Сброс счёта
              </button>
            </div>

            {tab === "adjust" && <AdjustForm userId={userId} />}
            {tab === "restrict" && (
              <RestrictForm
                userId={userId}
                activeRestrictionId={
                  query.data.restriction && !query.data.restriction.lifted_at
                    ? query.data.restriction.id
                    : null
                }
              />
            )}
            {tab === "reset" && <ResetScoreForm userId={userId} />}

            <section className="card">
              <div className="card-title">Последние операции</div>
              {query.data.transactions.length === 0 ? (
                <div className="muted">Операций нет</div>
              ) : (
                <div className="list">
                  {query.data.transactions.map((tx) => (
                    <div className="row row-between tx-row" key={tx.id}>
                      <div>
                        <div>
                          {tx.operation_type} · {tx.source}
                        </div>
                        <div className="muted">
                          {formatDateTime(tx.created_at)} · баланс{" "}
                          {formatDats(tx.balance_before)} →{" "}
                          {formatDats(tx.balance_after)}
                        </div>
                      </div>
                      <span
                        className={`amount ${tx.amount >= 0 ? "amount-in" : "amount-out"}`}
                      >
                        {tx.amount >= 0 ? "+" : ""}
                        {formatDats(tx.amount)}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="card">
              <div className="card-title">События античита</div>
              {query.data.events.length === 0 ? (
                <div className="muted">Событий нет</div>
              ) : (
                <div className="list">
                  {query.data.events.map((event) => (
                    <div className="row row-between tx-row" key={event.id}>
                      <div>
                        <div>{event.event_type}</div>
                        <div className="muted">
                          {formatDateTime(event.created_at)} · уровень{" "}
                          {event.suspicion_level}
                        </div>
                      </div>
                      <span className="chip chip-warn">
                        {event.severity} +{event.score}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </div>
  );
}

/** Общий блок результата действия. */
function ActionStatus({ message, error }: { message: string | null; error: string | null }) {
  if (error) return <div className="error-text">{error}</div>;
  if (message) return <div className="success-text">{message}</div>;
  return null;
}

function toMessage(error: unknown): string {
  if (error instanceof AdminApiError) return error.message;
  return "Неизвестная ошибка";
}

function AdjustForm({ userId }: { userId: number }) {
  const mutation = useAdjustBalance(userId);
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [done, setDone] = useState<string | null>(null);
  // Ключ повтора живёт до успеха: ретрай после таймаута уходит с тем же
  // ключом, и сервер вернёт исходную операцию вместо двойного списания.
  const requestKeyRef = useRef<string | null>(null);

  const parsed = parseAmount(amount);
  const amountValid = parsed !== null && parsed !== 0;
  const reasonValid = validateReason(reason);
  const canSubmit = amountValid && reasonValid && !mutation.isPending;

  const editAmount = (value: string) => {
    requestKeyRef.current = null;
    setAmount(value);
  };
  const editReason = (value: string) => {
    requestKeyRef.current = null;
    setReason(value);
  };

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit || parsed === null) return;
    setDone(null);
    if (requestKeyRef.current === null) {
      requestKeyRef.current = newIdempotencyKey();
    }
    mutation.mutate(
      {
        amount: parsed,
        reason: reason.trim(),
        idempotencyKey: requestKeyRef.current,
      },
      {
        onSuccess: (result) => {
          requestKeyRef.current = null;
          setDone(
            `Готово: ${result.amount >= 0 ? "+" : ""}${formatDats(
              result.amount,
            )} → баланс ${formatDats(result.balance)} (транзакция #${result.transaction_id})`,
          );
          setAmount("");
          setReason("");
        },
      },
    );
  };

  return (
    <form className="card" onSubmit={submit}>
      <div className="card-title">Корректировка баланса</div>
      <label className="field">
        <span>Сумма (целые DATS, со знаком)</span>
        <input
          className="input"
          value={amount}
          onChange={(event) => editAmount(event.target.value)}
          placeholder="например: 100 или -500"
          inputMode="numeric"
        />
      </label>
      <label className="field">
        <span>Причина (минимум 5 символов)</span>
        <input
          className="input"
          value={reason}
          onChange={(event) => editReason(event.target.value)}
          placeholder="Компенсация за инцидент"
          maxLength={500}
        />
      </label>
      {reason.length > 0 && !reasonValid && (
        <div className="error-text">Причина слишком короткая (минимум 5 символов)</div>
      )}
      <button className="btn btn-accent" disabled={!canSubmit}>
        {mutation.isPending ? "Применяем…" : "Применить"}
      </button>
      <ActionStatus message={done} error={mutation.isError ? toMessage(mutation.error) : null} />
    </form>
  );
}

function RestrictForm({
  userId,
  activeRestrictionId,
}: {
  userId: number;
  activeRestrictionId: number | null;
}) {
  const restrict = useRestrict(userId);
  const lift = useLiftRestriction(userId);
  const [type, setType] = useState<RestrictionType>("READ_ONLY");
  const [reason, setReason] = useState("");
  const [expiresAt, setExpiresAt] = useState("");
  const [done, setDone] = useState<string | null>(null);

  const reasonValid = validateReason(reason);
  const canSubmit = reasonValid && !restrict.isPending;

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setDone(null);
    restrict.mutate(
      {
        restrictionType: type,
        reason: reason.trim(),
        expiresAt: expiresAt ? new Date(expiresAt).toISOString() : null,
      },
      {
        onSuccess: (result) => {
          setDone(
            `Ограничение ${result.restriction.restriction_type} наложено (#${result.restriction.id})`,
          );
          setReason("");
          setExpiresAt("");
        },
      },
    );
  };

  const doLift = () => {
    if (activeRestrictionId === null) return;
    setDone(null);
    lift.mutate(activeRestrictionId, {
      onSuccess: () => setDone("Ограничение снято"),
    });
  };

  return (
    <div className="card">
      <div className="card-title">Ограничения</div>

      {activeRestrictionId !== null && (
        <div className="row row-between">
          <span className="muted">Сейчас действует ограничение</span>
          <button
            className="btn btn-warn"
            disabled={lift.isPending}
            onClick={doLift}
          >
            {lift.isPending ? "Снимаем…" : "Снять ограничение"}
          </button>
        </div>
      )}

      <form className="stack" onSubmit={submit}>
        <label className="field">
          <span>Тип ограничения</span>
          <select
            className="input"
            value={type}
            onChange={(event) => setType(event.target.value as RestrictionType)}
          >
            <option value="TAP_LIMIT">TAP_LIMIT — ограничение нажатий</option>
            <option value="READ_ONLY">READ_ONLY — только просмотр</option>
            <option value="FULL_BAN">FULL_BAN — полный бан</option>
          </select>
        </label>
        <label className="field">
          <span>Причина (минимум 5 символов)</span>
          <input
            className="input"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="Накрутка тапов по подозрению"
            maxLength={500}
          />
        </label>
        {reason.length > 0 && !reasonValid && (
          <div className="error-text">
            Причина слишком короткая (минимум 5 символов)
          </div>
        )}
        <label className="field">
          <span>Срок действия (необязательно)</span>
          <input
            className="input"
            type="datetime-local"
            value={expiresAt}
            onChange={(event) => setExpiresAt(event.target.value)}
          />
        </label>
        <button className="btn btn-danger" disabled={!canSubmit}>
          {restrict.isPending ? "Накладываем…" : "Наложить ограничение"}
        </button>
        <ActionStatus
          message={done}
          error={restrict.isError ? toMessage(restrict.error) : null}
        />
        {lift.isError && <ActionStatus error={toMessage(lift.error)} message={null} />}
      </form>
    </div>
  );
}

function ResetScoreForm({ userId }: { userId: number }) {
  const mutation = useResetScore(userId);
  const [reason, setReason] = useState("");
  const [done, setDone] = useState<string | null>(null);

  const reasonValid = validateReason(reason);
  const canSubmit = reasonValid && !mutation.isPending;

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setDone(null);
    mutation.mutate(reason.trim(), {
      onSuccess: (result) => {
        setDone(
          `Счёт обнулён → ${result.suspicion_score} (${result.suspicion_level})`,
        );
        setReason("");
      },
    });
  };

  return (
    <form className="card" onSubmit={submit}>
      <div className="card-title">Сброс счёта античита</div>
      <p className="muted">
        Обнуляет suspicion_score игрока. Используйте после разбора ложных
        срабатываний.
      </p>
      <label className="field">
        <span>Причина (минимум 5 символов)</span>
        <input
          className="input"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          placeholder="Проверено, накрутки нет"
          maxLength={500}
        />
      </label>
      {reason.length > 0 && !reasonValid && (
        <div className="error-text">Причина слишком короткая (минимум 5 символов)</div>
      )}
      <button className="btn btn-warn" disabled={!canSubmit}>
        {mutation.isPending ? "Сбрасываем…" : "Сбросить счёт"}
      </button>
      <ActionStatus message={done} error={mutation.isError ? toMessage(mutation.error) : null} />
    </form>
  );
}
