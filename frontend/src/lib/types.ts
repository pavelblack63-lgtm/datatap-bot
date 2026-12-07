/** Типы ответов Backend API (см. docs/openapi.json). */

export interface UserProfile {
  id: number;
  tg_id: number;
  username: string | null;
  first_name: string | null;
  last_name: string | null;
  language_code: string | null;
  referral_code: string;
  balance: number;
  total_earned: number;
  total_spent: number;
  energy: number;
  max_energy: number;
  tap_power: number;
  passive_income_rate: number;
  suspicion_level: string;
  is_restricted: boolean;
  restricted_reason: string | null;
  tap_count: number;
  login_days: number;
  created_at: string;
}

export interface TokenPair {
  access_token: string;
  refresh_token: string;
  expires_in: number;
  refresh_expires_at: string;
}

export interface AuthOut {
  tokens: TokenPair;
  user: UserProfile;
  created: boolean;
}

export interface GameConfig {
  dats_scale: number;
  tap_batch_max: number;
  tap_max_per_second: number;
  tap_burst: number;
  tap_cooldown_ms: number;
  energy_restore_sec: number;
  passive_income_enabled: boolean;
  daily_reward_base: number;
  daily_reward_max_streak: number;
}

export interface DailyStatus {
  claimed_today: boolean;
  streak_day: number;
  next_streak_day: number;
  next_amount: number;
  last_reward_date: string | null;
}

export interface PassiveInfo {
  enabled: boolean;
  rate_per_minute: number;
  pending_income: number;
  pending_seconds: number;
}

export interface GameState {
  user: UserProfile;
  config: GameConfig;
  daily: DailyStatus;
  passive: PassiveInfo;
  play_blocked: boolean;
  block_reason: string | null;
}

export interface TapOut {
  batch_id: string;
  accepted_taps: number;
  requested_taps: number;
  reward: number;
  balance: number;
  energy: number;
  max_energy: number;
  tap_power: number;
  status: string;
  replayed: boolean;
  clamped: boolean;
  reject_reason: string | null;
  success: boolean;
}

export interface Upgrade {
  code: string;
  name: string;
  description: string;
  icon: string;
  level: number;
  next_level: number | null;
  next_cost: number | null;
  max_level: number;
  effect_type: string;
  effect_value: number;
  can_afford: boolean;
  is_maxed: boolean;
}

export interface UpgradePurchase {
  code: string;
  name: string;
  level: number;
  cost: number;
  balance: number;
  tap_power: number;
  max_energy: number;
  passive_income_rate: number;
  replayed: boolean;
}

export interface Task {
  code: string;
  title: string;
  description: string;
  icon: string;
  task_type: string;
  condition_type: string;
  progress: number;
  target: number;
  percent: number;
  completed: boolean;
  reward_amount: number;
  claims_count: number;
  max_claims: number;
  claimable: boolean;
  resets_daily: boolean;
}

export interface TaskClaim {
  task_code: string;
  reward: number;
  balance: number;
  claims_count: number;
  replayed: boolean;
}

export interface DailyClaim {
  amount: number;
  streak_day: number;
  balance: number;
  reward_date: string;
  replayed: boolean;
}

export interface ComboClaim {
  code: string;
  reward: number;
  balance: number;
  replayed: boolean;
}

export interface ReferralInfo {
  referral_code: string;
  referred_count: number;
  earned_total: number;
  bonus_fixed: number;
  bonus_percent: number;
}

export interface ReferralLink {
  linked: boolean;
  referrer_reward: number;
  replayed: boolean;
}

export interface SessionInfo {
  id: string;
  user_agent: string | null;
  ip_address: string | null;
  created_at: string;
  last_used_at: string;
  expires_at: string;
}

export interface MeOut {
  user: UserProfile;
  sessions: SessionInfo[];
}
