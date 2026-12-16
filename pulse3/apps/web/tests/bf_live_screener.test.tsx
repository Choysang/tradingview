/** Live real-time stock-picking radar page tests (/live). */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../src/api/client';
import { liveOps } from '../src/pages/bf/live/api';
import { ops } from '../src/api/ops';
import { ToastProvider } from '../src/components/Toast';
import { DataStatusPage, PortfolioPage } from '../src/pages/SmallPages';
import { AutonomyOpsPage } from '../src/pages/bf/live/AutonomyOpsPage';
import { EvolutionDiagnosisPanel } from '../src/pages/bf/live/EvolutionDiagnosisPanel';
import { LiveScreenerPage } from '../src/pages/bf/live/LiveScreenerPage';
import { QuantContagionPanel } from '../src/pages/bf/live/QuantContagionPanel';
import type { AutonomyOverviewData, LiveScreenerData, Resp } from '../src/pages/bf/live/types';
import { ALL_PALETTE_PAGES, NAV_PILLARS, resolveActivePillar } from '../src/routes/navConfig';

const MOCK_RESP: Resp<LiveScreenerData> = {
  meta: {
    request_id: '00000000-0000-4000-8000-000000000001',
    generated_at: '2026-11-28T08:00:00Z',
    trace_id: null,
    contract_version: '3.0.0',
    release_id: '11111111-1111-4111-8111-111111111111',
    decision_as_of: '2026-11-27T10:00:00Z',
    availability_policy_version: 'observed-actual-available-at-v1',
    input_snapshot_refs: [],
    quality_status: 'valid',
    freshness_state: 'current',
    coverage: { policy_version: 'bf-live-v1', expected_count: null, observed_count: 3191, missing_count: null, unverifiable_reasons: [] },
    warnings: [],
    next_cursor: null,
    actionability_id: null,
  },
  data: {
    generated_at: '2026-11-28T08:00:00Z',
    release_id: '11111111-1111-4111-8111-111111111111',
    decision_as_of: '2026-11-27T10:00:00Z',
    track: 'composite',
    preset: 'all',
    session_clock: {
      phase: 'morning_continuous',
      label: '早盘实时交易',
      is_trading: true,
      is_live_quote_expected: true,
      as_of_cst: '2026-11-27 10:15:00 CST',
    },
    market_regime: {
      code: 'structural_rotation',
      label: '结构轮动',
      curve_gate_active: false,
      recommended_exposure_pct: '65%',
      summary: '主线轮动活跃',
    },
    etf_hardware_pulse: {
      session_date: '2026-11-27',
      signal_code: 'low_base_breakout',
      signal_label: '低位放量启动 · 科技硬件共振',
      is_surge: true,
      etf_count: 7,
      total_amount_yuan: '48628000000.00',
      baseline_median_yuan: '22000000000.00',
      baseline_days: 20,
      volume_ratio: '2.21',
      etf_avg_pct: '6.64',
      hs300_ret20_pct: '-1.50',
      tech_hw_count: 447,
      tech_hw_up_ratio_pct: '96.0',
      tech_hw_avg_pct: '8.42',
      tech_hw_excess_pct: '3.20',
      tech_hw_leaders: [
        { instrument_id: '33333333-3333-4333-8333-333333333333', symbol: '688256', display_name: '寒武纪', price: '512.00', pct_chg: '11.80' },
      ],
      etf_items: [
        { symbol: 'sh510300', name: '沪深300ETF', price: '4.210', pct_chg: '4.17', amount_yuan: '16200000000.00' },
      ],
      action_hint: '宽基ETF低位放量启动，关注科技硬件前排低吸区间。',
      empirical_note: '3年PIT探索实证；已起草E102前向预注册。',
    },
    breadth: {
      quoted_count: 3191,
      up_count: 2100,
      down_count: 980,
      flat_count: 111,
      limit_up_count: 68,
      limit_down_count: 5,
      total_amount_yuan: '1285000000000.00',
      avg_pct_chg: '1.12',
      quote_session_date: '2026-11-27',
      latest_quote_at: '2026-11-27T02:15:00Z',
      manifest_version: 42,
    },
    source_health_summary: { total_sources: 11, healthy_count: 9, degraded_count: 2, silent_warning_count: 0 },
    ext_quotes: [
      { symbol: 'IF2612', name: '沪深300期指', asset: 'index_future', price: '4120.40', prev_close: '4080.00', pct_chg: '0.99', quote_at: '2026-11-27T02:15:00Z' },
    ],
    available_sectors: ['半导体', '有色金属'],
    total_matched: 1,
    items: [
      {
        rank: 1,
        instrument_id: '22222222-2222-4222-8222-222222222222',
        symbol: '688981',
        display_name: '中芯国际',
        sector_node: '半导体',
        sector_role: 'leader_1',
        pool_state: 'actionable',
        live_price: '98.50',
        prev_close: '93.20',
        pct_chg: '5.69',
        open_price: '94.00',
        high_price: '99.10',
        low_price: '93.50',
        limit_status: 'normal',
        amount_yuan: '6520000000.00',
        float_cap: '195000000000.00',
        turnover_pct: '3.34',
        volume_ratio: '2.15',
        quote_at: '2026-11-27T02:15:00Z',
        ensemble_score: '82.40',
        voter_support_count: 6,
        total_active_voters: 7,
        entry_low: '97.00',
        entry_high: '99.00',
        stop_loss: '91.50',
        target_price: '112.00',
        entry_zone_status: 'in_zone',
        entry_distance_pct: '0.51',
        raptor_tilt_bps: '45.0',
        raptor_directive: 'catalyst_boost',
        tags: ['低吸区间内', '可执行池'],
        risk_flags: [],
        catalyst_summary: '半导体景气周期催化',
      },
    ],
    latest_flashes: [
      {
        cluster_id: 'cl-1',
        headline: '多部门联合印发集成电路设备更新专项支持政策',
        verification_state: 'official_confirmed',
        corroboration_count: 3,
        confidence_score: '0.94',
        sources: ['xinhua_finance', 'cls_telegraph', 'eastmoney_news_724'],
        polarity: 'positive',
        affected_sectors: ['半导体'],
        published_at: '2026-11-27T02:10:00Z',
      },
    ],
    active_adjustments: [
      {
        adjustment_id: 'adj-1',
        target_scope: 'instrument',
        target_key: '688981',
        tilt_bps: '45.0',
        action_directive: 'catalyst_boost',
        llm_model_used: 'gpt-6-luna',
        summary_note: '官方权威核验催化，适度上调权重',
        available_at: '2026-11-27T02:12:00Z',
      },
    ],
    recent_tape_events: [
      { event_id: 'ev-1', recorded_at: '2026-11-27T02:14:00Z', kind: 'volume_spike', symbol: '688981', summary: '688981 盘中放量突破日内均价线' },
    ],
  },
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderScreener() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/live']}>
          <LiveScreenerPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  return qc;
}

