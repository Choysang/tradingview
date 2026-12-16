/**
 * 市场总览 (PEX01 / PEX09): sentiment thermometer, market vitals, limit ladder with promotion, seal clock (declared gap),
 * breadth histogram, theme resonance, growth-streak strip, regime banner and the live event tape.
 * Every number is an artifact of the pinned release (pulse.market_today); this page formats, it never recomputes.
 * The thermometer is a descriptive, uncalibrated gauge and says so.
 */
import { useMutation } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { ApiError } from '../../../api/client';
import { Badge } from '../../../components/Badges';
import { MetaStrip } from '../../../components/MetaStrip';
import { ReleaseBar } from '../../../components/ReleaseBar';
import { EmptyState, ErrorState, Loading, SectionTitle } from '../../../components/States';
import { useToast } from '../../../components/Toast';
import { useReleaseSelection } from '../../../hooks/useRelease';
import { fmtInt } from '../../../lib/format';
import { liveOps, useFullAMarketPulse } from '../../bf/live/api';
import { QuantContagionPanel } from '../../bf/live/QuantContagionPanel';
import type { AllAMarketPulseData } from '../../bf/live/types';
import { SealClockCard } from '../../bf/live/SealClock';
import { BearBanner } from '../../bf/fillm/BearBanner';
import { CrowdPanel } from '../../bf/fillm/CrowdPanel';
import { VITAL_QUERY, growthQuery, screenHref } from '../../bf/board/screenLink';
import './ext-a.css';
import { Bars, Gauge, Sparkline, num, pctText } from './charts';
import { STREAM_LABEL, useMarketToday, usePanel, useReleaseStream } from './hooks';
import { TapePanel } from './TapePanel';
import type { Breadth, GrowthStrip, Ladder, Regime, Themes, Thermometer, Vitals } from './types';

const bigWan = (v: string | null | undefined): string => {
  const n = num(v);
  return n == null ? '—' : n >= 1e8 ? `${(n / 1e8).toFixed(0)} 亿` : `${(n / 1e4).toFixed(0)} 万`;
};

function Mood({ t }: { t: Thermometer }) {
  const score = num(t.score);
  const edges = t.bands.map((b) => b.upper);
  return (
    <section className="card ea-mood" aria-label="情绪温度计">
      <div className="ea-head"><h3>情绪温度计</h3><Badge tone="warn" title={t.version}>未校准</Badge><span className="muted small">会话 {t.session}</span></div>
      <div className="ea-mood-main">
        <div className="ea-score mono" aria-hidden="true">{score == null ? '—' : score.toFixed(1)}</div>
        <div>
          <b className="ea-word">{t.band?.word ?? '无法计算'}</b>
          <p className="muted small">{t.band?.hint ?? `缺少组成项：${t.missing_components.join('、')}；不补 0。`}</p>
          {t.trend_word && <p className="small">近 5 日 {t.trend_word}（{pctText(t.trend_delta_5d, 1, true).replace('%', ' 分')}）</p>}
        </div>
      </div>
      <Gauge score={score} edges={edges} words={t.bands.map((b) => b.word)} />
      <Sparkline label="情绪分近 60 日" values={t.history.map((h) => num(h.score))} />
      <details className="small">
        <summary>权重与组成项（旧站声明，未经校准，仅作描述）</summary>
        <table className="table">
          <thead><tr><th>组成项</th><th>权重</th><th>当前值</th></tr></thead>
          <tbody>
            {Object.entries(t.weights).map(([k, w]) => (
              <tr key={k}><td>{{ limit_ratio: '涨停占比', breadth: '涨跌广度', height: '连板高度', seal_quality: '封板质量' }[k] ?? k}</td><td className="mono">{w}</td><td className="mono">{t.components[k] ?? '缺失'}</td></tr>
            ))}
          </tbody>
        </table>
        <p className="muted">版本 {t.version}。分值不是预测，也没有经过结果检验。</p>
      </details>
    </section>
  );
}

