/** Экран PROFILE: профиль, статистика, активные сессии, выход. */

import { formatDats } from "../lib/dats";
import { pushToast } from "../lib/toast";
import { useAuth } from "../stores/auth";
import { useMe } from "../queries";

export function ProfileScreen() {
  const query = useMe();
  const logout = useAuth((state) => state.logout);

  if (query.isPending) {
    return (
      <div className="screen">
        <div className="skeleton-block" />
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

  const { user, sessions } = query.data;

  return (
    <div className="screen">
      <h1 className="screen-title">Профиль</h1>

      <section className="card">
        <div className="profile-head">
          <div className="avatar">{(user.first_name ?? "U").slice(0, 1)}</div>
          <div>
            <div className="upgrade-name">
              {user.first_name ?? "Игрок"}
              {user.username ? ` @${user.username}` : ""}
            </div>
            <div className="muted">TG ID: {user.tg_id}</div>
          </div>
        </div>

        {user.is_restricted && (
          <div className="banner banner-blocked">
            Ограничение: {user.restricted_reason ?? "подозрительная активность"}
          </div>
        )}

        <div className="stat-row">
          <div className="stat-card">
            <div className="stat-value">{formatDats(user.balance)}</div>
            <div className="stat-label">Баланс</div>
          </div>
          <div className="stat-card">
            <div className="stat-value">{user.tap_count}</div>
            <div className="stat-label">Нажатий</div>
          </div>
          <div className="stat-card">
            <div className="stat-value">{user.login_days}</div>
            <div className="stat-label">Дней в игре</div>
          </div>
        </div>

        <div className="row row-between">
          <span className="muted">Заработано: {formatDats(user.total_earned)}</span>
          <span className="muted">Потрачено: {formatDats(user.total_spent)}</span>
        </div>
        <div className="row row-between">
          <span className="muted">Реферальный код: {user.referral_code}</span>
          <span className="muted">Античит: {user.suspicion_level}</span>
        </div>
      </section>

      <section className="card">
        <div className="card-title">Активные сессии ({sessions.length})</div>
        <div className="list">
          {sessions.map((session) => (
            <div className="session-row" key={session.id}>
              <div>
                <div>{session.user_agent ?? "Неизвестное устройство"}</div>
                <div className="muted">
                  {session.ip_address ?? "—"} · вход{" "}
                  {new Date(session.created_at).toLocaleString("ru-RU")}
                </div>
              </div>
            </div>
          ))}
        </div>
      </section>

      <button
        className="btn btn-danger"
        onClick={() =>
          void logout().then(() => pushToast("Вы вышли из аккаунта", "info"))
        }
      >
        Выйти
      </button>
    </div>
  );
}
