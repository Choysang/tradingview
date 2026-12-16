/** Wire types of the live lane (src/pulse/contracts/data/backfill_live.schema.json). Every figure is estimated from 60 s snapshots. */
import type { Resp } from '../../ext/a/types';

export type { Resp };
export interface SealSource { snapshot_id: string; content_hash: string; input_snapshot_id: string | null; available_at: string | null }
export interface SealClockBucket { clock: string; first_seal_count: number; cumulative_count: number; cumulative_ratio: string | null }
export interface SealClockData {
  session_date: string; estimation: 'estimated_from_60s_snapshots'; policy_version: string; clock_basis: 'Asia/Shanghai'; bucket_minutes: number;
  buckets: SealClockBucket[]; sealed_ever_count: number; touched_limit_count: number; sealed_at_close_count: number; broken_count_total: number;
  instruments_observed: number; source: SealSource; notes: string[];
}
export interface SealFact {
  instrument_id: string; code: string; name: string | null; session_date: string; limit_up: string | null; snapshots_in_window: number; touched_limit: boolean;
  first_seal_at: string | null; last_seal_at: string | null; broken_count: number; sealed_at_close: boolean | null; close_seal_order_amount_cny: string | null;
  first_seal_uncertainty_seconds: number | null; max_gap_seconds: number | null; estimation: 'estimated_from_60s_snapshots'; policy_version: string;
}
export interface SealFactsData {
  instrument_id: string; session_date: string | null; status: 'ok' | 'not_observed' | 'no_dataset'; fact: SealFact | null; source: SealSource | null; notes: string[];
}

export type LiveTrack = 'composite' | 'short' | 'swing' | 'long' | 'all_market';
export type LivePreset = 'all' | 'in_entry_zone' | 'limit_up_strong' | 'volume_surge' | 'raptor_catalyst' | 'watch_pool' | 'tech_hardware' | 'watchlist';
export type LimitStatus = 'limit_up' | 'near_limit_up' | 'limit_down' | 'normal' | 'unknown';
export type EntryZoneStatus = 'in_zone' | 'near_zone' | 'below_zone' | 'above_zone' | 'below_stop' | 'above_target' | 'none';

export interface SessionClock {
  phase: string;
  label: string;
  is_trading: boolean;
  is_live_quote_expected: boolean;
  as_of_cst: string;
}

export interface MarketBreadth {
  quoted_count: number;
  up_count: number;
  down_count: number;
  flat_count: number;
  limit_up_count: number;
  limit_down_count: number;
  total_amount_yuan: string | null;
  avg_pct_chg: string | null;
  quote_session_date: string | null;
  latest_quote_at: string | null;
  manifest_version: number | null;
}

export interface ExtQuoteItem {
  symbol: string;
  name: string;
  asset: string;
  price: string | null;
  prev_close: string | null;
  pct_chg: string | null;
  quote_at: string | null;
}

export interface SourceHealthSummary {
  total_sources: number;
  healthy_count: number;
  degraded_count: number;
  silent_warning_count: number;
}

export interface LiveQuoteItem {
  instrument_id: string;
  symbol: string;
  display_name: string;
  price: string | null;
  prev_close: string | null;
  pct_chg: string | null;
  open: string | null;
  high: string | null;
  low: string | null;
  amount_yuan: string | null;
  turnover_pct: string | null;
  volume_ratio: string | null;
  limit_status: LimitStatus;
  quote_at: string | null;
  freshness_state: 'current' | 'stale' | 'unknown';
}

export interface LiveQuotesBatchData {
  session_clock: SessionClock;
  quote_session_date: string | null;
  latest_quote_at: string | null;
  manifest_version: number | null;
  items: LiveQuoteItem[];
}

export interface LiveScreenerItem {
  rank: number;
  instrument_id: string;
  symbol: string;
  display_name: string;
  sector_node: string | null;
  sector_name?: string | null;
  sector_role: string;
  pool_state: string | null;
  live_price: string | null;
  prev_close: string | null;
  pct_chg: string | null;
  open_price: string | null;
  high_price: string | null;
  low_price: string | null;
  limit_status: LimitStatus;
  amount_yuan: string | null;
  float_cap: string | null;
  turnover_pct: string | null;
  volume_ratio: string | null;
  quote_at: string | null;
  ensemble_score: string | null;
  voter_support_count: number;
  total_active_voters: number;
  entry_low: string | null;
  entry_high: string | null;
  stop_loss: string | null;
  target_price: string | null;
  entry_zone_status: EntryZoneStatus;
  entry_distance_pct: string | null;
  raptor_tilt_bps: string | null;
  raptor_directive: string | null;
  tags: string[];
  risk_flags: string[];
  catalyst_summary: string;
}

