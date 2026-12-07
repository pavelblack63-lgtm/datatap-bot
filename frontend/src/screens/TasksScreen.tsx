/** Экран TASKS: задания с прогрессом и получением наград. */

import { formatDats } from "../lib/dats";
import { pushToast } from "../lib/toast";
import { useClaimTask, useTasks } from "../queries";

export function TasksScreen() {
  const query = useTasks();
  const claim = useClaimTask();

  if (query.isPending) {
    return (
      <div className="screen">
        <div className="skeleton-block" />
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

  return (
    <div className="screen">
      <h1 className="screen-title">Задания</h1>
      {query.data.length === 0 && <div className="empty">Заданий пока нет</div>}

      <div className="list">
        {query.data.map((task) => (
          <section className="card" key={task.code}>
            <div className="row row-between">
              <div className="upgrade-name">
                {task.icon} {task.title}
              </div>
              <span className="muted">+{formatDats(task.reward_amount)}</span>
            </div>
            <div className="muted">{task.description}</div>

            <div className="progress-track">
              <div
                className="progress-fill"
                style={{ width: `${Math.min(100, task.percent)}%` }}
              />
            </div>
            <div className="row row-between">
              <span className="muted">
                {task.progress}/{task.target}
                {task.max_claims > 1 &&
                  ` · получено ${task.claims_count}/${task.max_claims}`}
                {task.resets_daily && " · ежедневное"}
              </span>
              {task.claimable ? (
                <button
                  className="btn btn-accent"
                  disabled={claim.isPending}
                  onClick={() =>
                    claim.mutate(task.code, {
                      onSuccess: (result) =>
                        pushToast(
                          `Награда +${formatDats(result.reward)}`,
                          "success",
                        ),
                      onError: (error) => pushToast(error.message, "error"),
                    })
                  }
                >
                  Забрать
                </button>
              ) : (
                <span className={`badge${task.completed ? " badge-done" : ""}`}>
                  {task.completed ? "Выполнено" : "В процессе"}
                </span>
              )}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
}
