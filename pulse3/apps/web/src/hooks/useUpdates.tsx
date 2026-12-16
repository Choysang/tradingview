/**
 * Polls pollUpdates with a cursor and turns events into cache invalidations.
 * Rules live in lib/updates.ts (duplicates, out-of-order, reset => full refetch).
 * Connection loss is surfaced (stale), never hidden: a page whose update channel
 * is down says so instead of implying it is live.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ApiError } from '../api/client';
import { ops } from '../api/ops';
import { API_ORIGIN, SLOT_KEY, USE_MOCK } from '../config';
import {
  applyCursorExpired, applyUpdatePage, initialUpdateState, type UpdateEffect, type UpdateState,
} from '../lib/updates';

export const POLL_INTERVAL_MS = 5_000;

export interface LiveWatermarkTick {
  server_time: string;
  session_clock: {
    phase: string;
    label: string;
    is_trading: boolean;
    is_live_quote_expected: boolean;
    as_of_cst: string;
  };
  release_id: string | null;
  release_gen: number;
  quote_manifest_ver: number | null;
  quote_ready_at: string | null;
  ext_manifest_ver: number | null;
  tape_count: number;
  tape_at: string | null;
  cluster_count: number;
  cluster_at: string | null;
  raptor_count: number;
  raptor_at: string | null;
  health_at: string | null;
  changed?: string[];
}

export type StreamState = 'live' | 'retrying' | 'polling';

export interface UpdatesStatus {
  connected: boolean;
  lastOkAt: number | null;
  lastError: string | null;
  stats: UpdateState['stats'];
  lastEffects: UpdateEffect[];
  pollNow: () => void;
  streamState: StreamState;
  liveTick: LiveWatermarkTick | null;
  autoRefresh: boolean;
  setAutoRefresh: (on: boolean) => void;
  refreshAllNow: () => void;
}

const Ctx = createContext<UpdatesStatus | null>(null);

export function useUpdatesStatus(): UpdatesStatus {
  const v = useContext(Ctx);
  if (!v) throw new Error('UpdatesProvider missing');
  return v;
}

export function useOptionalUpdatesStatus(): UpdatesStatus | null {
  return useContext(Ctx);
}

export function UpdatesProvider({ children, intervalMs = POLL_INTERVAL_MS }: { children: ReactNode; intervalMs?: number }) {
  const qc = useQueryClient();
  const stateRef = useRef<UpdateState>(initialUpdateState());
  const [status, setStatus] = useState<Pick<UpdatesStatus, 'connected' | 'lastOkAt' | 'lastError' | 'stats' | 'lastEffects'>>({
    connected: true, lastOkAt: null, lastError: null, stats: stateRef.current.stats, lastEffects: [],
  });
  const [streamState, setStreamState] = useState<StreamState>('polling');
  const [liveTick, setLiveTick] = useState<LiveWatermarkTick | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const busy = useRef(false);

  const runEffects = useCallback((effects: UpdateEffect[]) => {
    for (const e of effects) {
      if (e.type === 'full_refetch') {
        void qc.invalidateQueries();
        continue;
      }
      switch (e.scope) {
        case 'release':
          void qc.invalidateQueries({ queryKey: ['release', 'current'] });
          void qc.invalidateQueries({ queryKey: ['bf-nexus'] });
          void qc.invalidateQueries({ queryKey: ['bf-live'] });
          break;
        case 'account':
          void qc.invalidateQueries({ queryKey: ['account'] });
          void qc.invalidateQueries({ queryKey: ['actionability'] });
          break;
        case 'sources':
          void qc.invalidateQueries({ queryKey: ['dataStatus'] });
          void qc.invalidateQueries({ queryKey: ['quote'] });
          void qc.invalidateQueries({ queryKey: ['bf-live'] });
          break;
        case 'actionability':
          void qc.invalidateQueries({ queryKey: ['actionability'] });
          break;
      }
    }
  }, [qc]);

  const poll = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    try {
      const res = await ops.pollUpdates(SLOT_KEY, stateRef.current.cursor ?? undefined);
      const { state, effects } = applyUpdatePage(stateRef.current, res.data);
      stateRef.current = state;
      runEffects(effects);
      setStatus({ connected: true, lastOkAt: Date.now(), lastError: null, stats: state.stats, lastEffects: effects });
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        // explicit "cursor no longer retained": drop it and refetch everything
        const { state, effects } = applyCursorExpired(stateRef.current);
        stateRef.current = state;
        runEffects(effects);
        setStatus((s) => ({ ...s, connected: true, lastOkAt: Date.now(), lastError: null, stats: state.stats, lastEffects: effects }));
      } else {
        const msg = err instanceof Error ? err.message : '更新通道不可用';
        setStatus((s) => ({ ...s, connected: false, lastError: msg }));
      }
    } finally {
      busy.current = false;
    }
  }, [runEffects]);

  const streamStateRef = useRef(streamState);
  streamStateRef.current = streamState;
  const autoRefreshRef = useRef(autoRefresh);
  autoRefreshRef.current = autoRefresh;
  const prevTickRef = useRef<LiveWatermarkTick | null>(null);

  useEffect(() => {
    void poll();
    const t = setInterval(() => {
      if (!autoRefreshRef.current) return;
      if (typeof document !== 'undefined' && document.hidden) return;
      if (streamStateRef.current === 'live') return;
      void poll();
    }, intervalMs);
    const onVis = () => {
      if (typeof document !== 'undefined' && !document.hidden && autoRefreshRef.current) {
        // Resync on wake/tab-return even if SSE looked live before suspension
        void poll();
      }
    };
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVis);
    }
    return () => {
      clearInterval(t);
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVis);
      }
    };
  }, [poll, intervalMs]);

  // True SSE push stream for real-time quotes, cross-verified intel, RAPTOR tilts, tape & releases
  useEffect(() => {
    if (!autoRefresh || USE_MOCK || typeof EventSource === 'undefined') {
      setStreamState('polling');
      return;
    }
    const url = `${API_ORIGIN}/v1/x/bf/live/stream`;
    let es: EventSource | null = null;
    try {
      es = new EventSource(url, { withCredentials: true });
    } catch {
      setStreamState('polling');
      return;
    }

    const onOpen = () => setStreamState('live');
    const onError = () => {
      setStreamState(es?.readyState === EventSource.CLOSED ? 'polling' : 'retrying');
    };
    const onTick = (ev: MessageEvent<string>) => {
      try {
        const tick = JSON.parse(ev.data) as LiveWatermarkTick;
        const prev = prevTickRef.current;
        prevTickRef.current = tick;
        setLiveTick(tick);
        setStreamState('live');
        setStatus((s) => ({ ...s, connected: true, lastOkAt: Date.now(), lastError: null }));
        const changed = new Set(tick.changed ?? []);
        // Reconcile watermarks after SSE reconnect (server sends changed: ["init"] on fresh stream)
        if (changed.has('init') && prev) {
          if (tick.release_id !== prev.release_id || tick.release_gen !== prev.release_gen) changed.add('release');
          if (tick.quote_manifest_ver !== prev.quote_manifest_ver || tick.quote_ready_at !== prev.quote_ready_at || tick.ext_manifest_ver !== prev.ext_manifest_ver) changed.add('quotes');
          if (tick.cluster_count !== prev.cluster_count || tick.cluster_at !== prev.cluster_at) changed.add('intel');
          if (tick.raptor_count !== prev.raptor_count || tick.raptor_at !== prev.raptor_at) changed.add('raptor');
          if (tick.tape_count !== prev.tape_count || tick.tape_at !== prev.tape_at) changed.add('tape');
          if (tick.health_at !== prev.health_at) changed.add('health');
        }
        if (changed.has('quotes')) {
          void qc.invalidateQueries({ queryKey: ['bf-live'] });
          void qc.invalidateQueries({ queryKey: ['quote'] });
          void qc.invalidateQueries({ queryKey: ['bf-nexus', 'stock-pro'] });
        }
        if (changed.has('intel') || changed.has('raptor')) {
          void qc.invalidateQueries({ queryKey: ['bf-nexus'] });
          void qc.invalidateQueries({ queryKey: ['bf-live', 'screener'] });
          void qc.invalidateQueries({ queryKey: ['bf-live', 'stock-deep-dive'] });
        }
        if (changed.has('evolution')) {
          void qc.invalidateQueries({ queryKey: ['bf-live', 'evolution-diagnosis'] });
          void qc.invalidateQueries({ queryKey: ['bf-live', 'llm-screener'] });
          void qc.invalidateQueries({ queryKey: ['bf-live', 'screener'] });
          void qc.invalidateQueries({ queryKey: ['bf-nexus'] });
        }
        if (changed.has('tape')) {
          void qc.invalidateQueries({ queryKey: ['ext-a'] });
          void qc.invalidateQueries({ queryKey: ['bf-live', 'screener'] });
        }
        if (changed.has('release')) {
          void qc.invalidateQueries({ queryKey: ['release', 'current'] });
          void qc.invalidateQueries({ queryKey: ['bf-nexus'] });
          void qc.invalidateQueries({ queryKey: ['bf-live'] });
        }
        if (changed.has('health')) {
          void qc.invalidateQueries({ queryKey: ['dataStatus'] });
          void qc.invalidateQueries({ queryKey: ['bf-nexus', 'hub'] });
        }
      } catch {
        // ignore malformed tick frame
      }
    };
    const onDegraded = () => setStreamState('retrying');

    es.addEventListener('open', onOpen);
    es.addEventListener('error', onError);
    es.addEventListener('live_tick', onTick as EventListener);
    es.addEventListener('stream_degraded', onDegraded);
    return () => {
      es?.removeEventListener('open', onOpen);
      es?.removeEventListener('error', onError);
      es?.removeEventListener('live_tick', onTick as EventListener);
      es?.removeEventListener('stream_degraded', onDegraded);
      es?.close();
    };
  }, [autoRefresh, qc]);

  const refreshAllNow = useCallback(() => {
    void poll();
    void qc.invalidateQueries({ queryKey: ['bf-live'] });
    void qc.invalidateQueries({ queryKey: ['bf-nexus'] });
    void qc.invalidateQueries({ queryKey: ['quote'] });
    void qc.invalidateQueries({ queryKey: ['dataStatus'] });
  }, [poll, qc]);

  const value = useMemo<UpdatesStatus>(() => ({
    ...status,
    pollNow: () => void poll(),
    streamState,
    liveTick,
    autoRefresh,
    setAutoRefresh,
    refreshAllNow,
  }), [status, poll, streamState, liveTick, autoRefresh, refreshAllNow]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
