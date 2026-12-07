/** Страница «События»: журнал античита с фильтрами. */

import { useState } from "react";
import { formatDateTime } from "../lib/format";
import { useEvents } from "../queries";

const PAGE_SIZE = 30;
const SEVERITIES = ["", "info", "low", "medium", "high", "critical"];

export function EventsPage() {
  const [userIdInput, setUserIdInput] = useState("");
  const [userId, setUserId] = useState<number | null>(null);
  const [severity, setSeverity] = useState("");
  const [offset, setOffset] = useState(0);

  const query = useEvents(userId, severity, PAGE_SIZE, offset);

  const applyUserFilter = (event: React.FormEvent) => {
    event.preventDefault();
    setOffset(0);
    const parsed = userIdInput.trim();
    setUserId(parsed && /^\d+$/.test(parsed) ? Number(parsed) : null);
  };

  return (
    <div className="stack">
      <h1>События античита</h1>

      <form className="row" onSubmit={applyUserFilter}>
        <input
          className="input grow"
          value={userIdInput}
          onChange={(event) => setUserIdInput(event.target.value)}
          placeholder="ID игрока"
          inputMode="numeric"
        />
        <select
          className="input"
          value={severity}
          onChange={(event) => {
            setSeverity(event.target.value);
            setOffset(0);
          }}
        >
          {SEVERITIES.map((value) => (
            <option key={value} value={value}>
              {value === "" ? "Все важности" : value}
            </option>
          ))}
        </select>
        <button className="btn">Применить</button>
      </form>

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
          <div className="muted">Событий: {query.data.total}</div>
          <div className="list">
            {query.data.items.map((event) => (
              <div className="card event-card" key={event.id}>
                <div className="row row-between">
                  <div className="upgrade-name">{event.event_type}</div>
                  <span className={`chip ${severityClass(event.severity)}`}>
                    {event.severity} +{event.score}
                  </span>
                </div>
                <div className="muted">
                  {formatDateTime(event.created_at)}
                  {event.tg_id !== null && ` · TG ${event.tg_id}`}
                  {event.user_id !== null && ` · игрок #${event.user_id}`} · суммарный
                  счёт {event.total_score} · уровень {event.suspicion_level}
                </div>
                {Object.keys(event.metadata).length > 0 && (
                  <pre className="meta">
                    {JSON.stringify(event.metadata, null, 2)}
                  </pre>
                )}
              </div>
            ))}
            {query.data.items.length === 0 && (
              <div className="empty">Событий не найдено</div>
            )}
          </div>

          <div className="row row-between">
            <button
              className="btn"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            >
              ← Назад
            </button>
            <span className="muted">
              {offset + 1}–{Math.min(offset + PAGE_SIZE, query.data.total)} из{" "}
              {query.data.total}
            </span>
            <button
              className="btn"
              disabled={offset + PAGE_SIZE >= query.data.total}
              onClick={() => setOffset(offset + PAGE_SIZE)}
            >
              Вперёд →
            </button>
          </div>
        </>
      )}
    </div>
  );
}

function severityClass(severity: string): string {
  if (severity === "critical" || severity === "high") return "chip-danger";
  if (severity === "medium") return "chip-warn";
  return "";
}
