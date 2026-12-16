/**
 * Real-Time Full-Market Stock-Picking Radar (/live).
 *
 * Fuses live 60s/20s full-market quote snapshots (quote_snapshots_60s, ~3,191 A-shares),
 * extended-hours futures/macro proxies (ext_quote_snapshots), Nexus 2026 orthogonal
 * stock picks & entry zones, RAPTOR real-time news tilts, multi-source verified flashes,
 * and SSE push ticks (/v1/x/bf/live/stream) into one live updating stock-picking workstation.
 */
import { useMutation } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../../../api/client';
import { Badge } from '../../../components/Badges';
import { WatchStar, stockHref } from '../../../components/Lists';
import { EmptyState, ErrorState, Loading, SectionTitle } from '../../../components/States';
import { useToast } from '../../../components/Toast';
import { useOptionalUpdatesStatus } from '../../../hooks/useUpdates';
import { handleTabListKeyDown } from '../../../lib/a11y';
import { fmtTime } from '../../../lib/format';
import { SECTOR_ROLE_TEXT } from '../nexus/api';
import { liveOps, useLiveScreener } from './api';
import { QuantContagionPanel } from './QuantContagionPanel';
import { wanYuan } from './SealClock';
import type { EntryZoneStatus, LivePreset, LiveScreenerParams, LiveTrack } from './types';
import './bf-live.css';

const TRACKS: Array<{ key: LiveTrack; label: string }> = [
  { key: 'composite', label: '综合优选总榜' },
  { key: 'short', label: '短线爆发' },
  { key: 'swing', label: '波段中军' },
  { key: 'long', label: '长线底仓' },
  { key: 'all_market', label: '全市场实时榜' },
];

const PRESETS: Array<{ key: LivePreset; label: string }> = [
  { key: 'all', label: '全部标的' },
  { key: 'tech_hardware', label: '科技硬件主线' },
  { key: 'watchlist', label: '★ 我的自选' },
  { key: 'in_entry_zone', label: '已入低吸区' },
  { key: 'limit_up_strong', label: '涨停/强势' },
  { key: 'volume_surge', label: '放量异动' },
  { key: 'raptor_catalyst', label: '消息面利好催化' },
  { key: 'watch_pool', label: '升温备选池' },
];

const SORT_OPTIONS: Array<{ value: NonNullable<LiveScreenerParams['sort_by']>; label: string }> = [
  { value: 'ensemble_score', label: '综合优选得分' },
  { value: 'pct_chg', label: '实时涨跌幅' },
  { value: 'amount_yuan', label: '实时成交额' },
  { value: 'volume_ratio', label: '实时量比' },
  { value: 'turnover_pct', label: '换手率' },
  { value: 'entry_distance_pct', label: '距低吸区最近' },
];

const DIRECTIVE_CN: Record<string, string> = {
  catalyst_boost: '利好消息加分',
  boost_conviction: '强势催化加分',
  risk_veto: '重大利空避雷',
  risk_haircut: '风险提示减分',
  neutral_watch: '消息中性观察',
  hold_watch: '保持观望',
};

const TAPE_KIND_CN: Record<string, string> = {
  limit_up: '涨停封板',
  limit_down: '跌停封死',
  board_break: '炸板开板',
  surge: '盘中急拉',
  plunge: '盘中急跌',
  volume_spike: '放量异动',
};

const ENTRY_ZONE_BADGE: Record<EntryZoneStatus, { label: string; tone: 'good' | 'warn' | 'bad' | 'neutral' }> = {
  in_zone: { label: '低吸区间内', tone: 'good' },
  near_zone: { label: '临近低吸区', tone: 'good' },
  below_zone: { label: '低于低吸下沿', tone: 'warn' },
  above_zone: { label: '高于低吸区间', tone: 'neutral' },
  below_stop: { label: '跌破止损线', tone: 'bad' },
  above_target: { label: '已达目标位', tone: 'good' },
  none: { label: '暂无区间', tone: 'neutral' },
};

function pctClass(v: string | null): string {
  if (!v) return 'ls-flat';
  const n = Number(v);
  if (!Number.isFinite(n) || Math.abs(n) < 0.005) return 'ls-flat';
  return n > 0 ? 'ls-up' : 'ls-down';
}