export function VitalsTiles({ v }: { v: Vitals }) {
  // links: tiles whose idea the screen language can express open /screen with a question; the others carry no link
  const tile = (label: string, value: string, note?: string, tone?: string, links: Array<{ q: string; text: string }> = []) => (
    <div className="card ea-tile"><div className="muted small">{label}</div><div className={`ea-tile-v mono ${tone ?? ''}`}>{value}</div>{note && <div className="small muted">{note}</div>}
      {links.map((l) => <Link key={l.q} className="bd-link" to={screenHref({ q: l.q })} title={`在筛选中查看：${l.q}`}>{l.text}</Link>)}
    </div>
  );
  const maxQ = VITAL_QUERY.maxHeight(v.max_height);
  const none = (n: number | null) => (n == null ? '—' : fmtInt(n));
  return (
    <section aria-label="市场体征">
      <div className="ea-tiles">
        {tile('涨停', none(v.limit_up), `封板率 ${pctText(v.seal_rate_pct, 1, false)}`, 'up', [{ q: VITAL_QUERY.limitUp, text: '在筛选中查看 →' }])}
        {tile('炸板', none(v.broken), '触及涨停价但收盘未封住（筛选暂不支持炸板）', 'down')}
        {tile('跌停', none(v.limit_down))}
        {tile('最高连板', v.max_height == null ? '—' : `${v.max_height} 板`, v.max_height_stocks.map((s) => s.name).join('、'), undefined, maxQ ? [{ q: maxQ, text: '在筛选中查看 →' }] : [])}
        {tile('昨日涨停溢价', pctText(v.premium.close_pct), `开盘 ${pctText(v.premium.open_pct)} · 样本 ${v.premium.sample_count}`)}
        {tile('成交额（估算）', bigWan(v.volume.amount_estimate_cny), v.volume.ratio_vs_20d_mean ? `量比近 20 日均 ${v.volume.ratio_vs_20d_mean}` : '近 20 日均量不足', undefined)}
        {tile('上涨 / 下跌', `${fmtInt(v.up)} / ${fmtInt(v.down)}`, `平盘 ${fmtInt(v.flat)}`, undefined, [{ q: VITAL_QUERY.up, text: '看上涨' }, { q: VITAL_QUERY.down, text: '看下跌' }])}
      </div>
      <p className="muted small">
        统计范围：沪深主板，{fmtInt(v.coverage.observed)}/{v.coverage.expected_instruments == null ? '?' : fmtInt(v.coverage.expected_instruments)} 只有当日日线；
        {v.coverage.limit_unverifiable > 0 && `${v.coverage.limit_unverifiable} 只缺少已核实的涨跌停规则，不计入涨停统计；`}
        成交额为“股数×收盘价”估算（日线没有成交额字段）。
      </p>
    </section>
  );
}

