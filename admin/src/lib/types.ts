/** Типы Admin API (зеркало docs/openapi.json, схемы Admin*). */

export interface AdminMeOut {
  tg_id: number;
  username: string | null;
  first_name: string | null;
  /** telegram — по initData, token — по ADMIN_TOKEN. */
  via: string;
}

export interface AdminDashboardOut {
  players_total: number;
  players_active_day: number;
  players_active_week: number;
  players_new_day: number;
  players_new_week: number;
  balance_total: number;
  earned_total: number;
  spent_total: number;
  turnover_day_credits: number;
  turnover_day_debits: number;
  turnover_day_ops: number;
  events_day: number;
  events_day_high: number;
  restricted_now: number;
  suspicion_by_level: Record<string, number>;
}

export interface AdminPlayerOut {
  id: number;
  tg_id: number;
  username: string | null;
  first_name: string | null;
  balance: number;
  total_earned: number;
  total_spent: number;
  suspicion_score: number;
  suspicion_level: string;
  is_restricted: boolean;
  restricted_reason: string | null;
  tap_count: number;
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
  last_tap_at: string | null;
}

export interface AdminPlayerListOut {
  items: AdminPlayerOut[];
  total: number;
  limit: number;
  offset: number;
}

export interface AdminRestrictionOut {
  id: number;
  user_id: number;
  restriction_type: string;
  reason: string;
  expires_at: string | null;
  created_by: number | null;
  created_at: string;
  lifted_at: string | null;
  lifted_by: number | null;
}

export interface AdminTransactionOut {
  id: number;
  operation_type: string;
  amount: number;
  balance_before: number;
  balance_after: number;
  source: string;
  reference_id: string | null;
  created_at: string;
}

export interface AdminEventOut {
  id: number;
  user_id: number | null;
  tg_id: number | null;
  event_type: string;
  severity: string;
  score: number;
  total_score: number;
  suspicion_level: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface AdminPlayerDetailOut {
  player: AdminPlayerOut;
  restriction: AdminRestrictionOut | null;
  transactions: AdminTransactionOut[];
  events: AdminEventOut[];
}

export interface AdminAdjustOut {
  transaction_id: number;
  amount: number;
  balance: number;
  audit_id: number;
  replayed: boolean;
}

export interface AdminRestrictOut {
  restriction: AdminRestrictionOut;
  audit_id: number;
}

export interface AdminResetScoreOut {
  suspicion_score: number;
  suspicion_level: string;
  audit_id: number;
}

export interface AdminAuditOut {
  id: number;
  admin_tg_id: number;
  action: string;
  target_type: string | null;
  target_id: string | null;
  reason: string | null;
  transaction_id: number | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface PageOut<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export type RestrictionType = "TAP_LIMIT" | "READ_ONLY" | "FULL_BAN";