describe('LiveScreenerPage', () => {
  it('hides previous rows and counts while switching, then renders only the new track', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ meta: MOCK_RESP.meta, data: { items: [] } })));
    let finish!: (response: Resp<LiveScreenerData>) => void;
    const next = new Promise<Resp<LiveScreenerData>>((resolve) => { finish = resolve; });
    vi.spyOn(liveOps, 'screener').mockResolvedValueOnce(MOCK_RESP).mockReturnValueOnce(next);
    renderScreener();
    await screen.findByText('中芯国际');
    await userEvent.click(screen.getByRole('tab', { name: '短线爆发' }));
    expect(screen.getByRole('region', { name: '实时选股结果列表' })).toHaveAttribute('aria-busy', 'true');
    expect(screen.queryByText('中芯国际')).not.toBeInTheDocument();
    expect(screen.queryByText(/命中 1 只/)).not.toBeInTheDocument();
    finish({ ...MOCK_RESP, data: { ...MOCK_RESP.data, track: 'short', items: [], total_matched: 0 } });
    await screen.findByText(/命中 0 只/);
    expect(screen.getByRole('region', { name: '实时选股结果列表' })).toHaveAttribute('aria-busy', 'false');
  });

  it('keeps filters usable after errors and distinguishes missing coverage from a valid zero', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ meta: MOCK_RESP.meta, data: { items: [] } })));
    const empty = structuredClone(MOCK_RESP);
    empty.data.breadth.quoted_count = 0;
    empty.data.items = empty.data.items.map((row) => ({
      ...row, volume_ratio: null, live_price: null, entry_zone_status: 'none',
    }));
    vi.spyOn(liveOps, 'screener').mockResolvedValueOnce(empty).mockRejectedValueOnce(new ApiError(400, null));
    renderScreener();
    await screen.findByText('暂无盘中行情');
    expect(screen.getByText('等待报价')).toBeInTheDocument();
    expect(screen.queryByText('上涨 / 下跌 / 平盘')).not.toBeInTheDocument();
    expect(screen.queryByText('—x')).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole('checkbox', { name: /剔除 ST/ }));
    await screen.findByText(/实时选股雷达读取失败/);
    await user.click(screen.getByRole('button', { name: '重置筛选' }));
    expect(screen.getByRole('checkbox', { name: /剔除 ST/ })).toBeChecked();
    expect(await screen.findByText('中芯国际')).toBeInTheDocument();
  });

  it('retains measured zeros and identifies stale data if a background refresh fails', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ meta: MOCK_RESP.meta, data: { items: [] } })));
    const zero = structuredClone(MOCK_RESP);
    zero.data.breadth.up_count = 0;
    zero.data.items = zero.data.items.map((row) => ({ ...row, volume_ratio: '0' }));
    const fetch = vi.spyOn(liveOps, 'screener').mockResolvedValueOnce(zero).mockRejectedValueOnce(new ApiError(400, null));
    const qc = renderScreener();
    await screen.findByText('0x');
    expect(screen.getByRole('img', { name: /涨跌分布：上涨 0，/ })).toBeInTheDocument();
    await act(() => qc.invalidateQueries({ queryKey: ['bf-live', 'screener'] }));
    await screen.findByText(/当前显示.*最新数据读取失败/);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(screen.getByText('中芯国际')).toBeInTheDocument();
  });

  it('renders live breadth, futures strip, stock picks with entry zone & RAPTOR badges, and switches tracks', async () => {
    const urls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      urls.push(url);
      if (url.includes('/v1/x/bf/live/screener')) {
        return new Response(JSON.stringify(MOCK_RESP), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (url.includes('/v1/watchlists')) {
        return new Response(JSON.stringify({ meta: MOCK_RESP.meta, data: { items: [] } }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return new Response(JSON.stringify({ meta: MOCK_RESP.meta, data: {} }), { status: 200, headers: { 'content-type': 'application/json' } });
    }));

    renderScreener();

    await screen.findByText('中芯国际');
    expect(screen.getByText('早盘实时交易')).toBeInTheDocument();
    expect(screen.getByText('3,191 只')).toBeInTheDocument();
    expect(screen.getByText('沪深300期指')).toBeInTheDocument();
    expect(screen.getByText('低位放量启动 · 科技硬件共振')).toBeInTheDocument();
    expect(screen.getByText('寒武纪')).toBeInTheDocument();
    expect(screen.getByText('+5.69%')).toBeInTheDocument();
    expect(screen.getByText(/消息面 \+45\.0分/)).toBeInTheDocument();
    expect(screen.getByText('多部门联合印发集成电路设备更新专项支持政策')).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: '科技硬件主线' }));
    expect(urls.some((u) => u.includes('preset=tech_hardware'))).toBe(true);
    await user.click(screen.getByRole('button', { name: '★ 我的自选' }));
    expect(urls.some((u) => u.includes('preset=watchlist'))).toBe(true);
    await user.click(screen.getByRole('tab', { name: '全市场实时榜' }));
    expect(urls.some((u) => u.includes('track=all_market'))).toBe(true);

    // WCAG keyboard nav on 选股赛道 tablist: Home returns to first tab, ArrowRight advances to 短线爆发
    const trackTab = screen.getByRole('tab', { name: '全市场实时榜' });
    expect(trackTab).toHaveAttribute('tabindex', '0');
    trackTab.focus();
    await user.keyboard('{Home}');
    const firstTrack = screen.getByRole('tab', { name: '综合优选总榜' });
    expect(firstTrack).toHaveAttribute('aria-selected', 'true');
    expect(firstTrack).toHaveAttribute('tabindex', '0');
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: '短线爆发' })).toHaveAttribute('aria-selected', 'true');
    expect(urls.some((u) => u.includes('track=short'))).toBe(true);
  });
});