function fmtPct(v: string | null): string {
  if (!v) return '—';
  const n = Number(v);
  if (!Number.isFinite(n)) return '—';
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`;
}

function fmtYi(amountYuan: string | null): string {
  if (!amountYuan) return '—';
  const n = Number(amountYuan);
  if (!Number.isFinite(n)) return '—';
  if (n >= 1e12) return `${(n / 1e12).toFixed(2)} 万亿`;
  if (n >= 1e8) return `${(n / 1e8).toFixed(1)} 亿`;
  return wanYuan(amountYuan);
}

export function LiveScreenerPage() {
  const upd = useOptionalUpdatesStatus();
  const toast = useToast();
  const [track, setTrack] = useState<LiveTrack>('composite');
  const [preset, setPreset] = useState<LivePreset>('all');
  const [sector, setSector] = useState('');
  const [search, setSearch] = useState('');
  const [excludeSt, setExcludeSt] = useState(true);
  const [sortBy, setSortBy] = useState<NonNullable<LiveScreenerParams['sort_by']>>('ensemble_score');
  const [sortDir, setSortDir] = useState<'desc' | 'asc'>('desc');
  const [localAuto, setLocalAuto] = useState(true);

  const autoRefresh = upd ? upd.autoRefresh : localAuto;
  const toggleAuto = () => {
    if (upd) upd.setAutoRefresh(!upd.autoRefresh);
    else setLocalAuto((v) => !v);
  };

  const handleTrackChange = (next: LiveTrack) => {
    setTrack(next);
    if (next === 'all_market' && sortBy === 'ensemble_score') {
      setSortBy('pct_chg');
    } else if (next !== 'all_market' && sortBy === 'pct_chg') {
      setSortBy('ensemble_score');
    }
  };

  const [debouncedSearch, setDebouncedSearch] = useState(search);
  useEffect(() => {
    const trimmed = search.trim();
    if (!trimmed) {
      setDebouncedSearch('');
      return;
    }
    const timer = setTimeout(() => setDebouncedSearch(trimmed), 250);
    return () => clearTimeout(timer);
  }, [search]);

  const query = useLiveScreener(
    {
      track,
      preset,
      sector: sector || undefined,
      q: debouncedSearch || undefined,
      exclude_st: excludeSt,
      sort_by: sortBy,
      sort_dir: sortDir,
      limit: track === 'all_market' ? 100 : 60,
    },
    autoRefresh,
  );

  const refreshLive = useMutation({
    mutationFn: () => liveOps.refreshQuotes(false),
    onSuccess: (res) => {
      toast.push('good', res.data.refreshed ? `实时行情已刷新：${res.data.indices_count} 大指数 + ${res.data.quotes_count} 只核心标的` : '行情已在 5 秒内同步至最新');
      upd?.refreshAllNow();
      void query.refetch();
    },
    onError: (err) => {
      const msg = err instanceof ApiError ? err.message : '实时行情刷新失败，已尝试重新拉取';
      toast.push('bad', msg);
      upd?.refreshAllNow();
      void query.refetch();
    },
  });

  const d = query.data?.data;
  // Keep market context while the next query loads, but never label old rows with the new filters.
  const switching = query.isPlaceholderData || search.trim() !== debouncedSearch;
  const sectors = d?.available_sectors ?? [];
  const health = d?.source_health_summary;
  const allA = d?.all_a_market;
  const allAB = allA?.breadth ?? null;
  const breadth = d?.breadth;
  const dispQuoted = allAB ? allAB.active_traded : (breadth?.quoted_count ?? 0);
  const dispUp = allAB ? allAB.up : (breadth?.up_count ?? 0);
  const dispDown = allAB ? allAB.down : (breadth?.down_count ?? 0);
  const dispFlat = allAB ? allAB.flat : (breadth?.flat_count ?? 0);
  const dispLimitUp = allAB ? allAB.limit_up : (breadth?.limit_up_count ?? 0);
  const dispLimitDown = allAB ? allAB.limit_down : (breadth?.limit_down_count ?? 0);
  const dispAmount = allAB ? allAB.total_amount_yuan : (breadth?.total_amount_yuan ?? null);
  const dispAvgPct = allAB ? allAB.avg_pct_chg : (breadth?.avg_pct_chg ?? null);
  const totalCounted = Math.max(1, dispUp + dispDown + dispFlat);
  const upPct = (dispUp / totalCounted) * 100;
  const flatPct = (dispFlat / totalCounted) * 100;
  const downPct = (dispDown / totalCounted) * 100;

  return (
    <div className="page">
      <SectionTitle
        title="实时选股雷达 · 全市场行情与多战法优选"
        hint="概览覆盖沪深京 A 股，推荐池仅含可交易的主板标的。"
        right={
          <div className="chips">
            <Link className="btn btn-small" to="/market">全A大盘与防带崩雷达 →</Link>
            <Link className="btn btn-small" to="/nexus">五维选股中枢 →</Link>
            <button
              className={`btn btn-small ${autoRefresh ? 'btn-on' : ''}`}
              onClick={toggleAuto}
              aria-pressed={autoRefresh}
            >
              {autoRefresh ? '自动刷新：开' : '自动刷新：关'}
            </button>
            <button
              className="btn btn-small btn-on"
              onClick={() => refreshLive.mutate()}
              disabled={refreshLive.isPending || query.isFetching}
            >
              {refreshLive.isPending || query.isFetching ? '刷新中…' : '立即刷新实时行情'}
            </button>
          </div>
        }
      />

      {query.isLoading && !d && <Loading label="加载全市场实时行情与多战法优选榜…" />}

      {d && (
        <>
          {/* Live Market Pulse Header */}
          <section className="ls-hero" aria-label="市场实时脉搏与广度">
            <div className="ls-hero-top">
              <div className="chips">
                <Badge tone={d.session_clock.is_trading ? 'good' : 'neutral'}>
                  <span className={`ls-pulse-dot ${d.session_clock.is_trading ? '' : 'idle'}`} aria-hidden="true" />
                  {d.session_clock.label}
                </Badge>
                <Badge tone={upd?.streamState === 'live' ? 'good' : 'neutral'}>
                  {!autoRefresh ? '自动刷新已暂停' : upd?.streamState === 'live' ? '实时行情推送已连接' : '定时自动同步'}
                </Badge>
                {d.market_regime && (
                  <Badge tone={d.market_regime.curve_gate_active ? 'warn' : 'good'}>
                    当前行情：{d.market_regime.label} · 建议仓位上限 {d.market_regime.recommended_exposure_pct}
                  </Badge>
                )}
                {health && (
                  <Badge tone={!health.total_sources ? 'neutral' : health.healthy_count === health.total_sources ? 'good' : 'warn'}>
                    {health.total_sources ? `可用行情与资讯通道 ${health.healthy_count}/${health.total_sources}` : '通道状态未知'}
                  </Badge>
                )}
              </div>
              {dispQuoted > 0 && (
                <div className="small muted">
                  {allA?.quote_at_cst
                    ? `全A最新行情 ${allA.quote_at_cst.replace(' CST', '')} · 主板推荐池 ${d.breadth.quoted_count.toLocaleString()} 只`
                    : `行情基准日 ${d.breadth.quote_session_date ?? '—'} · 最新更新 ${fmtTime(d.breadth.latest_quote_at)}`}
                </div>
              )}
            </div>

            {allA && allA.indices && allA.indices.length > 0 && (
              <div className="ls-ext-strip" aria-label="六大核心指数实时行情" style={{ marginBottom: 8 }}>
                <span className="small muted">核心指数：</span>
                {allA.indices.map((ix) => (
                  <span key={ix.symbol} className="ls-ext-pill">
                    <b>{ix.name}</b>
                    <span>{ix.price ?? '—'}</span>
                    <span className={pctClass(ix.pct_chg)}>{fmtPct(ix.pct_chg)}</span>
                  </span>
                ))}
              </div>
            )}

            {allA?.futures_basis?.ready && (
              <div className="ls-ext-strip" aria-label="股指期货升贴水与外盘风向标" style={{ marginBottom: 8 }}>
                <span className="small muted">期指升贴水与外盘：</span>
                {allA.futures_basis.futures.map((f) => (
                  <span key={f.contract} className="ls-ext-pill" title={`${f.contract} 现价 ${f.price} vs 现货 ${f.spot_price}（${f.state_cn}）`}>
                    <b>{f.label}</b>
                    <span className={pctClass(f.pct_chg)}>{fmtPct(f.pct_chg)}</span>
                    <span className={pctClass(f.basis_pct)} style={{ fontSize: '0.82em' }}>
                      基差 {f.basis_pct ? `${Number(f.basis_pct) > 0 ? '+' : ''}${f.basis_pct}%` : '—'}
                    </span>
                  </span>
                ))}
                {allA.futures_basis.global_macro.map((m) => (
                  <span key={m.symbol} className="ls-ext-pill">
                    <b>{m.label}</b>
                    <span>{m.price ?? '—'}</span>
                    <span className={pctClass(m.pct_chg)}>{fmtPct(m.pct_chg)}</span>
                  </span>
                ))}
              </div>
            )}

            {dispQuoted > 0 ? (
              <div className="ls-metrics">
                <div className="ls-metric">
                  <div className="ls-metric-label">{allAB ? '全A大盘覆盖（含双创北交）' : '全市场覆盖'}</div>
                  <div className="ls-metric-val">{dispQuoted.toLocaleString()} 只</div>
                </div>
                <div className="ls-metric">
                  <div className="ls-metric-label">上涨 / 下跌 / 平盘</div>
                  <div className="ls-metric-val">
                    <span className="ls-up">{dispUp}</span>
                    {' / '}
                    <span className="ls-down">{dispDown}</span>
                    {' / '}
                    <span className="ls-flat">{dispFlat}</span>
                  </div>
                </div>
                <div className="ls-metric">
                  <div className="ls-metric-label">涨停 / 跌停</div>
                  <div className="ls-metric-val">
                    <span className="ls-up">{dispLimitUp}</span>
                    {' / '}
                    <span className="ls-down">{dispLimitDown}</span>
                  </div>
                </div>
                <div className="ls-metric">
                  <div className="ls-metric-label">{allAB ? '全A真实成交额' : '市场总成交额'}</div>
                  <div className="ls-metric-val">{fmtYi(dispAmount)}</div>
                </div>
                <div className="ls-metric">
                  <div className="ls-metric-label">全A等权均涨跌幅</div>
                  <div className={`ls-metric-val ${pctClass(dispAvgPct)}`}>{fmtPct(dispAvgPct)}</div>
                </div>
                <div className="ls-metric">
                  <div className="ls-metric-label">当前筛选命中</div>
                  <div className="ls-metric-val">{switching ? '筛选中…' : `${d.total_matched} 只`}</div>
                </div>
              </div>
            ) : (
              <div className="ls-unavailable" role="status">
                <strong>暂无盘中行情</strong>
                <span>涨跌分布和成交额暂不可用。下方仍可查看已有的选股结果。</span>
              </div>
            )}

            {dispQuoted > 0 && (
              <div className="ls-breadth-bar" role="img" aria-label={`涨跌分布：上涨 ${dispUp}，平盘 ${dispFlat}，下跌 ${dispDown}`}>
                <div className="ls-breadth-up" style={{ width: `${upPct}%` }} />
                <div className="ls-breadth-flat" style={{ width: `${flatPct}%` }} />
                <div className="ls-breadth-down" style={{ width: `${downPct}%` }} />
              </div>
            )}

            {allA && allA.boards && allA.boards.length > 0 && (
              <div className="ls-ext-strip" aria-label="分板块涨跌拆解" style={{ marginTop: 6 }}>
                <span className="small muted">分板块全景：</span>
                {allA.boards.map((b) => (
                  <span key={b.board} className="ls-ext-pill">
                    <b>{b.label}</b>
                    <span>{b.active}只</span>
                    <span className="ls-up">{b.up}↑</span>
                    <span className="ls-down">{b.down}↓</span>
                    <span className={pctClass(b.avg_pct_chg)}>{fmtPct(b.avg_pct_chg)}</span>
                  </span>
                ))}
              </div>
            )}

            {d.ext_quotes.length > 0 && (
              <div className="ls-ext-strip" aria-label="外盘与期指联动快照">
                <span className="small muted">期指/外盘联动：</span>
                {d.ext_quotes.map((eq) => (
                  <span key={eq.symbol} className="ls-ext-pill">
                    <b>{eq.name}</b>
                    <span>{eq.price ?? '—'}</span>
                    <span className={pctClass(eq.pct_chg)}>{fmtPct(eq.pct_chg)}</span>
                  </span>
                ))}
              </div>
            )}
          </section>

          {/* Broad-based ETF Volume Surge & Tech Hardware Resonance Monitor (E074/E089/E102) */}
          {d.etf_hardware_pulse && d.etf_hardware_pulse.etf_count > 0 && (() => {
            const ep = d.etf_hardware_pulse;
            const tone: 'good' | 'warn' | 'bad' | 'neutral' =
              ep.signal_code === 'panic_support_surge' || ep.signal_code === 'low_base_breakout'
                ? 'good'
                : ep.signal_code === 'high_level_chase_risk'
                  ? 'bad'
                  : ep.signal_code === 'elevated_surge_mixed' || ep.signal_code === 'elevated_watch'
                    ? 'warn'
                    : 'neutral';
            const cardCls =
              tone === 'good' ? 'ls-etf-card surge-good' : tone === 'bad' ? 'ls-etf-card surge-risk' : 'ls-etf-card';
            return (
              <section className={cardCls} aria-label="宽基ETF量能与科技硬件共振监控">
                <div className="ls-hero-top">
                  <div className="chips">
                    <Badge tone={tone}>{ep.signal_label}</Badge>
                    <span className="small muted">
                      7只核心宽基ETF · 基准日 {ep.session_date ?? '—'}
                    </span>
                  </div>
                  <div className="chips">
                    <button
                      className={`btn btn-small ${preset === 'tech_hardware' ? 'btn-on' : ''}`}
                      onClick={() => setPreset(preset === 'tech_hardware' ? 'all' : 'tech_hardware')}
                    >
                      {preset === 'tech_hardware' ? '已筛选科技硬件主线 ✓' : '一键筛选科技硬件主线 →'}
                    </button>
                  </div>
                </div>

                <div className="ls-etf-kpis">
                  <div className="ls-etf-kpi">
                    <div className="ls-metric-label">7只宽基ETF总成交</div>
                    <div className="ls-metric-val">
                      {fmtYi(ep.total_amount_yuan)}
                      {ep.volume_ratio && <span className="small muted"> ({ep.volume_ratio}x)</span>}
                    </div>
                  </div>
                  <div className="ls-etf-kpi">
                    <div className="ls-metric-label">20日中位数基准 ({ep.baseline_days}日)</div>
                    <div className="ls-metric-val">{fmtYi(ep.baseline_median_yuan)}</div>
                  </div>
                  <div className="ls-etf-kpi">
                    <div className="ls-metric-label">沪深300前20日涨幅</div>
                    <div className={`ls-metric-val ${pctClass(ep.hs300_ret20_pct)}`}>{fmtPct(ep.hs300_ret20_pct)}</div>
                  </div>
                  <div className="ls-etf-kpi">
                    <div className="ls-metric-label">科技硬件 ({ep.tech_hw_count}只) 均涨</div>
                    <div className={`ls-metric-val ${pctClass(ep.tech_hw_avg_pct)}`}>
                      {fmtPct(ep.tech_hw_avg_pct)}
                      {ep.tech_hw_up_ratio_pct && <span className="small muted"> · {ep.tech_hw_up_ratio_pct}%涨</span>}
                    </div>
                  </div>
                  <div className="ls-etf-kpi">
                    <div className="ls-metric-label">相对全A超额强弱</div>
                    <div className={`ls-metric-val ${pctClass(ep.tech_hw_excess_pct)}`}>{fmtPct(ep.tech_hw_excess_pct)}</div>
                  </div>
                </div>

                <div className="small" style={{ lineHeight: 1.45 }}>
                  <b>交易策略提示：</b>{ep.action_hint}
                </div>

                {ep.tech_hw_leaders.length > 0 && (
                  <div className="ls-etf-row">
                    <span className="small muted">科技硬件实时领涨：</span>
                    {ep.tech_hw_leaders.map((ld) => (
                      <Link key={ld.instrument_id} className="ls-leader-chip" to={stockHref(ld.instrument_id, d.release_id)}>
                        <b>{ld.display_name}</b>
                        <span className="mono muted">{ld.symbol}</span>
                        <span className={pctClass(ld.pct_chg)}>{fmtPct(ld.pct_chg)}</span>
                      </Link>
                    ))}
                  </div>
                )}

                {ep.etf_items.length > 0 && (
                  <div className="ls-etf-row">
                    <span className="small muted">宽基明细：</span>
                    {ep.etf_items.map((ef) => (
                      <span key={ef.symbol} className="ls-ext-pill">
                        <span>{ef.name}</span>
                        <span className={pctClass(ef.pct_chg)}>{fmtPct(ef.pct_chg)}</span>
                        <span className="muted">{fmtYi(ef.amount_yuan)}</span>
                      </span>
                    ))}
                  </div>
                )}

                <div className="small muted">{ep.empirical_note}</div>
              </section>
            );
          })()}
        </>
      )}

      {/* Interactive Screener Controls */}
      <section className="card ls-controls" aria-label="实时选股筛选条件">
        <div className="ls-filter-row">
          <div className="segmented" role="tablist" aria-label="选股赛道" onKeyDown={handleTabListKeyDown}>
            {TRACKS.map((t) => (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={track === t.key}
                tabIndex={track === t.key ? 0 : -1}
                className={track === t.key ? 'on' : ''}
                onClick={() => handleTrackChange(t.key)}
              >
                {t.label}
              </button>
            ))}
          </div>
          <div className="chips" role="group" aria-label="快速选股条件">
            {PRESETS.map((p) => (
              <button
                key={p.key}
                aria-pressed={preset === p.key}
                className={`btn btn-small ${preset === p.key ? 'btn-on' : ''}`}
                onClick={() => setPreset(p.key)}
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>

        <div className="ls-filter-row">
          <input
            className="ls-input"
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="实时搜索代码 / 股票名 / 板块…"
            aria-label="搜索股票或板块"
          />
          <select
            className="ls-select"
            value={sector}
            onChange={(e) => setSector(e.target.value)}
            aria-label="按板块筛选"
          >
            <option value="">全部板块 ({sectors.length})</option>
            {sectors.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
          <select
            className="ls-select"
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as NonNullable<LiveScreenerParams['sort_by']>)}
            aria-label="排序指标"
          >
            {SORT_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>按 {o.label}</option>
            ))}
          </select>
          <button
            className="btn btn-small"
            onClick={() => setSortDir((prev) => (prev === 'desc' ? 'asc' : 'desc'))}
            title="切换升序/降序"
          >
            {sortDir === 'desc' ? '降序 ↓' : '升序 ↑'}
          </button>
          <label className="small" style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            <input type="checkbox" checked={excludeSt} onChange={(e) => setExcludeSt(e.target.checked)} />
            剔除 ST / 风险警示
          </label>
          {(sector || search || preset !== 'all' || !excludeSt) && (
            <button
              className="btn btn-small btn-ghost"
              onClick={() => {
                setSector('');
                setSearch('');
                setPreset('all');
                setExcludeSt(true);
              }}
            >
              重置筛选
            </button>
          )}
        </div>
      </section>

      {query.error && (
        <ErrorState
          error={query.error}
          what={d ? `当前显示 ${fmtTime(d.generated_at)} 的结果，最新数据` : '实时选股雷达'}
          onRetry={() => void query.refetch()}
        />
      )}
      {d && (
        <>
          {/* Main Screener Table + Live Intel Rail */}
          <div className="ls-layout">
            <section className="card" aria-label="实时选股结果列表" aria-busy={switching}>
              <div className="ls-hero-top" style={{ marginBottom: 8 }}>
                <h3 style={{ margin: 0 }}>
                  {TRACKS.find((t) => t.key === track)?.label}
                  {!switching && `（显示 ${d.items.length} / 命中 ${d.total_matched} 只）`}
                </h3>
                <span className="small muted">点击股票名称直达 K线走势、筹码分布与盘中做T方案</span>
              </div>

              {switching ? (
                <Loading label="正在按新条件筛选…" />
              ) : d.items.length === 0 ? (
                <EmptyState>当前筛选条件下暂无符合条件的股票，可切换榜单或放宽快速筛选。</EmptyState>
              ) : (
                <div className="ls-table-wrap" tabIndex={0} role="region" aria-label="选股明细，可横向滚动">
                  <table className="ls-table">
                    <thead>
                      <tr>
                        <th>#</th>
                        <th>股票 / 板块</th>
                        <th className="ls-num">最新价</th>
                        <th className="ls-num">实时涨跌</th>
                        <th className="ls-num">量比 / 换手</th>
                        <th className="ls-num">成交额</th>
                        <th>参考低吸区间</th>
                        <th className="ls-num">综合评分</th>
                        <th>消息催化与防带崩提示</th>
                      </tr>
                    </thead>
                    <tbody>
                      {d.items.map((item) => {
                        const ez = ENTRY_ZONE_BADGE[item.entry_zone_status] ?? ENTRY_ZONE_BADGE.none;
                        return (
                          <tr key={item.instrument_id}>
                            <td className="mono muted">{item.rank}</td>
                            <td>
                              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                <WatchStar instrumentId={item.instrument_id} releaseId={d.release_id} />
                                <Link to={stockHref(item.instrument_id, d.release_id)}>
                                  <b>{item.display_name}</b> <span className="mono muted">{item.symbol}</span>
                                </Link>
                                {item.limit_status === 'limit_up' && <Badge tone="bad">涨停</Badge>}
                                {item.limit_status === 'near_limit_up' && <Badge tone="warn">冲板</Badge>}
                                {item.limit_status === 'limit_down' && <Badge tone="good">跌停</Badge>}
                              </div>
                              <div className="small muted" style={{ marginTop: 2 }}>
                                {item.sector_node ? (
                                  <Link to={`/sector/${encodeURIComponent(item.sector_node)}${d.release_id ? `?release=${d.release_id}` : ''}`}>
                                    {item.sector_name ?? item.sector_node}
                                  </Link>
                                ) : '—'}
                                {item.sector_role && item.sector_role !== 'member' ? ` · ${(SECTOR_ROLE_TEXT as Record<string, string>)[item.sector_role] ?? item.sector_role}` : ''}
                              </div>
                            </td>
                            <td className={`ls-num ${pctClass(item.pct_chg)}`}>
                              {item.live_price ?? '—'}
                            </td>
                            <td className={`ls-num ${pctClass(item.pct_chg)}`}>
                              {fmtPct(item.pct_chg)}
                            </td>
                            <td className="ls-num">
                              <div>{item.volume_ratio == null ? '—' : `${item.volume_ratio}x`}</div>
                              <div className="small muted">{item.turnover_pct ? `${item.turnover_pct}%` : '—'}</div>
                            </td>
                            <td className="ls-num">{wanYuan(item.amount_yuan)}</td>
                            <td>
                              <Badge tone={ez.tone}>
                                {item.entry_zone_status === 'none' && item.entry_low && item.entry_high && !item.live_price
                                  ? '等待报价' : ez.label}
                              </Badge>
                              {item.entry_low && item.entry_high && (
                                <div className="small muted mono" style={{ marginTop: 2 }}>
                                  {item.entry_low}~{item.entry_high}
                                  {item.entry_distance_pct ? ` (${Number(item.entry_distance_pct) > 0 ? '+' : ''}${item.entry_distance_pct}%)` : ''}
                                </div>
                              )}
                            </td>
                            <td className="ls-num">
                              {item.ensemble_score ? (
                                <>
                                  <b>{item.ensemble_score}</b>
                                  <div className="small muted">{item.voter_support_count}/{item.total_active_voters} 票</div>
                                </>
                              ) : (
                                <span className="muted">—</span>
                              )}
                            </td>
                            <td>
                              <div className="chips">
                                {item.raptor_tilt_bps && (
                                  <Badge tone={Number(item.raptor_tilt_bps) >= 0 ? 'good' : 'warn'}>
                                    消息面 {Number(item.raptor_tilt_bps) > 0 ? `+${item.raptor_tilt_bps}分` : `${item.raptor_tilt_bps}分`}
                                  </Badge>
                                )}
                                {item.risk_flags.map((rf) => (
                                  <Badge key={rf} tone={rf.includes('防带崩') ? 'bad' : 'warn'}>{rf}</Badge>
                                ))}
                                {item.tags.slice(0, 2).map((tg) => (
                                  <Badge key={tg} tone="neutral">{tg}</Badge>
                                ))}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            {/* Right Live Intelligence Rail */}
            <aside className="ls-rail" aria-label="实时快讯、消息加减分与盘口异动">
              <section className="card">
                <h3 style={{ marginTop: 0 }}>⚡ 多渠道核验实时快讯</h3>
                {d.latest_flashes.length === 0 ? (
                  <p className="small muted">暂无最新财经快讯，系统会在新消息到达后自动更新。</p>
                ) : (
                  <ul className="ls-feed-list">
                    {d.latest_flashes.slice(0, 6).map((fl) => {
                      const conf = Number(fl.confidence_score);
                      const confLabel = Number.isFinite(conf) ? ` · 可信度 ${Math.round(conf * 100)}%` : '';
                      const srcLabel = Number.isFinite(fl.corroboration_count) && fl.corroboration_count > 0
                        ? `${fl.corroboration_count}家媒体证实`
                        : '多源核验';
                      return (
                      <li key={fl.cluster_id} className="ls-feed-item">
                        <div className="chips" style={{ marginBottom: 4 }}>
                          <Badge tone={fl.verification_state === 'contradicted' ? 'bad' : fl.verification_state === 'single_source_flash' ? 'warn' : 'good'}>
                            {srcLabel}{confLabel}
                          </Badge>
                          <span className="small muted">{fmtTime(fl.published_at)}</span>
                        </div>
                        <div>{fl.headline}</div>
                      </li>
                      );
                    })}
                  </ul>
                )}
              </section>

              <section className="card">
                <h3 style={{ marginTop: 0 }}>🎯 实时消息面加减分提醒</h3>
                {d.active_adjustments.length === 0 ? (
                  <p className="small muted">当前暂无触发加减分的重大消息。</p>
                ) : (
                  <ul className="ls-feed-list">
                    {d.active_adjustments.slice(0, 5).map((adj) => (
                      <li key={adj.adjustment_id} className="ls-feed-item">
                        <div className="chips" style={{ marginBottom: 3 }}>
                          <Badge tone={adj.action_directive === 'risk_veto' ? 'bad' : adj.action_directive === 'catalyst_boost' ? 'good' : 'warn'}>
                            {DIRECTIVE_CN[adj.action_directive] ?? '消息调权'}（{Number(adj.tilt_bps) > 0 ? '+' : ''}{adj.tilt_bps}）
                          </Badge>
                        </div>
                        <div className="small">{adj.summary_note}</div>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section className="card">
                <h3 style={{ marginTop: 0 }}>📡 最新盘面异动播报</h3>
                {d.recent_tape_events.length === 0 ? (
                  <p className="small muted">当前非交易时段或暂无显著盘面异动。</p>
                ) : (
                  <ul className="ls-feed-list">
                    {d.recent_tape_events.slice(0, 6).map((ev) => (
                      <li key={ev.event_id} className="ls-feed-item">
                        <div className="chips">
                          <Badge tone="neutral">{TAPE_KIND_CN[ev.kind] ?? ev.kind}</Badge>
                          {ev.symbol && <span className="mono small">{ev.symbol}</span>}
                          <span className="small muted">{fmtTime(ev.recorded_at)}</span>
                        </div>
                        <div className="small" style={{ marginTop: 2 }}>{ev.summary}</div>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </aside>
          </div>

          <QuantContagionPanel compact />
        </>
      )}
    </div>
  );
}
