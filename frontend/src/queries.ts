/** Хуки TanStack Query: чтение и мутации игровых данных. */

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryResult,
} from "@tanstack/react-query";
import { apiRequest } from "./lib/api";
import type {
  ComboClaim,
  DailyClaim,
  DailyStatus,
  GameState,
  MeOut,
  ReferralInfo,
  ReferralLink,
  Task,
  TaskClaim,
  Upgrade,
  UpgradePurchase,
} from "./lib/types";

export const queryKeys = {
  game: ["game", "state"] as const,
  upgrades: ["upgrades"] as const,
  tasks: ["tasks"] as const,
  referral: ["referral"] as const,
  me: ["me"] as const,
  daily: ["daily"] as const,
};

export function useGameState(): UseQueryResult<GameState> {
  return useQuery({
    queryKey: queryKeys.game,
    queryFn: () => apiRequest<GameState>("/game/state"),
    staleTime: 10_000,
    refetchInterval: 30_000,
  });
}

export function useUpgrades(): UseQueryResult<Upgrade[]> {
  return useQuery({
    queryKey: queryKeys.upgrades,
    queryFn: () => apiRequest<Upgrade[]>("/upgrades"),
  });
}

export function useTasks(): UseQueryResult<Task[]> {
  return useQuery({
    queryKey: queryKeys.tasks,
    queryFn: () => apiRequest<Task[]>("/tasks"),
  });
}

export function useReferral(): UseQueryResult<ReferralInfo> {
  return useQuery({
    queryKey: queryKeys.referral,
    queryFn: () => apiRequest<ReferralInfo>("/referral"),
  });
}

export function useMe(): UseQueryResult<MeOut> {
  return useQuery({
    queryKey: queryKeys.me,
    queryFn: () => apiRequest<MeOut>("/auth/me"),
  });
}

export function useDailyStatus(): UseQueryResult<DailyStatus> {
  return useQuery({
    queryKey: queryKeys.daily,
    queryFn: () => apiRequest<DailyStatus>("/daily"),
  });
}

function useInvalidate(...keys: readonly (readonly unknown[])[]) {
  const client = useQueryClient();
  return async () => {
    await Promise.all(
      keys.map((key) => client.invalidateQueries({ queryKey: key })),
    );
  };
}

export function usePurchaseUpgrade() {
  const invalidate = useInvalidate(queryKeys.upgrades, queryKeys.game);
  return useMutation({
    mutationFn: (code: string) =>
      apiRequest<UpgradePurchase>(`/upgrades/${code}/purchase`, {
        method: "POST",
      }),
    onSuccess: invalidate,
  });
}

export function useClaimTask() {
  const invalidate = useInvalidate(queryKeys.tasks, queryKeys.game);
  return useMutation({
    mutationFn: (code: string) =>
      apiRequest<TaskClaim>(`/tasks/${code}/claim`, { method: "POST" }),
    onSuccess: invalidate,
  });
}

export function useClaimDaily() {
  const invalidate = useInvalidate(queryKeys.daily, queryKeys.game);
  return useMutation({
    mutationFn: () => apiRequest<DailyClaim>("/daily/claim", { method: "POST" }),
    onSuccess: invalidate,
  });
}

export function useClaimCombo() {
  const invalidate = useInvalidate(queryKeys.game);
  return useMutation({
    mutationFn: (code: string) =>
      apiRequest<ComboClaim>("/combo/claim", {
        method: "POST",
        body: { code },
      }),
    onSuccess: invalidate,
  });
}

export function useLinkReferral() {
  const invalidate = useInvalidate(queryKeys.referral, queryKeys.game);
  return useMutation({
    mutationFn: (code: string) =>
      apiRequest<ReferralLink>("/referral/link", {
        method: "POST",
        body: { code },
      }),
    onSuccess: invalidate,
  });
}