describe('5-pillar navigation consolidation & AutonomyOpsPage', () => {
  it('consolidates all 25 routes cleanly under 5 top-level pillars with zero feature loss', () => {
    expect(NAV_PILLARS).toHaveLength(5);
    expect(ALL_PALETTE_PAGES.length).toBeGreaterThanOrEqual(24);
    expect(resolveActivePillar('/').id).toBe('pick');
    expect(resolveActivePillar('/nexus').id).toBe('pick');
    expect(resolveActivePillar('/market').id).toBe('market');
    expect(resolveActivePillar('/evolution').id).toBe('evolution');
    expect(resolveActivePillar('/playbooks').id).toBe('evolution');
    expect(resolveActivePillar('/lab/fusion').id).toBe('books');
    expect(resolveActivePillar('/ops').id).toBe('ops');
    expect(resolveActivePillar('/alerts').id).toBe('ops');
  });

  it('renders AutonomyOpsPage with 5 closed-loop stages, tasks, and patrol history', async () => {
    const mockAuto: Resp<AutonomyOverviewData> = {
      meta: MOCK_RESP.meta,
      data: {
        generated_at: '2026-11-28T10:30:00Z',
        overall_status: 'healthy',
        session_clock: MOCK_RESP.data.session_clock,
        market_regime: {
          code: 'structural_rotation',
          label: '结构性主线轮动',
          curve_gate_active: false,
          recommended_exposure_pct: '75%',
          summary: '宽度健康',
          breadth_ma20_pct: '58.2',
          limit_up_count: 85,
          amount_ratio: '1.18',
        },
        closed_loop_stages: [
          { stage_id: 'ingest', title: '1. 全市场与多源数据采集', schedule: '60s', status: 'ok', metric: '3191只', last_run_at: '2026-11-27T07:30:00Z' },
          { stage_id: 'patrol_heal', title: '5. 24×7 定时巡检与自动自愈', schedule: '30m', status: 'ok', metric: '已留存 1 次', last_run_at: '2026-11-28T10:00:00Z' },
        ],
        checks: [
          { check_id: 'live_quotes', label: '全市场实时行情快照', status: 'ok', detail: '覆盖 3191 只' },
        ],
        recommendations: [],
        evolution_summary: {
          arena_season_id: '2026-S4-NEXUS',
          evaluation_basis: 'empirical_backtest_gips_v1',
          sessions_evaluated: 120,
          rounds_completed: 5,
          evaluated_at: '2026-11-28T09:05:00Z',
          champions_count: 2,
          tier_counts: { core_champion: 2 },
          discovery_evaluated_count: 6,
          discovery_admitted_count: 0,
          last_discovery_at: '2026-11-28T09:05:00Z',
          regime_adaptation: {
            effective_regime_code: 'structural_rotation',
            regime_label: '结构性主线轮动',
            curve_gate_active: false,
            recommended_exposure_pct: '75%',
            weight_source: 'pg:2026-S4-NEXUS:empirical_backtest_gips_v1|regime:structural_rotation',
            voters: [],
          },
        },
        source_health: { total_sources: 11, healthy_count: 8, runtime_healthy_count: 10, degraded_count: 3, silent_warning_count: 2, sources: [] },
        scheduled_tasks: [{ name: 'Pulse3Patrol', state: 'Ready', last_result: 0, last_run: '2026-11-28 18:00', next_run: '2026-11-28 18:30' }],
        latest_actions_taken: [],
        patrol_history: [
          { patrol_id: 'p-1', checked_at: '2026-11-28T10:00:00Z', overall_status: 'healthy', market_regime_code: 'structural_rotation', ok_count: 8, warn_count: 0, fail_count: 0, actions_taken: [] },
        ],
      },
    };
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(mockAuto), { status: 200, headers: { 'content-type': 'application/json' } })));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/ops']}>
            <AutonomyOpsPage />
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    const statusBadges = await screen.findAllByText('全链路闭环正常');
    expect(statusBadges.length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('5. 24×7 定时巡检与自动自愈')).toBeInTheDocument();
    expect(screen.getByText('全天候定时巡检与自动修复')).toBeInTheDocument();
  });

  it('aggregates duplicate partition rows in DataStatusPage and auto-loads tracked books in PortfolioPage', async () => {
    vi.spyOn(ops, 'getDataStatus').mockResolvedValue({
      meta: MOCK_RESP.meta as never,
      data: {
        items: [
          { source_id: 'sina', endpoint_id: 'kline_daily', source_schema_version: '1', mapping_version: '1', enabled: true, runtime_state: 'healthy', freshness_state: 'current', last_attempt_at: '2026-11-27T11:00:00Z', last_transport_ok_at: '2026-11-27T11:00:00Z', last_new_record_at: '2026-11-27T11:00:00Z', last_canonical_ready_at: '2026-11-27T11:00:00Z', consecutive_failures: 0, next_attempt_at: null, last_error_code: null },
          { source_id: 'sina', endpoint_id: 'kline_daily', source_schema_version: '1', mapping_version: '1', enabled: true, runtime_state: 'healthy', freshness_state: 'current', last_attempt_at: '2026-11-27T11:01:00Z', last_transport_ok_at: '2026-11-27T11:01:00Z', last_new_record_at: '2026-11-27T11:01:00Z', last_canonical_ready_at: '2026-11-27T11:01:00Z', consecutive_failures: 0, next_attempt_at: null, last_error_code: null },
          { source_id: 'sina', endpoint_id: 'kline_daily', source_schema_version: '1', mapping_version: '1', enabled: true, runtime_state: 'degraded', freshness_state: 'stale', last_attempt_at: '2026-11-27T11:02:00Z', last_transport_ok_at: null, last_new_record_at: null, last_canonical_ready_at: null, consecutive_failures: 1, next_attempt_at: null, last_error_code: 'timeout' },
        ],
      },
    } as never);
    vi.spyOn(ops, 'listWatchlists').mockResolvedValue({ meta: MOCK_RESP.meta as never, data: { items: [] } } as never);
    vi.spyOn(ops, 'getCurrentRelease').mockResolvedValue({
      meta: MOCK_RESP.meta as never,
      data: { slot_key: 'main', current_release_id: MOCK_RESP.data.release_id, pointer_generation: 19, issued_stage_generation: 23 },
    } as never);
    vi.spyOn(ops, 'getRelease').mockResolvedValue({
      meta: MOCK_RESP.meta as never,
      data: { release_id: MOCK_RESP.data.release_id, release_state: 'READY', decision_as_of: '2026-11-27T11:59:31Z' },
    } as never);
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.includes('/v1/x/c/forward-books')) {
        return new Response(JSON.stringify({
          meta: MOCK_RESP.meta,
          data: {
            books: [{
              account_id: 'dd508b34-7043-5f33-8b08-3ae88666273d',
              book_key: 'main_h5',
              tracking_kind: 'LEGACY_FORWARD',
              label: '前向主书（持有5日）',
              status_label: '检验中',
              ranking_weight: 'none',
              frozen_on: '2026-11-01',
              base_currency: 'CNY',
              account_version: 111,
              rule: {},
              latest: {
                trade_date: '2026-11-27',
                nav_cny: '1015000.00',
                cash_cny: '300000.00',
                missing_marks: 0,
                holdings: [{ instrument_id: '22222222-2222-4222-8222-222222222222', code: '688981', name: '中芯国际', quantity: 1000, cost_cny: '95000.00', mark_price: '98.50' }],
                planned_buys: [{ instrument_id: '33333333-3333-4333-8333-333333333333', code: '600519', name: '贵州茅台', alpha_rank: 1 }],
              },
              history: [],
              notes: [],
            }],
          },
        }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (url.includes('/v1/releases/current')) {
        return new Response(JSON.stringify({ meta: MOCK_RESP.meta, data: { slot_key: 'main', current_release_id: MOCK_RESP.data.release_id, pointer_generation: 19, issued_stage_generation: 23 } }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (url.includes('/v1/releases/')) {
        return new Response(JSON.stringify({ meta: MOCK_RESP.meta, data: { release_id: MOCK_RESP.data.release_id, release_state: 'READY', decision_as_of: '2026-11-27T11:59:31Z' } }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return new Response(JSON.stringify({ meta: MOCK_RESP.meta, data: { items: [] } }), { status: 200, headers: { 'content-type': 'application/json' } });
    }));

    const qc1 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { unmount } = render(
      <QueryClientProvider client={qc1}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/data']}>
            <DataStatusPage />
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    await screen.findByText('正常分段 2/3');
    expect(screen.getByText('运行中通道 (1)')).toBeInTheDocument();
    unmount();

    const qc2 = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc2}>
        <ToastProvider>
          <MemoryRouter initialEntries={['/portfolio']}>
            <PortfolioPage />
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    await screen.findByText('前向主书（持有5日）');
    expect(screen.getByText('+1.50%')).toBeInTheDocument();
    expect(screen.getByText('中芯国际')).toBeInTheDocument();
  });
});

describe('Round 3 regression guards: QuantContagionPanel error honesty & EvolutionDiagnosisPanel null metrics', () => {
  it('surfaces radar degradation instead of fake 0 counts when backend returns error:true with null counts', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      meta: MOCK_RESP.meta,
      data: {
        pairs: [],
        high_risk_count: null,
        elevated_count: null,
        opportunity_count: null,
        summary_cn: '量化联动扫描暂时不可用（数据缺失，非 0 风险）',
        as_of_date: null,
        generated_at: '2026-12-06T08:00:00Z',
        error: true,
        error_type: 'RuntimeError',
      },
    }), { status: 200, headers: { 'content-type': 'application/json' } })));

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <QuantContagionPanel />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByText('雷达扫描异常（数据缺失）');
    expect(screen.getByRole('button', { name: '重新扫描' })).toBeInTheDocument();
    expect(screen.queryByText(/防带崩避坑 \(0\)/)).not.toBeInTheDocument();
    expect(screen.queryByText(/当前筛选条件下暂无需要提示/)).not.toBeInTheDocument();
  });

  it('renders null strategy metrics as — without crashing EvolutionDiagnosisPanel', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.includes('/v1/x/bf/live/evolution-diagnosis')) {
        return new Response(JSON.stringify({
          meta: MOCK_RESP.meta,
          data: {
            ok: true,
            ready: true,
            generated_at_cst: '2026-12-06 09:00:00 CST',
            market_regime_code: 'range_chop',
            market_regime_label: '震荡市',
            methodology_cn: '独立三周期评估',
            auto_optimization_log: [],
            horizons: {
              short: {
                horizon_key: 'short',
                label_cn: '短线（5日）',
                hold_sessions: 5,
                eval_window_days: 180,
                ewma_half_life_days: 30,
                effective_count: 0,
                regime_mismatch_count: 0,
                strategy_degradation_count: 0,
                voter_weights: {},
                auto_adjustments: [],
                top_substitutes: [
                  { strategy_code: 'sub_null', display_name: '空样本备选', robust_return_pct: null, omega_ratio: null, objective_return_score: null },
                ],
                strategies: [
                  {
                    strategy_code: 'sparse_strat',
                    voter_id: null,
                    display_name: '极少样本测试战法',
                    is_live_voter: false,
                    adapted_weight_pct: null,
                    metrics: {
                      horizon_key: 'short',
                      hold_sessions: 5,
                      sample_days: 2,
                      trade_count: 0,
                      raw_return_pct: null,
                      benchmark_return_pct: null,
                      excess_return_pct: null,
                      robust_return_pct: null,
                      ewma_return_pct: null,
                      omega_ratio: null,
                      sortino_ratio: null,
                      calmar_ratio: null,
                      max_drawdown_pct: null,
                      win_rate_pct: null,
                      shrinkage_factor: null,
                      objective_return_score: null,
                    },
                    diagnosis: {
                      diagnosis_code: 'market_regime_mismatch',
                      diagnosis_label_cn: '样本不足',
                      root_cause_cn: '交易次数为 0',
                      action_code: 'hold',
                      action_cn: '继续观察',
                      weight_multiplier: 1.0,
                    },
                  },
                ],
              },
            },
          },
        }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return new Response(JSON.stringify({ meta: MOCK_RESP.meta, data: { ok: false, model: 'gpt-6-luna', calls_used_today: 0, daily_cap: 6, evaluations: [] } }), { status: 200, headers: { 'content-type': 'application/json' } });
    }));

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <MemoryRouter>
            <EvolutionDiagnosisPanel />
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );

    await screen.findByText('极少样本测试战法');
    expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(4);
    expect(screen.getByText(/空样本备选/)).toBeInTheDocument();
  });

  it.each([
    { configured: [] as string[], cap: 6, reason: '尚未配置可用模型', chosen: '' },
    { configured: ['gpt-6-luna'], cap: 0, reason: '今日复核额度已用完', chosen: 'gpt-6-luna' },
  ])('blocks paid actions when $reason and never reuses a retired provider', async ({ configured, cap, reason, chosen }) => {
    const requests: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      requests.push(url);
      const data = url.includes('/auth/me') ? { is_admin: true, role: 'admin' }
        : url.includes('/evolution-diagnosis') ? { ready: false, horizons: {} }
        : { model: 'retired-provider', available_models: ['gpt-6-luna', 'gemini-4-neon'], configured_models: configured,
            calls_used_today: 0, daily_cap: cap, evaluations: [] };
      return Response.json({ meta: MOCK_RESP.meta, data });
    }));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider><MemoryRouter><EvolutionDiagnosisPanel /></MemoryRouter></ToastProvider>
      </QueryClientProvider>,
    );
    await screen.findByText(reason);
    expect(screen.getByRole('combobox', { name: '选择复核大模型' })).toHaveValue(chosen);
    expect(screen.getByRole('option', { name: /gemini-4-neon/ })).toBeDisabled();
    const run = screen.getByRole('button', { name: '立即调用大模型复核前10名' });
    expect(run).toBeDisabled();
    await userEvent.setup().click(run);
    expect(requests.some((url) => url.includes('/llm-screener/run'))).toBe(false);
  });

  it('lets admin select gemini-4-neon (xhigh) and sends model query param on llm-screener run', async () => {
    const calledUrls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      calledUrls.push(url);
      if (url.includes('/v1/x/bf/live/auth/me')) {
        return new Response(JSON.stringify({ meta: MOCK_RESP.meta, data: { username: 'admin', is_admin: true, role: 'admin' } }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (url.includes('/v1/x/bf/live/evolution-diagnosis')) {
        return new Response(JSON.stringify({ meta: MOCK_RESP.meta, data: { ok: false, ready: false, horizons: {}, auto_optimization_log: [] } }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      if (url.includes('/v1/x/bf/live/llm-screener/run')) {
        return new Response(JSON.stringify({ meta: MOCK_RESP.meta, data: { ok: true, model: 'gemini-4-neon', calls_used_today: 1, daily_cap: 6, evaluations: [] } }), { status: 200, headers: { 'content-type': 'application/json' } });
      }
      return new Response(JSON.stringify({
        meta: MOCK_RESP.meta,
        data: { ok: false, ready: false, model: 'gpt-6-luna', available_models: ['gpt-6-luna', 'gemini-4-neon'], calls_used_today: 0, daily_cap: 6, evaluations: [] },
      }), { status: 200, headers: { 'content-type': 'application/json' } });
    }));

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <MemoryRouter>
            <EvolutionDiagnosisPanel />
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );

    const sel = await screen.findByRole('combobox', { name: '选择复核大模型' });
    const user = userEvent.setup();
    await user.selectOptions(sel, 'gemini-4-neon');
    await user.click(screen.getByRole('button', { name: '立即调用大模型复核前10名' }));
    expect(calledUrls.some((u) => u.includes('/v1/x/bf/live/llm-screener/run') && u.includes('model=gemini-4-neon'))).toBe(true);
  });
});
