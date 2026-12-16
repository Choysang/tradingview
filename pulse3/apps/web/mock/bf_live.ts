/**
 * Synthetic mock handler for /v1/x/bf/live/* so `npm run dev:mock` renders the full
 * live screener, quant contagion radar, stock deep-dive, strategy evolution, autonomy ops,
 * and user management views without 404 errors.
 */
import type {
  AutonomyOverviewData,
  EvolutionDiagnosisData,
  HorizonDiagnosisBucket,
  HorizonStrategyEvalRow,
  LlmScreenerData,
  SealFactsData,
  StockDeepDiveData,
} from '../src/pages/bf/live/types';
import { INSTRUMENTS, instrumentById, type ReleaseRec } from './market.ts';
import { buildMeta, errorResponse, iso, type MockResponse } from './util.ts';

function okJson(meta: ReturnType<typeof buildMeta>, data: unknown): MockResponse {
  return { status: 200, body: { meta, data } };
}

export function handleBfLive(
  method: string,
  path: string,
  q: URLSearchParams,
  now: number,
  r: ReleaseRec | undefined,
): MockResponse {
  const rel = r ?? null;
  const meta = buildMeta(now, {
    releaseId: rel?.id ?? null,
    decisionAsOf: rel ? iso(rel.decisionAsOf) : null,
    freshness: 'current',
    quality: 'valid',
    coverage: { policy_version: 'bf-live-v1', expected_count: null, observed_count: 5380, missing_count: null, unverifiable_reasons: [] },
  });
  const nowIso = iso(now);
  const inst0 = INSTRUMENTS[0]!;
  const inst1 = INSTRUMENTS[1]!;
  const inst2 = INSTRUMENTS[2] ?? inst0;

  if (method === 'GET' && path === '/v1/x/bf/live/auth/me') {
    return okJson(meta, {
      username: 'admin',
      display_name: '系统管理员（本地演示）',
      role: 'admin',
      role_label_cn: '管理员（全部权限）',
      is_admin: true,
      enabled: true,
      created_at: '2026-11-01T00:00:00Z',
      updated_at: nowIso,
      last_login_at: nowIso,
      permissions_cn: ['全站行情与深度诊股', '三周期策略进化与自动调优', '触发大模型(gpt-6-luna)选股复核', '系统巡检自愈与数据同步', '用户与权限管理后台'],
    });
  }

  if (method === 'GET' && path === '/v1/x/bf/live/admin/users') {
    return okJson(meta, {
      min_password_len: 12,
      users: [
        {
          username: 'admin',
          display_name: '系统管理员',
          role: 'admin',
          role_label_cn: '管理员（全部权限）',
          is_admin: true,
          enabled: true,
          created_at: '2026-11-01T00:00:00Z',
          updated_at: nowIso,
          last_login_at: nowIso,
        },
        {
          username: 'DemoMember',
          display_name: 'DemoMember（子账号）',
          role: 'member',
          role_label_cn: '普通子账号（浏览与自选）',
          is_admin: false,
          enabled: true,
          created_at: '2026-11-20T02:00:00Z',
          updated_at: '2026-11-26T08:00:00Z',
          last_login_at: '2026-11-27T01:30:00Z',
        },
      ],
    });
  }

  if (method === 'POST' && path === '/v1/x/bf/live/refresh-quotes') {
    return okJson(meta, { refreshed: true, quotes_count: 58, indices_count: 6, full_a_started: false });
  }

  if (method === 'GET' && path === '/v1/x/bf/live/quotes') {
    const rawIds = (q.get('ids') ?? q.get('instrument_ids') ?? '').split(',').filter(Boolean);
    const items = rawIds.map((id) => {
      const inst = instrumentById(id) ?? inst0;
      return {
        instrument_id: inst.id,
        symbol: inst.symbol,
        display_name: inst.name,
        price: '24.85',
        prev_close: '24.10',
        pct_chg: '3.11',
        open: '24.20',
        high: '25.10',
        low: '24.05',
        amount_yuan: '1850000000.00',
        volume_ratio: '1.68',
        turnover_pct: '4.12',
        limit_status: 'normal',
        quote_at: nowIso,
        freshness_state: 'current',
      };
    });
    return okJson(meta, {
      session_clock: { phase: 'morning_continuous', label: '早盘实时交易（模拟演示）', is_trading: true, is_live_quote_expected: true, as_of_cst: '2026-12-06 10:30:00 CST' },
      quote_session_date: '2026-12-06',
      latest_quote_at: nowIso,
      manifest_version: 42,
      items,
    });
  }

  if (method === 'GET' && path === '/v1/x/bf/live/screener') {
    const track = q.get('track') || 'composite';
    const preset = q.get('preset') || 'all';
    const search = (q.get('q') || '').trim().toLowerCase();
    const sectorFilter = (q.get('sector') || '').trim();
    const allItems = [
      {
        rank: 1,
        instrument_id: inst0.id,
        symbol: inst0.symbol,
        display_name: inst0.name,
        board_code: 'main',
        is_risk_warning: false,
        sector_node: 'sw1_dz',
        sector_name: '电子信息',
        sector_role: 'leader_1',
        ensemble_score: '86.4',
        voter_support_count: 9,
        total_active_voters: 11,
        raptor_tilt_bps: '+4.2',
        raptor_directive: 'catalyst_boost',
        live_price: '24.85',
        prev_close: '24.10',
        open_price: '24.20',
        high_price: '25.10',
        low_price: '24.05',
        pct_chg: '3.11',
        amount_yuan: '2140000000.00',
        float_cap_yuan: '52000000000.00',
        volume_ratio: '1.82',
        turnover_pct: '4.15',
        limit_status: 'normal',
        quote_at: nowIso,
        entry_low: '24.30',
        entry_high: '25.00',
        stop_loss: '22.80',
        target_price: '27.50',
        entry_zone_status: 'in_zone',
        entry_distance_pct: '0.8',
        tags: ['趋势领涨', '多策略强共振', '低吸区间内'],
        risk_flags: [],
        catalyst_summary: '多源交叉核验：算力硬件产业链景气度上行',
      },
      {
        rank: 2,
        instrument_id: inst1.id,
        symbol: inst1.symbol,
        display_name: inst1.name,
        board_code: 'main',
        is_risk_warning: false,
        sector_node: 'sw1_ys',
        sector_name: '有色金属',
        sector_role: 'core_capacity',
        ensemble_score: '81.9',
        voter_support_count: 8,
        total_active_voters: 11,
        raptor_tilt_bps: '+1.5',
        raptor_directive: 'neutral_monitor',
        live_price: '16.42',
        prev_close: '16.10',
        open_price: '16.15',
        high_price: '16.65',
        low_price: '16.08',
        pct_chg: '1.99',
        amount_yuan: '1680000000.00',
        float_cap_yuan: '41000000000.00',
        volume_ratio: '1.46',
        turnover_pct: '3.05',
        limit_status: 'normal',
        quote_at: nowIso,
        entry_low: '16.00',
        entry_high: '16.40',
        stop_loss: '15.10',
        target_price: '18.20',
        entry_zone_status: 'near_zone',
        entry_distance_pct: '1.4',
        tags: ['容量中军', '低波防雷'],
        risk_flags: [],
        catalyst_summary: '机构净买入占比提升，筹码结构稳固',
      },
      {
        rank: 3,
        instrument_id: inst2.id,
        symbol: inst2.symbol,
        display_name: inst2.name,
        board_code: 'main',
        is_risk_warning: false,
        sector_node: 'sw1_dz',
        sector_name: '电子信息',
        sector_role: 'catchup',
        ensemble_score: '76.5',
        voter_support_count: 7,
        total_active_voters: 11,
        raptor_tilt_bps: null,
        raptor_directive: null,
        live_price: '12.18',
        prev_close: '12.30',
        open_price: '12.28',
        high_price: '12.36',
        low_price: '12.05',
        pct_chg: '-0.98',
        amount_yuan: '820000000.00',
        float_cap_yuan: '19000000000.00',
        volume_ratio: '1.12',
        turnover_pct: '2.44',
        limit_status: 'normal',
        quote_at: nowIso,
        entry_low: '12.10',
        entry_high: '12.35',
        stop_loss: '11.40',
        target_price: '13.60',
        entry_zone_status: 'in_zone',
        entry_distance_pct: '-0.4',
        tags: ['低位补涨', '回踩买点'],
        risk_flags: [],
        catalyst_summary: '低位缩量回踩20日线承接',
      },
    ];
    const items = allItems.filter((it) => {
      if (sectorFilter && it.sector_name !== sectorFilter) return false;
      if (search && !it.symbol.toLowerCase().includes(search) && !it.display_name.toLowerCase().includes(search) && !it.sector_name.toLowerCase().includes(search)) {
        return false;
      }
      if (preset === 'in_zone' && it.entry_zone_status !== 'in_zone') return false;
      return true;
    });
    return okJson(meta, {
      generated_at: nowIso,
      release_id: rel?.id ?? null,
      decision_as_of: rel ? iso(rel.decisionAsOf) : nowIso,
      track,
      preset,
      session_clock: {
        phase: 'morning_continuous',
        label: '早盘实时交易（模拟演示）',
        is_trading: true,
        is_live_quote_expected: true,
        as_of_cst: '2026-12-06 10:30:00 CST',
      },
      market_regime: {
        code: 'structural_rotation',
        label: '结构轮动 · 20日净值均线护航',
        curve_gate_active: false,
        recommended_exposure_pct: '65%',
        summary: '主线轮动活跃，建议聚焦前排核心低吸区间，控制单票仓位。',
      },
      etf_hardware_pulse: {
        session_date: '2026-12-06',
        signal_code: 'low_base_breakout',
        signal_label: '低位放量启动 · 科技硬件共振',
        is_surge: true,
        etf_count: 7,
        total_amount_yuan: '48628000000.00',
        baseline_median_yuan: '22000000000.00',
        baseline_days: 20,
        volume_ratio: '2.21',
        etf_avg_pct: '3.12',
        hs300_ret20_pct: '-1.50',
        tech_hw_count: 447,
        tech_hw_up_ratio_pct: '82.4',
        tech_hw_avg_pct: '2.95',
        tech_hw_excess_pct: '1.85',
        tech_hw_leaders: [
          { instrument_id: inst0.id, symbol: inst0.symbol, display_name: inst0.name, price: '24.85', pct_chg: '3.11' },
        ],
        etf_items: [
          { symbol: 'sh510300', name: '沪深300ETF', price: '4.210', pct_chg: '1.25', amount_yuan: '16200000000.00' },
          { symbol: 'sh588000', name: '科创50ETF', price: '1.082', pct_chg: '2.40', amount_yuan: '9800000000.00' },
        ],
        action_hint: '宽基ETF低位放量启动，关注科技硬件前排低吸区间。',
        empirical_note: '3年PIT探索实证；已起草E102前向预注册。',
      },
      all_a_market: {
        fetched_at_utc: nowIso,
        quote_at_cst: '2026-12-06 10:30:00 CST',
        source: 'mock_all_a',
        breadth: {
          total_listed: 5380,
          active_traded: 5342,
          up: 3420,
          down: 1710,
          flat: 212,
          limit_up: 74,
          limit_down: 4,
          total_amount_yuan: '1428000000000.00',
          total_amount_yi: '14280.0',
          avg_pct_chg: '+0.86',
          median_pct_chg: '+0.62',
        },
        indices: [
          { symbol: 'sh000001', name: '上证指数', price: '3382.45', pct_chg: '+0.68', amount_yi: '5620' },
          { symbol: 'sz399001', name: '深证成指', price: '10845.20', pct_chg: '+1.12', amount_yi: '8660' },
          { symbol: 'sz399006', name: '创业板指', price: '2268.90', pct_chg: '+1.85', amount_yi: '3820' },
          { symbol: 'sh000688', name: '科创50', price: '1042.15', pct_chg: '+2.34', amount_yi: '1650' },
        ],
        boards: [],
        histogram: [],
      },
      breadth: {
        quoted_count: 3191,
        up_count: 2100,
        down_count: 980,
        flat_count: 111,
        limit_up_count: 58,
        limit_down_count: 3,
        total_amount_yuan: '1285000000000.00',
        avg_pct_chg: '0.95',
        quote_session_date: '2026-12-06',
        latest_quote_at: nowIso,
        manifest_version: 42,
      },
      source_health_summary: { total_sources: 11, healthy_count: 10, degraded_count: 1, silent_warning_count: 0 },
      ext_quotes: [
        { symbol: 'IF2612', name: '沪深300期指', asset: 'index_future', price: '4120.40', prev_close: '4080.00', pct_chg: '0.99', quote_at: nowIso },
        { symbol: 'IM2612', name: '中证1000期指', asset: 'index_future', price: '6285.00', prev_close: '6190.00', pct_chg: '1.53', quote_at: nowIso },
      ],
      available_sectors: ['电子信息', '有色金属', '通信设备'],
      total_matched: items.length,
      items,
      latest_flashes: [
        {
          cluster_id: 'cl-1',
          headline: '新华社与巨潮交叉核验：算力基础设施建设提速，头部硬件订单饱满',
          verification_state: 'cross_verified',
          corroboration_count: 3,
          confidence_score: '0.92',
          sources: ['新华社财经', '巨潮公告', '财联社电报'],
          polarity: 'positive',
          affected_sectors: ['电子信息'],
          published_at: nowIso,
        },
      ],
      active_adjustments: [],
      recent_tape_events: [],
    });
  }

  if (method === 'GET' && path === '/v1/x/bf/live/quant-radar') {
    return okJson(meta, {
      generated_at: nowIso,
      as_of_date: '2026-12-06',
      stocks_scanned: 260,
      high_risk_count: 1,
      elevated_count: 0,
      opportunity_count: 1,
      summary_cn: '已识别 2 组高耦合量化龙头-伴生对：1 组低位共振机会，1 组高位防带崩提示。',
      stock_flags: {},
      pairs: [
        {
          leader_id: inst0.id,
          leader_symbol: inst0.symbol,
          leader_name: inst0.name,
          leader_pct_chg: '+3.11',
          leader_ret5_pct: '+9.4',
          leader_state: 'strong',
          leader_state_label: '龙头强势领涨',
          companion_id: inst2.id,
          companion_symbol: inst2.symbol,
          companion_name: inst2.name,
          companion_pct_chg: '-0.98',
          companion_ret5_pct: '+2.1',
          sector_name: '电子信息',
          same_sector: true,
          coupling_score: '78.4',
          same_day_corr: '0.81',
          lead_lag_corr: '0.42',
          downside_beta: '1.15',
          co_surge_days: 4,
          risk_level: 'opportunity',
          risk_label: '低位共振机会',
          quant_trigger: '龙头强势领涨，量化易触发伴生股补涨扫货',
          plain_advice: `龙头「${inst0.name}」强势走高，伴生股「${inst2.name}」近5日尚未透支，可关注低吸共振；紧盯龙头，转弱即离场。`,
        },
      ],
    });
  }

  if (method === 'GET' && path === '/v1/x/bf/live/evolution-diagnosis') {
    const mkRow = (id: string, name: string, sc: number, w: number, hold: number): HorizonStrategyEvalRow => ({
      strategy_code: id,
      voter_id: id,
      display_name: name,
      is_live_voter: true,
      adapted_weight_pct: w,
      metrics: {
        horizon_key: hold === 5 ? 'short' : hold === 15 ? 'swing' : 'long',
        hold_sessions: hold,
        sample_days: 180,
        trade_count: 32,
        raw_return_pct: 8.6,
        benchmark_return_pct: 4.5,
        excess_return_pct: 4.1,
        robust_return_pct: 3.8,
        ewma_return_pct: 4.2,
        omega_ratio: 1.56,
        sortino_ratio: 1.84,
        calmar_ratio: 1.42,
        max_drawdown_pct: 4.2,
        win_rate_pct: 58.2,
        shrinkage_factor: 0.91,
        objective_return_score: sc,
      },
      diagnosis: {
        diagnosis_code: 'effective',
        diagnosis_label_cn: '当前环境有效',
        root_cause_cn: '扣费净超额为正且回撤受控',
        action_code: 'keep',
        action_cn: '保持核心权重',
        weight_multiplier: 1.0,
      },
    });
    const mkH = (key: 'short' | 'swing' | 'long', label: string, hold: number): HorizonDiagnosisBucket => ({
      horizon_key: key,
      label_cn: label,
      hold_sessions: hold,
      eval_window_days: 180,
      ewma_half_life_days: 30,
      effective_count: 8,
      regime_mismatch_count: 2,
      strategy_degradation_count: 1,
      voter_weights: { fusion_static40_safe: 24.5, quant_leader_companion_guard: 20.0, etf_surge_tech_hardware: 18.5 },
      auto_adjustments: ['已按近窗口真实扣费收益自动重估三周期权重'],
      top_substitutes: [
        { strategy_code: 'pb_lowvol_anchor', display_name: '低波稳健锚定备选', robust_return_pct: 3.4, omega_ratio: 1.44, objective_return_score: 74.8 },
      ],
      strategies: [
        mkRow('fusion_static40_safe', '多因子稳健融合主策略', 82.4, 24.5, hold),
        mkRow('quant_leader_companion_guard', '反量化龙头伴生防带崩', 78.6, 20.0, hold),
        mkRow('etf_surge_tech_hardware', '宽基放量科技硬件轮动', 75.2, 18.5, hold),
      ],
    });
    const diag: EvolutionDiagnosisData = {
      ok: true,
      ready: true,
      generated_at_cst: '2026-12-06 09:00:00 CST',
      market_regime_code: 'structural_rotation',
      market_regime_label: '结构轮动',
      methodology_cn: '短线（5日）/ 波段（15日）/ 长线（40日）三周期严格独立回测、独立打分、独立分权。',
      auto_optimization_log: ['三周期独立打分完成，未发现策略退化降权事件'],
      horizons: {
        short: mkH('short', '短线（5日）', 5),
        swing: mkH('swing', '波段（15日）', 15),
        long: mkH('long', '长线（40日）', 40),
      },
    };
    return okJson(meta, diag);
  }

  if (method === 'GET' && path === '/v1/x/bf/live/llm-screener') {
    const llmData: LlmScreenerData = {
      ok: true,
      ready: true,
      status: 'ready',
      model: 'gpt-6-luna',
      generated_at_cst: '2026-12-06 09:15:00 CST',
      calls_used_today: 1,
      daily_cap: 6,
      market_view_cn: '当前处于结构性轮动窗口，优选业绩确定性强、量价承接顺畅且无高位抱团踩踏风险的科技与周期核心。',
      evaluations: [
        {
          symbol: inst0.symbol,
          display_name: inst0.name,
          instrument_id: inst0.id,
          sector_name: '电子信息',
          live_price: '24.85',
          pct_chg: '+3.11',
          verdict: 'strong_buy',
          verdict_label: '重点看好',
          risk_veto: false,
          deterministic_score: 86,
          holding_horizon: '5~15日',
          catalyst_thesis: '产业链景气度交叉验证，成交放量承接健康',
          crowd_and_quant_risk: '无异常拉萨席位或高位踩踏信号',
          entry_tactic: '24.30~25.00 分批低吸，不追高',
        },
      ],
    };
    return okJson(meta, llmData);
  }

  if (method === 'POST' && path === '/v1/x/bf/live/patrol/heal-now') {
    return okJson(meta, { overall_status: 'healthy', actions_taken: ['checked_quotes_freshness'] });
  }

  if (method === 'GET' && path === '/v1/x/bf/live/autonomy') {
    const autonomy: AutonomyOverviewData = {
      generated_at: nowIso,
      overall_status: 'healthy',
      session_clock: { phase: 'morning_continuous', label: '早盘实时交易', is_trading: true, is_live_quote_expected: true, as_of_cst: '2026-12-06 10:30:00 CST' },
      market_regime: {
        code: 'structural_rotation',
        label: '结构轮动',
        curve_gate_active: false,
        recommended_exposure_pct: '65%',
        summary: '系统运行正常',
        breadth_ma20_pct: '64.2',
        limit_up_count: 74,
        amount_ratio: '1.22',
      },
      etf_hardware_pulse: null,
      daily_attribution: null,
      closed_loop_stages: [
        { stage_id: 'ingest', title: '1. 全市场与多源数据采集', schedule: '盘中60s/20s快照 · 7×24快讯', status: 'ok', metric: '行情 5342 只 · 正常通道 10/11', last_run_at: nowIso },
        { stage_id: 'intel_raptor', title: '2. 实时快讯交叉核验与调权', schedule: '每日 08:30–22:00 每10分钟', status: 'ok', metric: '核验事件簇 12 · 实时调权 3 条', last_run_at: nowIso },
        { stage_id: 'regime_adapt', title: '3. 股市体制识别与权重自适应', schedule: '随发布与盘中体制实时计算', status: 'ok', metric: '结构轮动 · 建议仓位 65%', last_run_at: nowIso },
        { stage_id: 'arena_evolve', title: '4. 实证回测与策略进化', schedule: '工作日 20:35 + 周六 08:30', status: 'ok', metric: '实证 180 交易日 · 冠军 11', last_run_at: nowIso },
        { stage_id: 'patrol_heal', title: '5. 24×7 定时巡检与自动自愈', schedule: '全天每30分钟自动巡检', status: 'ok', metric: '已留存 12 次巡检记录 · 运行平稳', last_run_at: nowIso },
      ],
      checks: [
        { check_id: 'analysis_release', label: '每日选股榜单发布', status: 'ok', detail: '最新选股榜单已发布' },
        { check_id: 'live_quotes', label: '全市场实时行情采集', status: 'ok', detail: '全市场覆盖 5342 只股票' },
      ],
      recommendations: [],
      evolution_summary: {
        arena_season_id: 'season-2026-12',
        evaluation_basis: 'empirical_backtest_gips_v1',
        sessions_evaluated: 180,
        rounds_completed: 6,
        evaluated_at: nowIso,
        champions_count: 11,
        tier_counts: { champion_active: 11, candidate_shadow: 18 },
        discovery_evaluated_count: 24,
        discovery_admitted_count: 3,
        last_discovery_at: nowIso,
        regime_adaptation: {
          effective_regime_code: 'structural_rotation',
          regime_label: '结构轮动',
          curve_gate_active: false,
          recommended_exposure_pct: '65%',
          weight_source: 'empirical_swiss_arena',
          voters: [],
        },
      },
      source_health: {
        total_sources: 3,
        healthy_count: 3,
        runtime_healthy_count: 3,
        degraded_count: 0,
        silent_warning_count: 0,
        sources: [
          { source_id: 'tencent_qt', tier: 'tier1', runtime_state: 'healthy', freshness_state: 'current', last_success_at: nowIso },
          { source_id: 'cls_telegraph', tier: 'tier1', runtime_state: 'healthy', freshness_state: 'current', last_success_at: nowIso },
          { source_id: 'cninfo_announcements', tier: 'tier1', runtime_state: 'healthy', freshness_state: 'current', last_success_at: nowIso },
        ],
      },
      scheduled_tasks: [
        { name: 'Pulse3AllAMarket', state: 'Ready', last_result: 0, last_run: nowIso, next_run: '盘中每分钟自动执行' },
        { name: 'Pulse3AutonomyPatrol', state: 'Ready', last_result: 0, last_run: nowIso, next_run: '每30分钟自动执行' },
      ],
      latest_actions_taken: [],
      patrol_history: [
        {
          patrol_id: 'patrol-1',
          checked_at: nowIso,
          overall_status: 'healthy',
          market_regime_code: 'structural_rotation',
          ok_count: 5,
          warn_count: 0,
          fail_count: 0,
          actions_taken: [],
        },
      ],
    };
    return okJson(meta, autonomy);
  }

  if (method === 'GET' && path === '/v1/x/bf/live/seal-facts') {
    const id = q.get('instrument_id') ?? inst0.id;
    const sf: SealFactsData = {
      instrument_id: id,
      session_date: '2026-12-06',
      status: 'not_observed',
      fact: null,
      source: null,
      notes: ['合成演示样本：当前未触发涨停封板记录。'],
    };
    return okJson(meta, sf);
  }

  if (method === 'GET' && path.startsWith('/v1/x/bf/live/stock-deep-dive/')) {
    const id = decodeURIComponent(path.slice('/v1/x/bf/live/stock-deep-dive/'.length));
    const inst = instrumentById(id) ?? inst0;
    const dd: StockDeepDiveData = {
      generated_at: nowIso,
      instrument_id: inst.id,
      symbol: inst.symbol,
      display_name: inst.name,
      board_code: 'main',
      market_regime_label: '结构轮动',
      in_active_universe: true,
      order_card: {
        action_verdict: 'strong_priority',
        action_verdict_cn: '优先关注·逢低分批建仓',
        latest_price: '24.85',
        price_basis: 'live',
        price_basis_label_cn: '盘中实时行情',
        pct_chg: '+3.11',
        quote_time_cst: '2026-12-06 10:30:00 CST',
        initial_buy_low: '24.30',
        initial_buy_high: '25.00',
        pullback_add_price: '23.80',
        intraday_t_buy: '24.15',
        intraday_t_sell: '25.45',
        hard_stop_loss: '22.80',
        take_profit_1: '27.50',
        take_profit_2: '29.20',
        max_position_pct: '8%',
        holding_horizon_cn: '5~15个交易日',
        risk_vetoes: [],
        order_discipline_cn: '建议在 24.30 ~ 25.00 元区间分批挂单低吸；有效跌破 22.80 元坚决止损；反弹至 27.50 / 29.20 元分批兑现。',
      },
      orderbook_5: {
        has_data: true,
        bids: [
          { level: 1, price: 24.84, lots: 1280 },
          { level: 2, price: 24.83, lots: 960 },
        ],
        asks: [
          { level: 1, price: 24.85, lots: 740 },
          { level: 2, price: 24.86, lots: 820 },
        ],
        weibi_pct: 17.9,
        weibi_verdict_cn: '买盘主动承接占优',
      },
      valuation: { pe_ttm: 22.4, pb: 2.85, float_cap_yi: 520.0, total_cap_yi: 580.0 },
      consensus_summary: {
        bullish_strategy_count: 9,
        total_strategy_count: 11,
        consensus_level_cn: '多策略高度共振（强烈一致看好）',
        horizon_scores: {
          short: { horizon_key: 'short', label_cn: '短线（5日）', score: 84.5, rating_cn: '强烈看好', tone: 'strong_buy', description_cn: '微观承接顺畅' },
          swing: { horizon_key: 'swing', label_cn: '波段（15日）', score: 87.2, rating_cn: '强烈看好', tone: 'strong_buy', description_cn: '趋势中军领涨' },
          long: { horizon_key: 'long', label_cn: '长线（40日）', score: 81.0, rating_cn: '强烈看好', tone: 'strong_buy', description_cn: '低波稳健配置' },
          composite: { horizon_key: 'composite', label_cn: '综合优选', score: 86.4, rating_cn: '强烈看好', tone: 'strong_buy', description_cn: '三周期共振' },
        },
      },
      strategy_ratings: [
        {
          voter_id: 'fusion_static40_safe',
          display_name: '多因子稳健融合主策略',
          score: 88.2,
          rating_cn: '强烈看好',
          tone: 'strong_buy',
          weight_short_pct: 22.0,
          weight_swing_pct: 25.0,
          weight_long_pct: 28.0,
          weight_composite_pct: 24.5,
          strategy_health_cn: '有效',
          explanation_cn: '量价趋势、低波防雷与主力承接全面领先。',
        },
        {
          voter_id: 'quant_leader_companion_guard',
          display_name: '反量化龙头伴生防带崩',
          score: 83.6,
          rating_cn: '看好',
          tone: 'buy',
          weight_short_pct: 20.0,
          weight_swing_pct: 18.0,
          weight_long_pct: 12.0,
          weight_composite_pct: 18.5,
          strategy_health_cn: '有效',
          explanation_cn: '主线辨识度领先，无伴生股跟跌放大风险。',
        },
      ],
      technical: {
        technical_score: '85.2',
        capital_score: '82.0',
        news_score: '80.5',
        microstructure_score: '79.4',
        mtf_label_cn: '日周月多周期共振偏多',
        trend_cn: '多头排列，均线托举上行',
        cost_center_price: '23.60',
        value_area: '22.90 ~ 24.60 元',
        winner_ratio: '81.5%',
        volume_patterns: ['温和放量上攻'],
        rationale_cn: ['筹码单峰密集于 23.60 元附近，上方抛压较轻'],
      },
      capital_flow: {
        has_data: true,
        latest_main_text: '+1.42亿元',
        five_day_net_text: '+4.85亿元',
        inflow_days_of_5: 4,
        volume_ratio: '1.82',
        turnover_pct: '4.15%',
        rvol_20d: '1.65',
        verdict_cn: '增量主力资金持续净流入（大资金在拿货）',
        daily_history: [
          { trade_date: '2026-12-06', main_net_cny: 142000000, main_net_text: '+1.42亿元', super_large_net_cny: 98000000, super_large_text: '+9800.0万元', main_ratio_pct: 6.64 },
        ],
      },
      news_catalyst: {
        directive_cn: '利好消息加分',
        bull_points: ['新华社与巨潮交叉核验算力订单饱满'],
        bear_points: [],
        holding_plan_cn: '沿 5 日线滚动持有',
        verified_news: [
          {
            cluster_id: 'cl-1',
            headline: '新华社与巨潮交叉核验：算力基础设施建设提速，头部硬件订单饱满',
            verification_state: 'cross_verified',
            polarity: 'positive',
            sources: ['新华社财经', '巨潮公告'],
            published_at: nowIso,
            bull_bear_note: '主业景气度正面印证',
          },
        ],
      },
      sentiment_crowd: {
        crowd_verdict_cn: '健康温和（未过热）',
        total_posts: 184,
        dominant_session_cn: '盘中交易时段',
        summary_cn: '市场关注度稳步升温，尚未出现散户情绪一致过热拥挤。',
      },
      quant_contagion: {
        detected: false,
        role_cn: '独立主线龙头',
        bound_stock_name: null,
        bound_stock_symbol: null,
        risk_level: 'low',
        risk_label_cn: '低带崩风险',
        coupling_score: null,
        downside_beta: null,
        warning_cn: '未检测到高位量化崩盘联动风险。',
      },
      hot_money_seats: {
        has_lhb: false,
        latest_report_date: null,
        lhasa_buyer_count: 0,
        one_day_raider_count: 0,
        synergy_leader_count: 0,
        fake_institution_verdict_cn: '未上榜（常规资金主导）',
        fake_institution_reason: null,
        opponent_strategy_cn: '近30日未触发异常波动龙虎榜，以机构和趋势资金承接为主。',
        seats: [],
      },
      llm_review: {
        evaluated: true,
        model: 'gpt-6-luna',
        generated_at_cst: '2026-12-06 09:15:00 CST',
        verdict: 'strong_buy',
        verdict_label: '重点看好',
        risk_veto: false,
        deterministic_score: 86,
        holding_horizon: '5~15日',
        catalyst_thesis: '算力硬件景气度获多源官方公告交叉核验',
        crowd_and_quant_risk: '筹码健康，无高位抱团踩踏风险',
        entry_tactic: '24.30~25.00 分批低吸',
      },
    };
    return okJson(meta, dd);
  }

  return errorResponse(now, 404, 'NOT_FOUND', `mock bf/live route not found: ${path}`);
}
