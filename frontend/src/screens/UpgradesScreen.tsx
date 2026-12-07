/** Экран UPGRADES: каталог улучшений и покупки. */

import { formatDats } from "../lib/dats";
import { pushToast } from "../lib/toast";
import { useGameState, usePurchaseUpgrade, useUpgrades } from "../queries";

export function UpgradesScreen() {
  const query = useUpgrades();
  const game = useGameState();
  const purchase = usePurchaseUpgrade();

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

  const balance = game.data?.user.balance ?? 0;

  return (
    <div className="screen">
      <h1 className="screen-title">Улучшения</h1>
      <div className="muted">Баланс: {formatDats(balance)} DATS</div>

      {query.data.length === 0 && (
        <div className="empty">Каталог улучшений пуст</div>
      )}

      <div className="list">
        {query.data.map((upgrade) => (
          <section className="card upgrade-card" key={upgrade.code}>
            <div className="upgrade-head">
              <span className="upgrade-icon">{upgrade.icon}</span>
              <div className="upgrade-name">
                {upgrade.name}{" "}
                <span className="muted">
                  ур. {upgrade.level}/{upgrade.max_level}
                </span>
              </div>
            </div>
            <div className="muted">{upgrade.description}</div>
            <div className="row row-between">
              <div>
                {upgrade.is_maxed ? (
                  <span className="badge badge-done">Максимум</span>
                ) : (
                  <span className="muted">
                    Дальше: {formatDats(upgrade.next_cost ?? 0)} DATS
                  </span>
                )}
              </div>
              {!upgrade.is_maxed && (
                <button
                  className="btn btn-accent"
                  disabled={!upgrade.can_afford || purchase.isPending}
                  onClick={() =>
                    purchase.mutate(upgrade.code, {
                      onSuccess: (result) =>
                        pushToast(
                          `${result.name}: ур. ${result.level} (−${formatDats(result.cost)})`,
                          "success",
                        ),
                      onError: (error) => pushToast(error.message, "error"),
                    })
                  }
                >
                  {upgrade.can_afford ? "Купить" : "Не хватает средств"}
                </button>
              )}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
}
