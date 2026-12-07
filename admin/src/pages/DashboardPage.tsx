/** Дашборд: ключевые метрики экономики и активности. */

import { formatDats, formatDateTime } from "../lib/format";
import { useDashboard } from "../queries";

function Card({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="metric">
      <div className="metric-value">{value}</div>
      <div className="metric-label">{label}</div>
      {hint && <div className="muted small">{hint}</div>}
    </div>
  );
}

export function DashboardPage() {
  const query = useDashboard();

  if (query.isPending) {
    return (
      <div className="grid">
        {Array.from({ length: 8 }, (_, i) => (
          <div className="skeleton-block" key={i} />
        ))}
      </div>
    );
  }
  if (query.isError) {
    return (
      <div className="error-box">
        <p>{query.error.message}</p>
        <button className="btn" onClick={() => query.refetch()}>
          Повторить
        </button>
      </div>
    );
  }

  const d = query.data;
  const suspicion = Object.entries(d.suspicion_by_level);

  return (
    <div className="stack">
      <h1>Дашборд</h1>
      <div className="grid">
        <Card label="Игроков всего" value={String(d.players_total)} />
        <Card
          label="Активные за сутки"
          value={String(d.players_active_day)}
          hint={`за неделю: ${d.players_active_week}`}
        />
        <Card
          label="Новые за сутки"
          value={String(d.players_new_day)}
          hint={`за неделю: ${d.players_new_week}`}
        />
        <Card label="Сейчас с ограничениями" value={String(d.restricted_now)} />
        <Card label="Совокупный баланс" value={`${formatDats(d.balance_total)} DATS`} />
        <Card label="Заработано всего" value={`${formatDats(d.earned_total)} DATS`} />
        <Card label="Потрачено всего" value={`${formatDats(d.spent_total)} DATS`} />
        <Card
          label="Оборот за сутки"
          value={`${formatDats(d.turnover_day_credits)} / ${formatDats(
            d.turnover_day_debits,
          )}`}
          hint={`${d.turnover_day_ops} операций · кредит/дебет`}
        />
        <Card
          label="События античита за сутки"
          value={String(d.events_day)}
          hint={`высокой важности: ${d.events_day_high}`}
        />
      </div>

      <section className="card">
        <div className="card-title">Подозрения (справочно)</div>
        {suspicion.length === 0 ? (
          <div className="muted">Нет игроков с ненулевым уровнем</div>
        ) : (
          <div className="chips">
            {suspicion.map(([level, count]) => (
              <span className="chip" key={level}>
                {level}: {count}
              </span>
            ))}
          </div>
        )}
      </section>

      <div className="muted small">
        Данные обновляются каждые 30 секунд · время сервера UTC,{" "}
        {formatDateTime(new Date().toISOString())}
      </div>
    </div>
  );
}
