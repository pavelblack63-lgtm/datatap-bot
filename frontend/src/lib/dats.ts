/** Форматирование сумм DATS для человека.

Деньги в проекте хранятся в целых минимальных единицах (DATS_SCALE=100),
поэтому строка строится целочисленной арифметикой — без float.
Зеркало `app/core/dats.py::format_dats`.
 */

export const DATS_SCALE = 100;

export function formatDats(amount: number): string {
  const sign = amount < 0 ? "-" : "";
  const value = Math.abs(Math.trunc(amount));
  return `${sign}${Math.floor(value / DATS_SCALE)}.${String(
    value % DATS_SCALE,
  ).padStart(2, "0")}`;
}
