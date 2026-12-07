/** Хуки TanStack Query для Admin API (чтение + мутации действий). */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { adminRequest } from "./lib/api";
import type {
  AdminAdjustOut,
  AdminAuditOut,
  AdminDashboardOut,
  AdminEventOut,
  AdminMeOut,
  AdminPlayerDetailOut,
  AdminPlayerListOut,
  AdminResetScoreOut,
  AdminRestrictOut,
  PageOut,
} from "./lib/types";

export const adminKeys = {
  me: ["admin", "me"] as const,
  dashboard: ["admin", "dashboard"] as const,
  players: (search: string, limit: number, offset: number) =>
    ["admin", "players", search, limit, offset] as const,
  player: (id: number) => ["admin", "player", id] as const,
  events: (userId: number | null, severity: string, limit: number, offset: number) =>
    ["admin", "events", userId, severity, limit, offset] as const,
  audit: (limit: number, offset: number) => ["admin", "audit", limit, offset] as const,
};

export function useMe() {
  return useQuery({
    queryKey: adminKeys.me,
    queryFn: () => adminRequest<AdminMeOut>("/me"),
    retry: false,
    staleTime: 60_000,
  });
}

export function useDashboard() {
  return useQuery({
    queryKey: adminKeys.dashboard,
    queryFn: () => adminRequest<AdminDashboardOut>("/dashboard"),
    refetchInterval: 30_000,
  });
}

export function usePlayers(search: string, limit: number, offset: number) {
  return useQuery({
    queryKey: adminKeys.players(search, limit, offset),
    queryFn: () => {
      const params = new URLSearchParams();
      if (search) params.set("search", search);
      params.set("limit", String(limit));
      params.set("offset", String(offset));
      const qs = params.toString();
      return adminRequest<AdminPlayerListOut>(`/players?${qs}`);
    },
  });
}

export function usePlayerDetail(userId: number | null) {
  return useQuery({
    queryKey: adminKeys.player(userId ?? -1),
    queryFn: () => adminRequest<AdminPlayerDetailOut>(`/players/${userId}`),
    enabled: userId !== null,
  });
}

export function useEvents(
  userId: number | null,
  severity: string,
  limit: number,
  offset: number,
) {
  return useQuery({
    queryKey: adminKeys.events(userId, severity, limit, offset),
    queryFn: () => {
      const params = new URLSearchParams();
      if (userId !== null) params.set("user_id", String(userId));
      if (severity) params.set("severity", severity);
      params.set("limit", String(limit));
      params.set("offset", String(offset));
      return adminRequest<PageOut<AdminEventOut>>(`/events?${params.toString()}`);
    },
  });
}

export function useAudit(limit: number, offset: number) {
  return useQuery({
    queryKey: adminKeys.audit(limit, offset),
    queryFn: () =>
      adminRequest<PageOut<AdminAuditOut>>(`/audit?limit=${limit}&offset=${offset}`),
  });
}

function useInvalidatePlayer(userId: number) {
  const client = useQueryClient();
  return async () => {
    await Promise.all([
      client.invalidateQueries({ queryKey: adminKeys.player(userId) }),
      client.invalidateQueries({ queryKey: ["admin", "players"] }),
      client.invalidateQueries({ queryKey: adminKeys.dashboard }),
      client.invalidateQueries({ queryKey: adminKeys.audit(30, 0) }),
    ]);
  };
}

export interface AdjustInput {
  amount: number;
  reason: string;
  /** Ключ повтора: ретрай того же действия не приведёт к двойному списанию. */
  idempotencyKey?: string;
}

export function useAdjustBalance(userId: number) {
  const invalidate = useInvalidatePlayer(userId);
  return useMutation({
    mutationFn: (input: AdjustInput) =>
      adminRequest<AdminAdjustOut>(`/players/${userId}/adjust`, {
        method: "POST",
        body: input,
      }),
    onSuccess: invalidate,
  });
}

export interface RestrictInput {
  restrictionType: "TAP_LIMIT" | "READ_ONLY" | "FULL_BAN";
  reason: string;
  expiresAt?: string | null;
}

export function useRestrict(userId: number) {
  const invalidate = useInvalidatePlayer(userId);
  return useMutation({
    mutationFn: (input: RestrictInput) =>
      adminRequest<AdminRestrictOut>(`/players/${userId}/restrict`, {
        method: "POST",
        body: input,
      }),
    onSuccess: invalidate,
  });
}

export function useLiftRestriction(userId: number) {
  const invalidate = useInvalidatePlayer(userId);
  return useMutation({
    mutationFn: (restrictionId: number) =>
      adminRequest<AdminRestrictOut>(`/restrictions/${restrictionId}/lift`, {
        method: "POST",
      }),
    onSuccess: invalidate,
  });
}

export function useResetScore(userId: number) {
  const invalidate = useInvalidatePlayer(userId);
  return useMutation({
    mutationFn: (reason: string) =>
      adminRequest<AdminResetScoreOut>(`/players/${userId}/reset-score`, {
        method: "POST",
        body: { reason },
      }),
    onSuccess: invalidate,
  });
}