function LadderView({ l }: { l: Ladder }) {
  return (
    <section className="card" aria-label="连板天梯">
      <div className="ea-head"><h3>连板天梯</h3><span className="muted small">会话 {l.session}</span></div>
      {l.rungs.length === 0 ? <EmptyState>当日没有涨停。</EmptyState> : (
        <table className="table ea-ladder">
          <thead><tr><th>梯队</th><th>封住</th><th>炸板</th><th>晋级率</th><th>代表股</th></tr></thead>
          <tbody>
            {l.rungs.map((r) => (
              <tr key={r.streak}>
                <td><b>{r.label}</b></td>
                <td className="mono up">{r.sealed_count}</td>
                <td className="mono down">{r.broken_count}</td>
                <td className="mono">
                  {r.promotion == null ? <span className="muted">—</span> : r.promotion.rate_pct == null ? '无可评估样本'
                    : <span title={`昨日 ${r.promotion.from_streak} 板共 ${r.promotion.frozen_count} 只，晋级 ${r.promotion.promoted}，今日无行情 ${r.promotion.missing}（不计失败）`}>{pctText(r.promotion.rate_pct, 1, false)}（{r.promotion.promoted}/{r.promotion.frozen_count - r.promotion.missing}）</span>}
                </td>
                <td className="small">{r.sealed.slice(0, 5).map((s) => s.name).join('、')}{r.broken.length > 0 && <span className="muted"> ｜炸板：{r.broken.slice(0, 3).map((s) => s.name).join('、')}</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="muted small">{l.note}</p>
    </section>
  );
}

function ThemesView({ t, releaseId }: { t: Themes; releaseId: string | null }) {
  return (
    <section className="card" aria-label="题材共振">
      <div className="ea-head"><h3>题材共振</h3><Badge tone="warn" title={t.version}>未校准</Badge></div>
      {t.themes.length === 0 ? <EmptyState>暂无可排序的板块。</EmptyState> : (
        <ol className="ea-themes">
          {t.themes.map((x) => (
            <li key={x.node_id}>
              <Link to={`/sector-detail?node=${encodeURIComponent(x.node_id)}${releaseId ? `&release=${releaseId}` : ''}`}><b>{x.name}</b></Link>
              <span className="mono">强度 {x.strength}</span>
              <span className="small muted">涨停 {x.limit_up} · 3连阳+ {x.growth_streak_ge3} · 均涨 {pctText(x.avg_pct)} · 龙头 {x.leader.name}</span>
            </li>
          ))}
        </ol>
      )}
      <p className="muted small">强度 = {t.formula}（旧站规则，未经校准，仅作描述）。</p>
    </section>
  );
}

export function GrowthView({ g }: { g: GrowthStrip }) {
  return (
    <section className="card" aria-label="连阳梯度">
      <div className="ea-head"><h3>连阳梯度</h3><span className="muted small">3 连阳及以上 {fmtInt(g.ge3_total)} 只</span></div>
      <div className="ea-growth">
        {g.buckets.map((b) => (
          <Link key={b.streak} className="ea-growth-cell" to={screenHref({ q: growthQuery(b.streak) })}
            title={`在筛选中查看：${growthQuery(b.streak)}（筛选只支持“至少 N 连阳”）\n${b.top.map((s) => `${s.name} ${pctText(s.pct)}`).join('\n')}`}>
            <div className="mono ea-growth-n">{fmtInt(b.count)}</div><div className="small muted">{b.label}</div>
          </Link>
        ))}
      </div>
      <p className="muted small">{g.definition}</p>
    </section>
  );
}

function RegimeBanner({ r }: { r: Regime }) {
  if (!r.available || !r.current) return <section className="card"><h3>市场周期</h3><EmptyState>缺少指数日线，无法判定（{r.reason}）。</EmptyState></section>;
  const c = r.current;
  return (
    <section className="card ea-regime-banner" aria-label="当前市场周期">
      <div className="ea-head"><h3>当前市场周期</h3><span className="muted small">{c.date}（指数数据截至 {r.index?.through}{r.index?.fallback ? `，使用 ${r.index.name} 代替中证全指` : ''}）</span><span className="grow" /><Link to="/regime">查看时间线 →</Link></div>
      <p className="ea-regime-label"><b>{c.label}</b></p>
      <ul className="small">{c.explanation.map((s) => <li key={s}>{s}</li>)}</ul>
    </section>
  );
}

function LiveAllAPulseCard({ pulse, onRefresh, refreshing }: { pulse: AllAMarketPulseData; onRefresh: (fullA: boolean) => void; refreshing: boolean }) {
  const b = pulse.breadth;
  const pctTone = (v: string | null) => {
    const n = num(v);
    if (n == null || Math.abs(n) < 0.005) return '';
    return n > 0 ? 'up' : 'down';
  };
  return (
    <section className="card" aria-label="全A实时大盘全景" style={{ borderLeft: '3px solid var(--accent, #2563eb)' }}>
      <div className="ea-head" style={{ flexWrap: 'wrap', gap: 8 }}>
        <h3>全A 实时大盘全景（沪深京 5,500+ 只）</h3>
        <Badge tone={pulse.session_clock?.is_trading ? 'good' : 'neutral'}>{pulse.session_clock?.label ?? '实时快照'}</Badge>
        <span className="muted small">行情时间：{(pulse.quote_at_cst ?? pulse.fetched_at_cst ?? '—').replace(' CST', '')}</span>
        <span className="grow" />
        <button className="btn btn-small btn-on" onClick={() => onRefresh(false)} disabled={refreshing}>
          {refreshing ? '刷新中…' : '立即刷新实时行情'}
        </button>
        <button className="btn btn-small" onClick={() => onRefresh(true)} disabled={refreshing} title="在后台全量扫描沪深京 5,500+ 只股票并更新分板块广度（约60秒）">
          刷新全A 5,500+广度
        </button>
      </div>

      {pulse.indices.length > 0 && (
        <div className="ea-tiles" style={{ marginTop: 8 }}>
          {pulse.indices.map((ix) => (
            <div key={ix.symbol} className="card ea-tile">
              <div className="muted small">{ix.name} <span className="mono">{ix.code}</span></div>
              <div className={`ea-tile-v mono ${pctTone(ix.pct_chg)}`}>{ix.price ?? '—'}</div>
              <div className={`small mono ${pctTone(ix.pct_chg)}`}>
                {ix.pct_chg ? `${ix.pct_chg}%` : '—'}{ix.amount_yi ? ` · ${ix.amount_yi}亿` : ''}
              </div>
            </div>
          ))}
        </div>
      )}

      {b && (
        <>
          <div className="ea-tiles" style={{ marginTop: 10 }}>
            <div className="card ea-tile"><div className="muted small">全A 活跃/挂牌</div><div className="ea-tile-v mono">{fmtInt(b.active_traded)} / {fmtInt(b.total_listed)}</div><div className="small muted">含主板/创业板/科创板/北交所</div></div>
            <div className="card ea-tile"><div className="muted small">全A 上涨 / 下跌</div><div className="ea-tile-v mono"><span className="up">{fmtInt(b.up)}</span> / <span className="down">{fmtInt(b.down)}</span></div><div className="small muted">平盘 {fmtInt(b.flat)}</div></div>
            <div className="card ea-tile"><div className="muted small">全A 涨停 / 跌停</div><div className="ea-tile-v mono"><span className="up">{fmtInt(b.limit_up)}</span> / <span className="down">{fmtInt(b.limit_down)}</span></div><div className="small muted">按板块10%/20%/30%/ST口径</div></div>
            <div className="card ea-tile"><div className="muted small">全A 真实总成交额</div><div className="ea-tile-v mono">{Number(b.total_amount_yi) >= 10000 ? `${(Number(b.total_amount_yi) / 10000).toFixed(2)} 万亿` : `${b.total_amount_yi} 亿`}</div><div className="small muted">均涨 {b.avg_pct_chg ?? '—'}% · 中位 {b.median_pct_chg ?? '—'}%</div></div>
          </div>

          {pulse.boards.length > 0 && (
            <div style={{ overflowX: 'auto', marginTop: 10 }}>
              <table className="table">
                <thead>
                  <tr><th>板块</th><th className="num">活跃/总数</th><th className="num">上涨</th><th className="num">下跌</th><th className="num">涨停</th><th className="num">跌停</th><th className="num">成交额</th><th className="num">均涨跌</th></tr>
                </thead>
                <tbody>
                  {pulse.boards.map((bd) => (
                    <tr key={bd.board}>
                      <td><b>{bd.label}</b></td>
                      <td className="num mono">{fmtInt(bd.active)}/{fmtInt(bd.total)}</td>
                      <td className="num mono up">{fmtInt(bd.up)}</td>
                      <td className="num mono down">{fmtInt(bd.down)}</td>
                      <td className="num mono up">{fmtInt(bd.limit_up)}</td>
                      <td className="num mono down">{fmtInt(bd.limit_down)}</td>
                      <td className="num mono">{bd.amount_yi} 亿</td>
                      <td className={`num mono ${pctTone(bd.avg_pct_chg)}`}>{bd.avg_pct_chg ? `${bd.avg_pct_chg}%` : '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {pulse.histogram.length > 0 && (
            <div style={{ marginTop: 10 }}>
              <Bars bins={pulse.histogram} label="全A 5,500+ 涨跌幅分布" />
            </div>
          )}
        </>
      )}
      {pulse.recommend_scope_note && <p className="muted small" style={{ marginTop: 8 }}>{pulse.recommend_scope_note}</p>}
    </section>
  );
}

export function MarketPage() {
  const toast = useToast();
  const rel = useReleaseSelection();
  const rid = rel.effectiveReleaseId;
  const stream = useReleaseStream();
  const pulseQ = useFullAMarketPulse(true);
  const refreshPulse = useMutation({
    mutationFn: (fullA: boolean) => liveOps.refreshQuotes(fullA),
    onSuccess: (res, fullA) => {
      toast.push('good', fullA
        ? (res.data.full_a_refresh_started ? '已触发全A 5,500+ 广度后台刷新（约60秒后自动更新），6大指数已立即更新' : '全A广度正在冷却/更新中，6大指数已同步至最新')
        : `6 大指数与核心行情已刷新至最新（${res.data.indices_count} 指数 + ${res.data.quotes_count} 只个股）`);
      void pulseQ.refetch();
    },
    onError: (err) => toast.push('bad', err instanceof ApiError ? err.message : '实时行情刷新失败，请稍后重试'),
  });
  const today = useMarketToday(rid);
  const data = today.data?.data;
  const th = usePanel<Thermometer>(data, 'thermometer');
  const vi = usePanel<Vitals>(data, 'vitals');
  const la = usePanel<Ladder>(data, 'ladder');
  const br = usePanel<Breadth>(data, 'breadth');
  const tm = usePanel<Themes>(data, 'themes');
  const gr = usePanel<GrowthStrip>(data, 'growth_strip');
  const rg = usePanel<Regime>(data, 'regime');
  const stale = today.data?.meta.freshness_state === 'stale';
  const noComponent = !!data && data.state.length === 0;
  return (
    <div className="page ea-page">
      <ReleaseBar rel={rel} displayedReleaseId={today.data?.meta.release_id} />
      <SectionTitle title="市场总览 · 全A实时大盘与盘后深度复盘" hint="顶部展示沪深京全A 5,500+ 只实时大盘全景与 6 大指数（盘中每 5 分钟自动更新、支持一键即时刷新）；下方为每日收盘后固化的主板连板天梯与题材共振分析。"
        right={<Badge tone={stream === 'open' ? 'good' : 'neutral'}>{STREAM_LABEL[stream]}</Badge>} />
      {pulseQ.data?.data && (
        <LiveAllAPulseCard
          pulse={pulseQ.data.data}
          onRefresh={(fullA) => refreshPulse.mutate(fullA)}
          refreshing={refreshPulse.isPending || pulseQ.isFetching}
        />
      )}
      <QuantContagionPanel />
      {!rid && <Loading />}
      {today.isLoading && <Loading />}
      {today.error && <ErrorState error={today.error} what="市场总览" onRetry={() => void today.refetch()} />}
      {today.data && <MetaStrip meta={today.data.meta} title="市场总览" />}
      {stale && <p className="flag flag-warn" role="alert">这是旧发布包（已被取代、已过期或数据过旧），下面的内容不是当前分析。</p>}
      {noComponent && <EmptyState>该发布包没有市场状态组件，无法显示市场总览。</EmptyState>}
      <BearBanner regime={rg.body} />
      {th.body && <Mood t={th.body} />}
      {vi.body && <VitalsTiles v={vi.body} />}
      <div className="ea-two">
        {la.body && <LadderView l={la.body} />}
        <SealClockCard sessionDate={th.body?.session} releaseId={rid ?? null}
          missingNote={data?.capability_gaps.filter((g) => g.reason_code === 'NO_INTRADAY_SEAL_TIMES').map((g) => g.requirement)[0]} />
      </div>
      {br.body && (
        <section className="card" aria-label="涨跌分布">
          <div className="ea-head"><h3>涨跌分布</h3><span className="muted small">站上 20 日线 {pctText(br.body.above_ma20.pct, 1, false)}（{fmtInt(br.body.above_ma20.count)}/{fmtInt(br.body.above_ma20.of)}）</span></div>
          <Bars bins={br.body.bins} label="涨跌幅分布，11 档" />
          {br.body.pct_unverifiable > 0 && <p className="muted small">{br.body.pct_unverifiable} 只因前收缺失或涨跌幅超出板块限制（除权等）未计入分布。</p>}
        </section>
      )}
      <div className="ea-two">
        {tm.body && <ThemesView t={tm.body} releaseId={rel.pinnedReleaseId} />}
        {gr.body && <GrowthView g={gr.body} />}
      </div>
      {rg.body && <RegimeBanner r={rg.body} />}
      <CrowdPanel releaseId={rid ?? null} />
      <TapePanel />
      {data && data.capability_gaps.length > 0 && (
        <details className="small card">
          <summary>数据缺口与口径说明（{data.capability_gaps.length}）</summary>
          <ul>{data.capability_gaps.map((g) => <li key={g.reason_code}><span className="mono">{g.reason_code}</span> {g.requirement}</li>)}</ul>
        </details>
      )}
    </div>
  );
}
