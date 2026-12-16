/**
 * Plain-Chinese Quant Leader <-> Companion Co-Movement & Crash Contagion Radar.
 *
 * Helps everyday investors "think one layer deeper than quant bots": identifies which
 * active emotion leaders are tightly coupled with companion/sympathy stocks, warns in
 * plain language when a cracking leader risks triggering algorithmic dump contagion.
 */
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Badge } from '../../../components/Badges';
import { stockHref } from '../../../components/Lists';
import { EmptyState, ErrorState, Loading } from '../../../components/States';
import { useQuantContagionRadar } from './api';
import './bf-live.css';

const RISK_TONE: Record<string, 'bad' | 'warn' | 'good' | 'neutral'> = {
  high: 'bad',
  elevated: 'warn',
  opportunity: 'good',
  watch: 'neutral',
};

const STATE_TONE: Record<string, 'bad' | 'warn' | 'good' | 'neutral'> = {
  cracking: 'bad',
  overheated: 'warn',
  strong: 'good',
  consolidating: 'neutral',
};

function pctCls(v: string): string {
  const n = Number(v);
  if (!Number.isFinite(n) || Math.abs(n) < 0.005) return 'ls-flat';
  return n > 0 ? 'ls-up' : 'ls-down';
}

export function QuantContagionPanel({ compact = false }: { compact?: boolean }) {
  const q = useQuantContagionRadar();
  const [filter, setFilter] = useState<'all' | 'high' | 'opportunity'>('all');
  const d = q.data?.data;

  if (q.isLoading && !d) {
    return (
      <section className="card" aria-label="量化龙头伴生防带崩雷达">
        <Loading label="正在扫描全市场情绪龙头与伴生股的量化联动关系…" />
      </section>
    );
  }
  if (q.error && !d) {
    return (
      <section className="card" aria-label="量化龙头伴生防带崩雷达异常" style={{ marginBottom: 14 }}>
        <ErrorState error={q.error} what="量化联动雷达读取失败" onRetry={() => void q.refetch()} />
      </section>
    );
  }
  if (!d) return null;

  const allPairs = d.pairs ?? [];
  const filtered = allPairs.filter((p) => {
    if (filter === 'high') return p.risk_level === 'high' || p.risk_level === 'elevated';
    if (filter === 'opportunity') return p.risk_level === 'opportunity';
    return true;
  });
  const shown = compact ? filtered.slice(0, 6) : filtered;

  const isDegraded = Boolean(d.error) || (d.high_risk_count === null && d.elevated_count === null && d.opportunity_count === null);
  const highRiskCount = d.high_risk_count;
  const elevatedCount = d.elevated_count;
  const opportunityCount = d.opportunity_count;
  const warnSum = highRiskCount !== null && elevatedCount !== null ? highRiskCount + elevatedCount : null;

  return (
    <section className="card" aria-label="量化龙头与伴生股联动防带崩雷达" style={{ marginBottom: 14 }}>
      <div className="ls-hero-top" style={{ marginBottom: 8 }}>
        <div>
          <h3 style={{ margin: 0 }}>
            量化联动与防带崩雷达（龙头 ↔ 伴生股）
          </h3>
          <div className="small muted">
            想多一层看穿量化条件单：情绪龙头拉升时量化会顺手扫伴生股，一旦龙头炸板或冲高回落，量化几秒内就会把伴生股一起砸崩。
          </div>
        </div>
        <div className="chips">
          {isDegraded && <Badge tone="bad">雷达扫描异常（数据缺失）</Badge>}
          {highRiskCount != null && highRiskCount > 0 && <Badge tone="bad">高危防带崩 {highRiskCount} 组</Badge>}
          {elevatedCount != null && elevatedCount > 0 && <Badge tone="warn">高位分歧戒备 {elevatedCount} 组</Badge>}
          {opportunityCount != null && opportunityCount > 0 && <Badge tone="good">低位共振机会 {opportunityCount} 组</Badge>}
          {!compact && !isDegraded && (
            <div className="segmented" role="group" aria-label="筛选量化联动类型">
              <button className={filter === 'all' ? 'on' : ''} onClick={() => setFilter('all')}>全部 ({allPairs.length})</button>
              <button className={filter === 'high' ? 'on' : ''} onClick={() => setFilter('high')}>防带崩避坑 ({warnSum ?? '—'})</button>
              <button className={filter === 'opportunity' ? 'on' : ''} onClick={() => setFilter('opportunity')}>低位共振 ({opportunityCount ?? '—'})</button>
            </div>
          )}
          {compact && (
            <Link className="btn btn-small" to="/market">查看完整防带崩雷达 →</Link>
          )}
        </div>
      </div>

      <div
        className={isDegraded ? 'notice notice-warn' : (highRiskCount != null && highRiskCount > 0) ? 'notice notice-warn' : 'notice notice-info'}
        style={{ marginBottom: 10 }}
      >
        <b>{isDegraded ? '状态提醒：' : '盘面结论：'}</b>
        <span>{d.summary_cn}</span>
        {isDegraded && (
          <button type="button" className="btn btn-small" onClick={() => void q.refetch()}>
            重新扫描
          </button>
        )}
        {d.as_of_date && (
          <span className="small muted" style={{ marginLeft: 8 }}>
            （基于近20日全市场活跃股扫描 · 统计至 {d.as_of_date}）
          </span>
        )}
      </div>

      {isDegraded ? null : shown.length === 0 ? (
        <EmptyState>当前筛选条件下暂无需要提示的龙头与伴生股联动对。</EmptyState>
      ) : (
        <div className="ls-table-wrap">
          <table className="ls-table">
            <thead>
              <tr>
                <th>预警结论</th>
                <th>情绪龙头（看谁脸色）</th>
                <th>伴生跟风股（谁会被联动）</th>
                <th>所属板块</th>
                <th className="ls-num">联动紧密度</th>
                <th className="ls-num">跟跌放大倍数</th>
                <th>大白话应对建议</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((p) => (
                <tr key={`${p.leader_symbol}-${p.companion_symbol}`}>
                  <td>
                    <Badge tone={RISK_TONE[p.risk_level] ?? 'neutral'}>{p.risk_label}</Badge>
                  </td>
                  <td>
                    <div>
                      <Link to={stockHref(p.leader_id, null)} style={{ fontWeight: 600 }}>
                        {p.leader_name}
                      </Link>{' '}
                      <span className="small muted mono">{p.leader_symbol}</span>
                    </div>
                    <div className="small" style={{ marginTop: 2 }}>
                      <span className={pctCls(p.leader_pct_chg)}>当日 {p.leader_pct_chg}%</span>
                      <span className="muted"> · 5日 {p.leader_ret5_pct}%</span>{' '}
                      <Badge tone={STATE_TONE[p.leader_state] ?? 'neutral'}>{p.leader_state_label}</Badge>
                    </div>
                  </td>
                  <td>
                    <div>
                      <Link to={stockHref(p.companion_id, null)} style={{ fontWeight: 600 }}>
                        {p.companion_name}
                      </Link>{' '}
                      <span className="small muted mono">{p.companion_symbol}</span>
                    </div>
                    <div className="small" style={{ marginTop: 2 }}>
                      <span className={pctCls(p.companion_pct_chg)}>当日 {p.companion_pct_chg}%</span>
                      <span className="muted"> · 5日 {p.companion_ret5_pct}%</span>
                    </div>
                  </td>
                  <td className="small">{p.sector_name}</td>
                  <td className="ls-num">
                    <b>{p.coupling_score} 分</b>
                    <div className="small muted">同频 {p.co_surge_days} 次</div>
                  </td>
                  <td className="ls-num">
                    <b>{p.downside_beta} 倍</b>
                  </td>
                  <td className="small" style={{ maxWidth: 360, lineHeight: 1.45 }}>
                    <div><b>{p.quant_trigger}</b></div>
                    <div className="muted">{p.plain_advice}</div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
