/** Страница «Игроки»: поиск, список, карточка с действиями. */

import { useState } from "react";
import { formatDats, formatDateTime } from "../lib/format";
import { usePlayers } from "../queries";
import { PlayerDetail } from "./PlayerDetail";

const PAGE_SIZE = 20;

export function PlayersPage() {
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [selectedId, setSelectedId] = useState<number | null>(null);

  const query = usePlayers(search, PAGE_SIZE, offset);

  const submitSearch = (event: React.FormEvent) => {
    event.preventDefault();
    setOffset(0);
    setSearch(searchInput.trim());
  };

  return (
    <div className="stack">
      <h1>Игроки</h1>

      <form className="row" onSubmit={submitSearch}>
        <input
          className="input grow"
          value={searchInput}
          onChange={(event) => setSearchInput(event.target.value)}
          placeholder="tg_id, username или имя"
          maxLength={64}
        />
        <button className="btn">Найти</button>
        {search && (
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => {
              setSearchInput("");
              setSearch("");
              setOffset(0);
            }}
          >
            Сбросить
          </button>
        )}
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
          <div className="muted">
            Найдено: {query.data.total}
          </div>
          <div className="list">
            {query.data.items.map((player) => (
              <button
                key={player.id}
                className="row row-between player-row"
                onClick={() => setSelectedId(player.id)}
              >
                <div>
                  <div className="upgrade-name">
                    {player.first_name ?? "Игрок"}
                    {player.username ? ` @${player.username}` : ""}
                  </div>
                  <div className="muted">
                    TG {player.tg_id} · нажатий {player.tap_count} ·{" "}
                    {formatDateTime(player.created_at)}
                  </div>
                </div>
                <div className="row">
                  {player.is_restricted && (
                    <span className="chip chip-danger">ограничен</span>
                  )}
                  {player.suspicion_level !== "none" && (
                    <span className="chip chip-warn">{player.suspicion_level}</span>
                  )}
                  <span className="balance-cell">
                    {formatDats(player.balance)}
                  </span>
                </div>
              </button>
            ))}
            {query.data.items.length === 0 && (
              <div className="empty">Игроки не найдены</div>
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

      {selectedId !== null && (
        <PlayerDetail userId={selectedId} onClose={() => setSelectedId(null)} />
      )}
    </div>
  );
}