export interface LiveTapeEventItem {
  event_id: string;
  recorded_at: string | null;
  kind: string;
  symbol: string;
  summary: string;
}

export interface EtfHardwareLeader {
  instrument_id: string;
  symbol: string;
  display_name: string;
  price: string | null;
  pct_chg: string | null;
}

export interface EtfHardwareItem {
  symbol: string;
  name: string;
  price: string | null;
  pct_chg: string | null;
  amount_yuan: string | null;
}

export interface EtfHardwarePulse {
  session_date: string | null;
  signal_code:
    | 'panic_support_surge'
    | 'low_base_breakout'
    | 'high_level_chase_risk'
    | 'elevated_surge_mixed'
    | 'elevated_watch'
    | 'normal'
    | 'awaiting_baseline';
  signal_label: string;
  is_surge: boolean;
  etf_count: number;
  total_amount_yuan: string | null;
  baseline_median_yuan: string | null;
  baseline_days: number;
  volume_ratio: string | null;
  etf_avg_pct: string | null;
  hs300_ret20_pct: string | null;
  tech_hw_count: number;
  tech_hw_up_ratio_pct: string | null;
  tech_hw_avg_pct: string | null;
  tech_hw_excess_pct: string | null;
  tech_hw_leaders: EtfHardwareLeader[];
  etf_items: EtfHardwareItem[];
  action_hint: string;
  empirical_note: string;
}

export interface AllAIndexItem {
  symbol: string;
  code: string;
  name: string;
  price: string | null;
  change: string | null;
  pct_chg: string | null;
  amount_yi: string | null;
  quote_at_cst: string | null;
}

export interface AllABoardSummary {
  board: 'main' | 'chinext' | 'star' | 'bse';
  label: string;
  total: number;
  active: number;
  up: number;
  down: number;
  flat: number;
  limit_up: number;
  limit_down: number;
  amount_yi: string;
  avg_pct_chg: string | null;
}

export interface QuantContagionPair {
  leader_id: string;
  leader_symbol: string;
  leader_name: string;
  leader_pct_chg: string;
  leader_ret5_pct: string;
  leader_state: 'cracking' | 'overheated' | 'strong' | 'consolidating';
  leader_state_label: string;
  companion_id: string;
  companion_symbol: string;
  companion_name: string;
  companion_pct_chg: string;
  companion_ret5_pct: string;
  sector_name: string;
  same_sector: boolean;
  coupling_score: string;
  same_day_corr: string;
  lead_lag_corr: string;
  downside_beta: string;
  co_surge_days: number;
  risk_level: 'high' | 'elevated' | 'opportunity' | 'watch';
  risk_label: string;
  quant_trigger: string;
  plain_advice: string;
}

export interface QuantContagionRadarData {
  pairs: QuantContagionPair[];
  high_risk_count: number | null;
  elevated_count: number | null;
  opportunity_count: number | null;
  summary_cn: string;
  as_of_date: string | null;
  generated_at: string | null;
  stocks_scanned?: number;
  error?: boolean;
  error_type?: string;
}

export interface AllAMarketPulseData {
  ready?: boolean;
  schema_version?: string;
  fetched_at_utc?: string;
  fetched_at_cst?: string;
  quote_at_cst?: string;
  source?: string;
  session_clock?: SessionClock;
  recommend_scope_note?: string;
  indices: AllAIndexItem[];
  breadth: {
    total_listed: number;
    active_traded: number;
    up: number;
    down: number;
    flat: number;
    limit_up: number;
    limit_down: number;
    total_amount_yuan: string;
    total_amount_yi: string;
    avg_pct_chg: string | null;
    median_pct_chg: string | null;
  } | null;
  boards: AllABoardSummary[];
  histogram: Array<{ label: string; count: number }>;
  top_turnover: Array<{ code: string; name: string; board_label: string; price: number; pct_chg: number | null; amount_yi: number | null }>;
  top_gainers: Array<{ code: string; name: string; board_label: string; price: number; pct_chg: number | null; amount_yi: number | null }>;
  futures_basis?: {
    ready: boolean;
    session_date?: string | null;
    futures: Array<{
      contract: string;
      label: string;
      spot_label: string;
      price: string | null;
      pct_chg: string | null;
      spot_price: string | null;
      basis_points: string | null;
      basis_pct: string | null;
      state_cn: string;
      quote_at: string | null;
    }>;
    global_macro: Array<{
      symbol: string;
      label: string;
      price: string | null;
      pct_chg: string | null;
      quote_at: string | null;
    }>;
    im_basis_pct?: number | null;
    im_pct_chg?: number | null;
    summary_cn: string;
  } | null;
}

