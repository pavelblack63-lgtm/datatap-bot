/** Страница «Аудит»: журнал действий администраторов. */

import { useState } from "react";
import { formatDateTime } from "../lib/format";
import { useAudit } from "../queries";

const PAGE_SIZE = 30;

export function AuditPage() {
  const [offset, setOffset] = useState(0);
  const query = useAudit(PAGE_SIZE, offset);

  return (
    <div className="stack">
      <h1>Журнал аудита</h1>
      <div className="muted">
        Каждое действие администратора: кто, что, кому и зачем (причина
        обязательна).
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
          <div className="muted">Записей: {query.data.total}</div>
          <div className="list">
            {query.data.items.map((entry) => (
              <div className="card" key={entry.id}>
                <div className="row row-between">
                  <div className="upgrade-name">{entry.action}</div>
                  <span className="muted">
                    {formatDateTime(entry.created_at)}
                  </span>
                </div>
                <div className="muted">
                  админ TG {entry.admin_tg_id}
                  {entry.target_type && ` · ${entry.target_type} #${entry.target_id}`}
                  {entry.transaction_id !== null &&
                    ` · транзакция #${entry.transaction_id}`}
                </div>
                {entry.reason && <div>Причина: {entry.reason}</div>}
                {Object.keys(entry.metadata).length > 0 && (
                  <pre className="meta">
                    {JSON.stringify(entry.metadata, null, 2)}
                  </pre>
                )}
              </div>
            ))}
            {query.data.items.length === 0 && (
              <div className="empty">Записей пока нет</div>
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
