/** Client of the live-lane reads (GET /v1/x/bf/live/*); query parameters are exactly the names below (drift-guarded by the tests). */
import { useQuery } from '@tanstack/react-query';
import { ApiError } from '../../../api/client';
import { extRequest } from '../../../api/extHttp';
import { extGet } from '../../ext/a/api';
import type {
  AdminUserMutationData,
  AdminUsersListData,
  AllAMarketPulseData,
  AutonomyOverviewData,
  EvolutionDiagnosisData,
  LiveQuotesBatchData,
  LiveScreenerData,
  LiveScreenerParams,
  LlmScreenerData,
  QuantContagionRadarData,
  Resp,
  SealClockData,
  SealFactsData,
  SiteMeData,
  StockDeepDiveData,
} from './types';

const livePost = <T,>(path: string, body?: unknown): Promise<Resp<T>> =>
  extRequest<T>('POST', path, { body: body ?? {}, requireData: false }) as unknown as Promise<Resp<T>>;
const liveDelete = <T,>(path: string): Promise<Resp<T>> =>
  extRequest<T>('DELETE', path, { requireData: false }) as unknown as Promise<Resp<T>>;

export const REQUEST_FIELDS = { sealClock: ['session_date', 'bucket_minutes'], sealFacts: ['instrument_id', 'session_date'] } as const;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

/** A session date only when it looks like one; anything else means "the latest session". */
export const sessionParam = (s: string | null | undefined): string | null => (s && DATE.test(s) ? s : null);

export const liveOps = {
  sealClock: (sessionDate: string | null, releaseId: string | null, signal?: AbortSignal) =>
    extGet<SealClockData>('/v1/x/bf/live/seal-clock', { session_date: sessionDate, release_id: releaseId }, signal),
  sealFacts: (instrumentId: string, sessionDate: string | null, releaseId: string | null, signal?: AbortSignal) =>
    extGet<SealFactsData>('/v1/x/bf/live/seal-facts', { instrument_id: instrumentId, session_date: sessionDate, release_id: releaseId }, signal),
  screener: (params: LiveScreenerParams = {}, signal?: AbortSignal) =>
    extGet<LiveScreenerData>(
      '/v1/x/bf/live/screener',
      {
        track: params.track,
        preset: params.preset,
        sector: params.sector || undefined,
        q: params.q || undefined,
        exclude_st: params.exclude_st === undefined ? undefined : String(params.exclude_st),
        sort_by: params.sort_by,
        sort_dir: params.sort_dir,
        limit: params.limit,
      },
      signal,
    ),
  quotesBatch: (instrumentIds: string[], signal?: AbortSignal) =>
    extGet<LiveQuotesBatchData>('/v1/x/bf/live/quotes', { ids: instrumentIds.slice(0, 120).join(',') }, signal),
  autonomy: (signal?: AbortSignal) =>
    extGet<AutonomyOverviewData>('/v1/x/bf/live/autonomy', {}, signal),
  marketPulse: (signal?: AbortSignal) =>
    extGet<AllAMarketPulseData>('/v1/x/bf/live/market-pulse', {}, signal),
  quantRadar: (signal?: AbortSignal) =>
    extGet<QuantContagionRadarData>('/v1/x/bf/live/quant-radar', {}, signal),
  stockDeepDive: (instrumentId: string, signal?: AbortSignal) =>
    extGet<StockDeepDiveData>(`/v1/x/bf/live/stock-deep-dive/${encodeURIComponent(instrumentId)}`, {}, signal),
  evolutionDiagnosis: (signal?: AbortSignal) =>
    extGet<EvolutionDiagnosisData>('/v1/x/bf/live/evolution-diagnosis', {}, signal),
  runEvolutionDiagnosis: () =>
    livePost<EvolutionDiagnosisData>('/v1/x/bf/live/evolution-diagnosis/run'),
  llmScreener: (signal?: AbortSignal) =>
    extGet<LlmScreenerData>('/v1/x/bf/live/llm-screener', {}, signal),
  runLlmScreener: (topN = 10, model?: string) => {
    const qs = new URLSearchParams({ top_n: String(topN) });
    if (model) qs.set('model', model);
    return livePost<LlmScreenerData>(`/v1/x/bf/live/llm-screener/run?${qs.toString()}`);
  },
  refreshQuotes: (fullA = false) =>
    livePost<{ refreshed: boolean; indices_count: number; quotes_count: number; full_a_refresh_started?: boolean }>(
      `/v1/x/bf/live/refresh-quotes${fullA ? '?full_a=true' : ''}`,
    ),
  healNow: () =>
    livePost<{ overall_status: string; actions_taken?: string[] }>('/v1/x/bf/live/patrol/heal-now'),
  syncSmartAlerts: () =>
    livePost<{ rules_initialized: number; smart_alerts_raised: number; news_intents_raised: number }>('/v1/x/bf/live/alerts/sync-smart'),
  resolveAlerts: (body: { alert_ids?: string[]; resolve_all_open?: boolean }) =>
    livePost<{ resolved_count: number }>('/v1/x/bf/live/alerts/resolve', body),
  authMe: (signal?: AbortSignal) =>
    extGet<SiteMeData>('/v1/x/bf/live/auth/me', {}, signal),
  changeOwnPassword: (current_password: string, new_password: string) =>
    livePost<AdminUserMutationData>('/v1/x/bf/live/auth/change-password', { current_password, new_password }),
  adminListUsers: (signal?: AbortSignal) =>
    extGet<AdminUsersListData>('/v1/x/bf/live/admin/users', {}, signal),
  adminCreateUser: (body: { username: string; display_name?: string; role: 'admin' | 'member'; password?: string; generate_password: boolean }) =>
    livePost<AdminUserMutationData>('/v1/x/bf/live/admin/users', body),
  adminResetPassword: (username: string, body: { new_password?: string; generate_password: boolean }) =>
    livePost<AdminUserMutationData>(`/v1/x/bf/live/admin/users/${encodeURIComponent(username)}/reset-password`, body),
  adminSetUserStatus: (username: string, enabled: boolean) =>
    livePost<AdminUserMutationData>(`/v1/x/bf/live/admin/users/${encodeURIComponent(username)}/status`, { enabled }),
  adminDeleteUser: (username: string) =>
    liveDelete<AdminUserMutationData>(`/v1/x/bf/live/admin/users/${encodeURIComponent(username)}`),
};