export interface LiveScreenerData {
  generated_at: string;
  release_id: string | null;
  decision_as_of: string | null;
  track: LiveTrack;
  preset: LivePreset;
  session_clock: SessionClock;
  market_regime: {
    code: string;
    label: string;
    curve_gate_active: boolean;
    recommended_exposure_pct: string;
    summary: string;
  } | null;
  etf_hardware_pulse?: EtfHardwarePulse | null;
  all_a_market?: AllAMarketPulseData | null;
  breadth: MarketBreadth;
  source_health_summary: SourceHealthSummary;
  ext_quotes: ExtQuoteItem[];
  available_sectors: string[];
  total_matched: number;
  items: LiveScreenerItem[];
  latest_flashes: Array<{
    cluster_id: string;
    headline: string;
    verification_state: string;
    corroboration_count: number;
    confidence_score: string;
    sources: string[];
    polarity: string;
    affected_sectors: string[];
    published_at: string | null;
  }>;
  active_adjustments: Array<{
    adjustment_id: string;
    target_scope: string;
    target_key: string;
    tilt_bps: string;
    action_directive: string;
    llm_model_used: string | null;
    summary_note: string;
    available_at: string | null;
  }>;
  recent_tape_events: LiveTapeEventItem[];
}

export interface LiveScreenerParams {
  track?: LiveTrack;
  preset?: LivePreset;
  sector?: string;
  q?: string;
  exclude_st?: boolean;
  sort_by?: 'ensemble_score' | 'pct_chg' | 'amount_yuan' | 'volume_ratio' | 'turnover_pct' | 'entry_distance_pct';
  sort_dir?: 'desc' | 'asc';
  limit?: number;
}

export interface AutonomyCheckItem {
  check_id: string;
  label: string;
  status: 'ok' | 'warn' | 'fail';
  detail: string;
}

export interface AutonomyStageItem {
  stage_id: string;
  title: string;
  schedule: string;
  status: 'ok' | 'warn' | 'fail';
  metric: string;
  last_run_at: string | null;
}

export interface RegimeVoterBreakdown {
  voter_id: string;
  display_name: string;
  base_share_pct: string;
  regime_multiplier: string;
  adapted_share_pct: string;
  direction: 'boosted' | 'dampened' | 'neutral';
}

export interface AutonomyPatrolRecord {
  patrol_id: string;
  checked_at: string;
  overall_status: 'healthy' | 'attention' | 'degraded';
  market_regime_code: string;
  ok_count: number;
  warn_count: number;
  fail_count: number;
  actions_taken: string[];
}

export interface DailyAttribution {
  tracked_books: Array<{
    account_id: string;
    book_key: string;
    label: string;
    trade_date: string;
    nav_cny: string | null;
    cash_cny: string | null;
    cumulative_return_pct: string | null;
    holdings_count: number;
  }>;
  fusion_book: {
    latest_date: string | null;
    sessions: number;
    nav: string | null;
    gate_weight: string | null;
    curve_gate_active: boolean;
    cumulative_return_pct: string | null;
  } | null;
  forward_ic: {
    resolved_count: number;
    latest_session: string | null;
    latest_rank_ic: string | null;
    latest_top_decile_excess_pct: string | null;
  };
  recent_pick_tracking: Array<{
    decision_date: string;
    eval_date: string;
    top10_open_to_close_pct: string;
    market_open_to_close_pct: string;
    excess_pct: string;
    beat_market_count: number;
    evaluated_count: number;
  }>;
  alert_summary: {
    active_rules: number;
    alerts_7d: number;
    watchlist_members: number;
  };
}

