/** Форматирование и валидация для админ-панели.

Деньги — целые минимальные единицы DATS (DATS_SCALE=100), без float.
Причина админ-действия обязательна: минимум 5 символов (правило API).
 */

export const DATS_SCALE = 100;
export const MIN_REASON_LENGTH = 5;

export function formatDats(amount: number): string {
  const sign = amount < 0 ? "-" : "";
  const value = Math.abs(Math.trunc(amount));
  return `${sign}${Math.floor(value / DATS_SCALE)}.${String(
    value % DATS_SCALE,
  ).padStart(2, "0")}`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Причина валидна: не пустая и ≥5 символов после trim. */
export function validateReason(reason: string): boolean {
  return reason.trim().length >= MIN_REASON_LENGTH;
}

/** Целое число DATS со знаком (для корректировки баланса). */
export function parseAmount(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^-?\d+$/.test(trimmed)) return null;
  const value = Number(trimmed);
  if (!Number.isSafeInteger(value)) return null;
  return value;
}
