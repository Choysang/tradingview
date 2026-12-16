/**
 * Self-Evolution & Regime Adaptation Control Hub (/evolution).
 *
 * Shows how Pulse dynamically adapts strategy voter weights to the current A-share market regime
 * & 20-day NAV risk gate, and embeds the empirical Swiss-Glicko2 Arena + AlphaPROBE 5-Gate discovery.
 */
import { Link } from 'react-router-dom';
import { Badge } from '../../../components/Badges';
import { ErrorState, Loading, SectionTitle } from '../../../components/States';
import { fmtTime } from '../../../lib/format';
import { plainEvalSource, plainRegimeCode } from '../../../lib/plainChinese';
import { SwissArenaView } from '../nexus/ArenaAndPapersPanel';
import { EvolutionDiagnosisPanel } from './EvolutionDiagnosisPanel';
import { QuantContagionPanel } from './QuantContagionPanel';
import { useAutonomyOverview } from './api';
import './bf-live.css';

const DIR_BADGE = {
  boosted: { label: '顺应行情 · 加重话语权 ↑', tone: 'good' as const },
  dampened: { label: '暂不合拍 · 降低话语权 ↓', tone: 'warn' as const },
  neutral: { label: '保持基准权重', tone: 'neutral' as const },
};

export function EvolutionHubPage() {
  const q = useAutonomyOverview();
  const d = q.data?.data;
  const evo = d?.evolution_summary;
  const adp = evo?.regime_adaptation;

  return (
    <div className="page">
      <SectionTitle
        title="策略自动进化与三周期独立调优"
        hint="分别查看短线（5 日）、波段（15 日）和长线（40 日）的回测与权重变化。管理员可选择已配置的模型复核候选股。"
        right={
          <div className="chips">
            <Link className="btn btn-small" to="/playbooks">全部经典战法</Link>
            <Link className="btn btn-small" to="/papers">论文方法落地清单</Link>
            <Link className="btn btn-small" to="/lab/batch">批量对比</Link>
            <button className="btn btn-small" onClick={() => void q.refetch()} disabled={q.isFetching}>
              {q.isFetching ? '同步中…' : '刷新状态'}
            </button>
          </div>
        }
      />

      {q.isLoading && !d && <Loading label="正在读取策略权重与回测结果…" />}
      {q.error && !d && <ErrorState error={q.error} what="策略进化总控" onRetry={() => void q.refetch()} />}

      {d && evo && adp && (
        <>
          <section className="ls-hero" aria-label="当前大盘环境与进化概况">
            <div className="ls-hero-top">
              <div>
                <div className="eyebrow">看大盘冷暖 · 自动切换攻守战法</div>
                <h2 style={{ margin: '2px 0' }}>{d.market_regime.label}</h2>
                <div className="small muted">{d.market_regime.summary}</div>
              </div>
              <div className="chips">
                <Badge tone={d.market_regime.curve_gate_active ? 'warn' : 'good'}>
                  {d.market_regime.curve_gate_active ? '20日净值防线已收紧' : '20日净值防线正常'}
                </Badge>
                <Badge tone="good">建议最高仓位 {d.market_regime.recommended_exposure_pct}</Badge>
                <Badge tone={evo.evaluation_basis === 'empirical_backtest_gips_v1' ? 'good' : 'warn'}>
                  {evo.evaluation_basis === 'empirical_backtest_gips_v1' ? `真实历史回测 ${evo.sessions_evaluated} 个交易日` : plainEvalSource(evo.evaluation_basis)}
                </Badge>
              </div>
            </div>

            <div className="ls-metrics">
              <div className="ls-metric">
                <div className="ls-metric-label">站上20日均线股票占比</div>
                <div className="ls-metric-val">{d.market_regime.breadth_ma20_pct ? `${d.market_regime.breadth_ma20_pct}%` : '—'}</div>
              </div>
              <div className="ls-metric">
                <div className="ls-metric-label">全市场成交量放大倍数</div>
                <div className="ls-metric-val">{d.market_regime.amount_ratio ? `${d.market_regime.amount_ratio} 倍` : '—'}</div>
              </div>
              <div className="ls-metric">
                <div className="ls-metric-label">实证赛马胜出主力</div>
                <div className="ls-metric-val">{evo.champions_count} 套主力策略</div>
              </div>
              <div className="ls-metric">
                <div className="ls-metric-label">自动挖掘新战法质检</div>
                <div className="ls-metric-val">{evo.discovery_admitted_count} 套过关 / 共评估 {evo.discovery_evaluated_count} 套</div>
              </div>
              <div className="ls-metric">
                <div className="ls-metric-label">最近一轮赛马进化</div>
                <div className="ls-metric-val small" style={{ fontSize: '0.86rem' }}>{fmtTime(evo.evaluated_at)}</div>
              </div>
            </div>
          </section>

          <EvolutionDiagnosisPanel />

          <QuantContagionPanel compact />

          {d.etf_hardware_pulse && d.etf_hardware_pulse.etf_count > 0 && (
            <section className="ls-etf-card" aria-label="宽基资金放量与科技硬件共振">
              <div className="ls-hero-top">
                <div className="chips">
                  <Badge
                    tone={
                      d.etf_hardware_pulse.signal_code === 'high_level_chase_risk'
                        ? 'bad'
                        : d.etf_hardware_pulse.is_surge
                          ? 'good'
                          : 'neutral'
                    }
                  >
                    宽基资金共振：{d.etf_hardware_pulse.signal_label}
                  </Badge>
                  <span className="small muted">
                    7只宽基放量 {d.etf_hardware_pulse.volume_ratio ?? '—'} 倍 · 沪深300近20日{' '}
                    {d.etf_hardware_pulse.hs300_ret20_pct ? `${Number(d.etf_hardware_pulse.hs300_ret20_pct) > 0 ? '+' : ''}${d.etf_hardware_pulse.hs300_ret20_pct}%` : '—'}
                    {' · '}科技硬件跑赢大盘{' '}
                    {d.etf_hardware_pulse.tech_hw_excess_pct ? `${Number(d.etf_hardware_pulse.tech_hw_excess_pct) > 0 ? '+' : ''}${d.etf_hardware_pulse.tech_hw_excess_pct}%` : '—'}
                  </span>
                </div>
                <Link className="btn btn-small" to="/live">前往实时选股看科技硬件 →</Link>
              </div>
              <div className="small">{d.etf_hardware_pulse.action_hint}</div>
              <div className="small muted">{d.etf_hardware_pulse.empirical_note}</div>
            </section>
          )}

          {d.daily_attribution && (
            <section className="card" aria-label="每日模拟实盘收益与成绩单">
              <div className="ls-hero-top" style={{ marginBottom: 10 }}>
                <div>
                  <h3 style={{ margin: 0 }}>每日模拟实盘成绩单（真实次日开盘跟踪）</h3>
                  <div className="small muted">直接读取线上真实模拟持仓账本与每日排名前10只股票次日开盘买、收盘看的实测表现，不做任何事后美化。</div>
                </div>
                <div className="chips">
                  <Link className="btn btn-small" to="/books">模拟跟踪账本 →</Link>
                  <Link className="btn btn-small" to="/lab/fusion">多因子融合账本 →</Link>
                  <Link className="btn btn-small" to="/alerts">盘面提醒 ({d.daily_attribution.alert_summary.alerts_7d}) →</Link>
                </div>
              </div>

              <div className="ls-etf-kpis" style={{ marginBottom: 10 }}>
                {d.daily_attribution.tracked_books.map((tb) => (
                  <div key={tb.account_id} className="ls-etf-kpi">
                    <div className="ls-metric-label">{tb.label}（{tb.trade_date}）</div>
                    <div className="ls-metric-val">
                      {tb.cumulative_return_pct ? `${tb.cumulative_return_pct}%` : '—'}
                      <span className="small muted"> · 当前持股 {tb.holdings_count} 只</span>
                    </div>
                  </div>
                ))}
                {d.daily_attribution.fusion_book && (
                  <div className="ls-etf-kpi">
                    <div className="ls-metric-label">多因子融合账本（{d.daily_attribution.fusion_book.latest_date ?? '—'}）</div>
                    <div className="ls-metric-val">
                      累计净值 {d.daily_attribution.fusion_book.nav ?? '—'}
                      <span className="small muted"> · 当前仓位比例 {d.daily_attribution.fusion_book.gate_weight ? `${Math.round(Number(d.daily_attribution.fusion_book.gate_weight) * 100)}%` : '—'}</span>
                    </div>
                  </div>
                )}
                <div className="ls-etf-kpi">
                  <div className="ls-metric-label">5日选股跟踪（已结算 {d.daily_attribution.forward_ic.resolved_count} 期）</div>
                  <div className="ls-metric-val">
                    前排跑赢大盘 {d.daily_attribution.forward_ic.latest_top_decile_excess_pct ? `${d.daily_attribution.forward_ic.latest_top_decile_excess_pct}%` : '—'}
                    <span className="small muted"> · 排序准度 {d.daily_attribution.forward_ic.latest_rank_ic ?? '—'}</span>
                  </div>
                </div>
                <div className="ls-etf-kpi">
                  <div className="ls-metric-label">盘面智能提醒</div>
                  <div className="ls-metric-val">
                    已开启 {d.daily_attribution.alert_summary.active_rules} 条规则 · 近7日提醒 {d.daily_attribution.alert_summary.alerts_7d} 次
                  </div>
                </div>
              </div>

              {d.daily_attribution.recent_pick_tracking.length > 0 && (
                <div className="ls-table-wrap">
                  <table className="ls-table">
                    <thead>
                      <tr>
                        <th>榜单发布日</th>
                        <th>次日验证日</th>
                        <th className="ls-num">前10名开盘买→收盘均收益</th>
                        <th className="ls-num">全市场同期基准</th>
                        <th className="ls-num">跑赢大盘幅度</th>
                        <th className="ls-num">跑赢大盘只数</th>
                      </tr>
                    </thead>
                    <tbody>
                      {d.daily_attribution.recent_pick_tracking.map((row) => {
                        const exc = Number(row.excess_pct);
                        return (
                          <tr key={`${row.decision_date}-${row.eval_date}`}>
                            <td>{row.decision_date}</td>
                            <td>{row.eval_date}</td>
                            <td className="ls-num">{row.top10_open_to_close_pct}%</td>
                            <td className="ls-num muted">{row.market_open_to_close_pct}%</td>
                            <td className={`ls-num ${exc >= 0 ? 'ls-up' : 'ls-down'}`}>{row.excess_pct}%</td>
                            <td className="ls-num">{row.beat_market_count}/{row.evaluated_count} 只</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          )}

          <section className="card" aria-label="多策略动态投票权重分布">
            <div className="ls-hero-top" style={{ marginBottom: 10 }}>
              <div>
                <h3 style={{ margin: 0 }}>当前大盘环境下的多战法投票权重分配</h3>
                <div className="small muted">评分依据：{plainEvalSource(adp.weight_source)}</div>
              </div>
              <Badge tone="neutral">当前生效环境：{plainRegimeCode(adp.effective_regime_code)}</Badge>
            </div>

            <div className="ls-table-wrap">
              <table className="ls-table">
                <thead>
                  <tr>
                    <th>参选核心战法</th>
                    <th className="ls-num">平时基准占比</th>
                    <th className="ls-num">当前环境调节系数</th>
                    <th className="ls-num">今天实际话语权</th>
                    <th style={{ minWidth: 160 }}>话语权占比条</th>
                    <th>调节方向</th>
                  </tr>
                </thead>
                <tbody>
                  {adp.voters.map((v) => {
                    const b = DIR_BADGE[v.direction] ?? DIR_BADGE.neutral;
                    const pct = Math.min(100, Math.max(2, Number(v.adapted_share_pct) * 2.6));
                    return (
                      <tr key={v.voter_id}>
                        <td>
                          <b>{v.display_name}</b>
                        </td>
                        <td className="ls-num">{v.base_share_pct}%</td>
                        <td className="ls-num">{v.regime_multiplier} 倍</td>
                        <td className="ls-num"><b>{v.adapted_share_pct}%</b></td>
                        <td>
                          <div className="evo-bar-track">
                            <div className={`evo-bar-fill ${v.direction}`} style={{ width: `${pct}%` }} />
                          </div>
                        </td>
                        <td><Badge tone={b.tone}>{b.label}</Badge></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      {/* Embedded Full Swiss-Glicko2 Arena & AlphaPROBE Discovery Leaderboard */}
      <SwissArenaView />
    </div>
  );
}