export interface AutonomyOverviewData {
  generated_at: string;
  overall_status: 'healthy' | 'attention' | 'degraded';
  session_clock: SessionClock;
  market_regime: {
    code: string;
    label: string;
    curve_gate_active: boolean;
    recommended_exposure_pct: string;
    summary: string;
    breadth_ma20_pct: string | null;
    limit_up_count: number | null;
    amount_ratio: string | null;
  };
  etf_hardware_pulse?: EtfHardwarePulse | null;
  daily_attribution?: DailyAttribution | null;
  closed_loop_stages: AutonomyStageItem[];
  checks: AutonomyCheckItem[];
  recommendations: string[];
  evolution_summary: {
    arena_season_id: string;
    evaluation_basis: string;
    sessions_evaluated: number;
    rounds_completed: number;
    evaluated_at: string | null;
    champions_count: number;
    tier_counts: Record<string, number>;
    discovery_evaluated_count: number;
    discovery_admitted_count: number;
    last_discovery_at: string | null;
    regime_adaptation: {
      effective_regime_code: string;
      regime_label: string;
      curve_gate_active: boolean;
      recommended_exposure_pct: string;
      weight_source: string;
      voters: RegimeVoterBreakdown[];
    };
  };
  source_health: {
    total_sources: number;
    healthy_count: number;
    runtime_healthy_count: number;
    degraded_count: number;
    silent_warning_count: number;
    sources: Array<{
      source_id: string;
      tier: string;
      runtime_state: string;
      freshness_state: string;
      last_success_at: string | null;
    }>;
  };
  scheduled_tasks: Array<{
    name: string;
    state: string;
    last_result: number | null;
    last_run: string | null;
    next_run: string | null;
    limit?: string | null;
  }>;
  latest_actions_taken: string[];
  patrol_history: AutonomyPatrolRecord[];
}

export interface DeepDiveHorizonScore {
  horizon_key: 'short' | 'swing' | 'long' | 'composite';
  label_cn: string;
  score: number | null;
  rating_cn: string;
  tone: string;
  description_cn: string;
  weight_source?: string | null;
}

export interface DeepDiveStrategyRating {
  voter_id: string;
  display_name: string;
  score: number;
  rating_cn: string;
  tone: string;
  weight_short_pct: number;
  weight_swing_pct: number;
  weight_long_pct: number;
  weight_composite_pct: number;
  strategy_health_cn: string;
  explanation_cn: string;
}

export interface StockDeepDiveData {
  generated_at: string;
  instrument_id: string;
  symbol: string;
  display_name: string;
  board_code: string | null;
  market_regime_label: string;
  in_active_universe: boolean;
  consensus_summary: {
    bullish_strategy_count: number;
    total_strategy_count: number;
    consensus_level_cn: string;
    horizon_scores: Record<'short' | 'swing' | 'long' | 'composite', DeepDiveHorizonScore>;
  };
  strategy_ratings: DeepDiveStrategyRating[];
  order_card: {
    action_verdict: string;
    action_verdict_cn: string;
    latest_price: string | null;
    price_basis?: 'live' | 'previous_close' | 'missing';
    price_basis_label_cn?: string;
    pct_chg: string | null;
    quote_time_cst: string | null;
    initial_buy_low: string | null;
    initial_buy_high: string | null;
    pullback_add_price: string | null;
    intraday_t_buy: string | null;
    intraday_t_sell: string | null;
    hard_stop_loss: string | null;
    take_profit_1: string | null;
    take_profit_2: string | null;
    max_position_pct: string;
    holding_horizon_cn: string;
    risk_vetoes: string[];
    order_discipline_cn: string;
  };
  orderbook_5?: {
    has_data: boolean;
    bids: Array<{ level: number; price: number; lots: number }>;
    asks: Array<{ level: number; price: number; lots: number }>;
    weibi_pct: number | null;
    weibi_verdict_cn: string;
  };
  valuation?: {
    pe_ttm: number | null;
    pb: number | null;
    total_cap_yi: number | null;
    float_cap_yi: number | null;
  };
  technical: {
    technical_score: string | null;
    capital_score: string | null;
    news_score: string | null;
    microstructure_score: string | null;
    mtf_label_cn: string;
    trend_cn: string;
    cost_center_price: string | null;
    value_area: string;
    winner_ratio: string | null;
    volume_patterns: string[];
    rationale_cn: string[];
  };
  capital_flow: {
    has_data: boolean;
    verdict_cn: string;
    latest_main_text: string;
    five_day_net_text: string;
    inflow_days_of_5: number;
    volume_ratio: string | null;
    turnover_pct: string | null;
    rvol_20d: string | null;
    daily_history: Array<{
      trade_date: string;
      main_net_cny: number | null;
      main_net_text: string;
      super_large_net_cny: number | null;
      super_large_text: string;
      main_ratio_pct: number | null;
    }>;
  };
  news_catalyst: {
    directive_cn: string;
    bull_points: string[];
    bear_points: string[];
    holding_plan_cn: string | null;
    verified_news: Array<{
      cluster_id: string;
      headline: string;
      verification_state: string;
      polarity: string;
      sources: string[];
      published_at: string | null;
      bull_bear_note: string;
    }>;
  };
  sentiment_crowd: {
    crowd_verdict_cn: string;
    total_posts: number;
    dominant_session_cn: string;
    summary_cn: string;
  };
  quant_contagion: {
    detected: boolean;
    role_cn: string;
    bound_stock_name: string | null;
    bound_stock_symbol: string | null;
    risk_level: string;
    risk_label_cn: string;
    coupling_score: string | null;
    downside_beta: string | null;
    warning_cn: string;
  };
  hot_money_seats: {
    has_lhb: boolean;
    latest_report_date: string | null;
    lhasa_buyer_count: number;
    one_day_raider_count: number;
    synergy_leader_count: number;
    fake_institution_verdict_cn: string;
    fake_institution_reason: string | null;
    opponent_strategy_cn: string;
    seats: Array<{
      seat_name: string;
      side: string;
      side_cn: string;
      net_amount_text: string;
      persona_label: string;
      style_summary: string;
      next_day_t1_behavior: string;
      medium_term_5d_behavior: string;
      counter_tactic: string;
    }>;
  };
  llm_review: {
    evaluated: boolean;
    model: string;
    generated_at_cst: string | null;
    verdict: string | null;
    verdict_label: string;
    risk_veto: boolean;
    deterministic_score: number | null;
    holding_horizon: string | null;
    catalyst_thesis: string;
    crowd_and_quant_risk: string;
    entry_tactic: string;
  };
}