/** A client error (404 = no facts for the session) is an answer, not a failure: no retry. Server / network errors get one retry. */
const noRetryOn404 = (n: number, e: unknown) => !(e instanceof ApiError && e.status >= 400 && e.status < 500) && n < 1;

/** ``releaseId`` pins the read to that release's session and decision cutoff (nothing recorded later is shown). */
export function useSealClock(sessionDate: string | null | undefined, releaseId: string | null = null) {
  const d = sessionParam(sessionDate);
  return useQuery<Resp<SealClockData>>({ queryKey: ['bf-live', 'seal-clock', d, releaseId], queryFn: ({ signal }) => liveOps.sealClock(d, releaseId, signal), staleTime: 60_000, retry: noRetryOn404 });
}

export function useSealFacts(instrumentId: string | undefined, sessionDate?: string | null, releaseId: string | null = null) {
  const d = sessionParam(sessionDate);
  return useQuery<Resp<SealFactsData>>({
    queryKey: ['bf-live', 'seal-facts', instrumentId, d, releaseId], queryFn: ({ signal }) => liveOps.sealFacts(instrumentId as string, d, releaseId, signal),
    enabled: !!instrumentId, staleTime: 60_000, retry: noRetryOn404,
  });
}

export function useLiveScreener(params: LiveScreenerParams, autoRefresh = true) {
  return useQuery<Resp<LiveScreenerData>>({
    queryKey: ['bf-live', 'screener', params],
    queryFn: ({ signal }) => liveOps.screener(params, signal),
    staleTime: 10_000,
    refetchInterval: autoRefresh ? 15_000 : false,
    refetchIntervalInBackground: false,
    placeholderData: (prev) => prev,
    retry: noRetryOn404,
  });
}

export function useLiveQuotesBatch(instrumentIds: string[], enabled = true) {
  const keyIds = [...new Set(instrumentIds.filter(Boolean))].slice(0, 120).join(',');
  return useQuery<Resp<LiveQuotesBatchData>>({
    queryKey: ['bf-live', 'quotes', keyIds],
    queryFn: ({ signal }) => liveOps.quotesBatch(keyIds.split(','), signal),
    enabled: enabled && keyIds.length > 0,
    staleTime: 10_000,
    refetchInterval: 20_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
}

export function useAutonomyOverview() {
  return useQuery<Resp<AutonomyOverviewData>>({
    queryKey: ['bf-live', 'autonomy'],
    queryFn: ({ signal }) => liveOps.autonomy(signal),
    staleTime: 15_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    retry: noRetryOn404,
  });
}

export function useFullAMarketPulse(autoRefresh = true) {
  return useQuery<Resp<AllAMarketPulseData>>({
    queryKey: ['bf-live', 'market-pulse'],
    queryFn: ({ signal }) => liveOps.marketPulse(signal),
    staleTime: 15_000,
    refetchInterval: autoRefresh ? 30_000 : false,
    refetchIntervalInBackground: false,
    placeholderData: (prev) => prev,
    retry: false,
  });
}

export function useQuantContagionRadar() {
  return useQuery<Resp<QuantContagionRadarData>>({
    queryKey: ['bf-live', 'quant-radar'],
    queryFn: ({ signal }) => liveOps.quantRadar(signal),
    staleTime: 60_000,
    refetchInterval: 120_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
}

export function useStockDeepDive(instrumentId: string | undefined) {
  return useQuery<Resp<StockDeepDiveData>>({
    queryKey: ['bf-live', 'stock-deep-dive', instrumentId],
    queryFn: ({ signal }) => liveOps.stockDeepDive(instrumentId as string, signal),
    enabled: !!instrumentId,
    staleTime: 10_000,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    retry: noRetryOn404,
  });
}

export function useEvolutionDiagnosis() {
  return useQuery<Resp<EvolutionDiagnosisData>>({
    queryKey: ['bf-live', 'evolution-diagnosis'],
    queryFn: ({ signal }) => liveOps.evolutionDiagnosis(signal),
    staleTime: 60_000,
    retry: false,
  });
}

export function useLlmScreener() {
  return useQuery<Resp<LlmScreenerData>>({
    queryKey: ['bf-live', 'llm-screener'],
    queryFn: ({ signal }) => liveOps.llmScreener(signal),
    staleTime: 60_000,
    retry: false,
  });
}

export function useAuthMe() {
  return useQuery<Resp<SiteMeData>>({
    queryKey: ['bf-live', 'auth-me'],
    queryFn: ({ signal }) => liveOps.authMe(signal),
    staleTime: 60_000,
    retry: false,
  });
}

export function useAdminUsers(enabled: boolean) {
  return useQuery<Resp<AdminUsersListData>>({
    queryKey: ['bf-live', 'admin-users'],
    queryFn: ({ signal }) => liveOps.adminListUsers(signal),
    enabled,
    staleTime: 15_000,
    retry: false,
  });
}