export interface HorizonStrategyEvalRow {
  strategy_code: string;
  voter_id: string | null;
  display_name: string;
  is_live_voter: boolean;
  adapted_weight_pct: number | null;
  metrics: {
    horizon_key: string;
    hold_sessions: number;
    sample_days: number;
    trade_count: number;
    raw_return_pct: number | null;
    benchmark_return_pct: number | null;
    excess_return_pct: number | null;
    robust_return_pct: number | null;
    ewma_return_pct: number | null;
    omega_ratio: number | null;
    sortino_ratio: number | null;
    calmar_ratio: number | null;
    max_drawdown_pct: number | null;
    win_rate_pct: number | null;
    shrinkage_factor: number | null;
    objective_return_score: number | null;
  };
  diagnosis: {
    diagnosis_code: 'effective' | 'market_regime_mismatch' | 'strategy_degradation';
    diagnosis_label_cn: string;
    root_cause_cn: string;
    action_code: string;
    action_cn: string;
    weight_multiplier: number;
  };
}

export interface HorizonDiagnosisBucket {
  horizon_key: 'short' | 'swing' | 'long';
  label_cn: string;
  hold_sessions: number;
  eval_window_days: number;
  ewma_half_life_days: number;
  effective_count: number;
  regime_mismatch_count: number;
  strategy_degradation_count: number;
  voter_weights: Record<string, number>;
  auto_adjustments: string[];
  top_substitutes: Array<{
    strategy_code: string;
    display_name: string;
    robust_return_pct: number | null;
    omega_ratio: number | null;
    objective_return_score: number | null;
  }>;
  strategies: HorizonStrategyEvalRow[];
}

export interface EvolutionDiagnosisData {
  ok: boolean;
  ready: boolean;
  message?: string;
  generated_at_cst?: string;
  market_regime_code?: string;
  market_regime_label?: string;
  methodology_cn?: string;
  auto_optimization_log: string[];
  horizons: Partial<Record<'short' | 'swing' | 'long', HorizonDiagnosisBucket>>;
}

export interface LlmScreenerEvalItem {
  instrument_id: string | null;
  symbol: string;
  display_name: string;
  sector_name: string;
  live_price: string | null;
  pct_chg: string | null;
  verdict: string;
  verdict_label: string;
  risk_veto: boolean;
  deterministic_score: number | null;
  holding_horizon: string;
  catalyst_thesis: string;
  crowd_and_quant_risk: string;
  entry_tactic: string;
}

export interface LlmScreenerData {
  ok: boolean;
  ready?: boolean;
  status?: string;
  detail?: string;
  message?: string;
  model: string;
  available_models?: string[];
  configured_models?: string[];
  generated_at_cst?: string;
  market_regime?: string;
  market_view_cn?: string;
  calls_used_today: number;
  daily_cap: number;
  evaluations: LlmScreenerEvalItem[];
}

export interface SiteUserInfo {
  username: string;
  display_name: string;
  role: 'admin' | 'member';
  role_label_cn: string;
  is_admin: boolean;
  enabled: boolean;
  created_at: string | null;
  updated_at: string | null;
  last_login_at: string | null;
}

export interface SiteMeData extends SiteUserInfo {
  permissions_cn: string[];
}

export interface AdminUsersListData {
  users: SiteUserInfo[];
  min_password_len: number;
}

export interface AdminUserMutationData {
  ok: boolean;
  user?: SiteUserInfo;
  deleted?: SiteUserInfo;
  generated_password?: string | null;
  message: string;
}
