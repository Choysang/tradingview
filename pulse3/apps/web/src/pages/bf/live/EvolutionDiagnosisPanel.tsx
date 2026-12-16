/**
 * Independent Multi-Horizon Strategy Evolution (短线 5日 / 波段 15日 / 长线 40日)
 * + Daily Failure Attribution (策略问题 vs 行情问题)
 * + Controlled LLM stock screening and risk review.
 */
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Badge } from '../../../components/Badges';
import { Loading } from '../../../components/States';
import { useToast } from '../../../components/Toast';
import { handleTabListKeyDown } from '../../../lib/a11y';
import { liveOps, useAuthMe, useEvolutionDiagnosis, useLlmScreener } from './api';
import './bf-live.css';

type HorizonTab = 'short' | 'swing' | 'long';

const HORIZON_TABS: Array<{ key: HorizonTab; label: string; desc: string }> = [
  { key: 'short', label: '短线（5日持仓）', desc: '近60日窗口 · 20日半衰期 · 专注微观承接与快进快出' },
  { key: 'swing', label: '波段（15日持仓）', desc: '近120日窗口 · 45日半衰期 · 专注主线中军与板块轮动' },
  { key: 'long', label: '长线（40日持仓）', desc: '近180日窗口 · 75日半衰期 · 专注低波防雷与稳健复利' },
];

const DIAG_BADGE: Record<string, { tone: 'good' | 'warn' | 'bad' | 'neutral' }> = {
  effective: { tone: 'good' },
  market_regime_mismatch: { tone: 'warn' },
  strategy_degradation: { tone: 'bad' },
};

export function EvolutionDiagnosisPanel() {
  const [tab, setTab] = useState<HorizonTab>('short');
  const [runningDiag, setRunningDiag] = useState(false);
  const [runningLlm, setRunningLlm] = useState(false);
  const [selectedModel, setSelectedModel] = useState<string>('');
  const toast = useToast();

  const diagQ = useEvolutionDiagnosis();
  const llmQ = useLlmScreener();
  const meQ = useAuthMe();
  const isAdmin = Boolean(meQ.data?.data?.is_admin);

  const diag = diagQ.data?.data;
  const llm = llmQ.data?.data;
  const modelChoices = llm?.available_models ?? (llm?.model ? [llm.model] : []);
  const configured = modelChoices.filter((m) => !llm?.configured_models || llm.configured_models.includes(m));
  const defaultModel = llm?.model && configured.includes(llm.model) ? llm.model : configured[0];
  // Never silently change the provider after an explicit selection becomes unavailable.
  const effectiveModel = selectedModel
    ? (configured.includes(selectedModel) ? selectedModel : '')
    : (defaultModel ?? '');
  const disabledReason = llmQ.isError ? '无法读取模型状态，请刷新后重试'
    : !llm ? '正在读取模型状态…'
    : llm.calls_used_today >= llm.daily_cap ? '今日复核额度已用完'
    : !configured.length ? '尚未配置可用模型'
    : !effectiveModel ? '原选模型已不可用，请重新选择'
    : '';
  const activeHorizon = diag?.horizons?.[tab];

  async function handleRunDiagnosis() {
    setRunningDiag(true);
    try {
      const res = await liveOps.runEvolutionDiagnosis();
      toast.push('good', res.data?.ok ? '三周期独立收益率打分与策略/行情自动归因已完成！' : '三周期诊断已触发');
      await diagQ.refetch();
    } catch (e: unknown) {
      toast.push('bad', e instanceof Error ? e.message : '三周期诊断执行失败（请确认已登录）');
    } finally {
      setRunningDiag(false);
    }
  }

  async function handleRunLlm() {
    if (!isAdmin || runningLlm || disabledReason || !effectiveModel) return;
    setRunningLlm(true);
    try {
      const res = await liveOps.runLlmScreener(10, effectiveModel);
      if (res.data?.ok) {
        toast.push('good', `大模型（${res.data.model}）已完成前 ${res.data.evaluations?.length ?? 0} 只核心股逻辑复核与排雷！`);
      } else {
        toast.push('info', res.data?.detail || '大模型复核未完成');
      }
      await llmQ.refetch();
    } catch (e: unknown) {
      toast.push('bad', e instanceof Error ? e.message : '大模型复核触发失败（请确认已登录）');
    } finally {
      setRunningLlm(false);
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Part 1: 短线 / 波段 / 长线独立客观收益打分与每日自动归因调优 */}
      <section className="card" aria-label="短线波段长线独立收益打分与策略行情自动归因">
        <div className="ls-hero-top" style={{ marginBottom: 10 }}>
          <div>
            <div className="eyebrow">科学分周期独立考核 · 每日自我迭代归因</div>
            <h3 style={{ margin: '2px 0' }}>短线 / 波段 / 长线独立收益打分与自动调优（区分策略问题 vs 行情问题）</h3>
            <div className="small muted">
              {diag?.methodology_cn ||
                '短线（5日）、波段（15日）、长线（40日）严格分开回测、分开打分、分开给权重。采用 5%-95% 去极值缩尾 + 抗异常均值 + 指数时间衰减 + 非对称盈亏比 + 贝叶斯小样本收缩，避免单日暴涨暴跌误导排名。'}
            </div>
          </div>
          <div className="chips">
            {diag?.generated_at_cst && <Badge tone="neutral">最近诊断：{diag.generated_at_cst}</Badge>}
            {isAdmin ? (
              <button className="btn btn-small" onClick={() => void handleRunDiagnosis()} disabled={runningDiag}>
                {runningDiag ? '正在独立回测三周期…' : '立即执行三周期诊断与自动调优'}
              </button>
            ) : (
              <Badge tone="neutral">仅管理员可手动触发回测</Badge>
            )}
          </div>
        </div>

        {/* 3 Horizon Tabs */}
        <div className="segmented" role="tablist" aria-label="独立周期考核切换" style={{ marginBottom: 10 }} onKeyDown={handleTabListKeyDown}>
          {HORIZON_TABS.map((t) => (
            <button
              key={t.key}
              role="tab"
              aria-selected={tab === t.key}
              tabIndex={tab === t.key ? 0 : -1}
              className={tab === t.key ? 'on' : ''}
              onClick={() => setTab(t.key)}
            >
              {t.label}
            </button>
          ))}
        </div>

        {diagQ.isLoading && !diag && <Loading label="读取短/波/长三周期独立收益诊断…" />}

        {diag && !diag.ready && (
          <div className="notice">
            {diag.message || '尚未生成三周期独立诊断，请点击右上角「立即执行三周期诊断与自动调优」按钮运行。'}
          </div>
        )}

        {activeHorizon && (
          <>
            <div className="ls-etf-kpis" style={{ marginBottom: 10 }}>
              <div className="ls-etf-kpi">
                <div className="ls-metric-label">考核周期与抗噪音衰减</div>
                <div className="ls-metric-val">
                  持仓 {activeHorizon.hold_sessions} 日 · 回测 {activeHorizon.eval_window_days} 日 · 半衰期 {activeHorizon.ewma_half_life_days} 日
                </div>
              </div>
              <div className="ls-etf-kpi">
                <div className="ls-metric-label">当前周期有效战法</div>
                <div className="ls-metric-val ls-up">{activeHorizon.effective_count} 套有效运行</div>
              </div>
              <div className="ls-etf-kpi">
                <div className="ls-metric-label">行情不合拍（自动降权休眠）</div>
                <div className="ls-metric-val">{activeHorizon.regime_mismatch_count} 套（保留原逻辑待转暖唤醒）</div>
              </div>
              <div className="ls-etf-kpi">
                <div className="ls-metric-label">策略自身退化（自动降级替补）</div>
                <div className="ls-metric-val ls-down">{activeHorizon.strategy_degradation_count} 套</div>
              </div>
            </div>

            {activeHorizon.auto_adjustments.length > 0 && (
              <div className="small" style={{ marginBottom: 10, padding: '8px 10px', borderRadius: 6, background: 'var(--bg-subtle, rgba(127,127,127,0.08))' }}>
                <b>本周期系统自动优化结论：</b>
                <ul className="plain" style={{ margin: '4px 0 0' }}>
                  {activeHorizon.auto_adjustments.map((line, i) => <li key={i}>• {line}</li>)}
                </ul>
              </div>
            )}

            <div className="ls-table-wrap">
              <table className="ls-table small">
                <thead>
                  <tr>
                    <th>战法名称</th>
                    <th className="ls-num">去极值稳健收益</th>
                    <th className="ls-num">跑赢大盘</th>
                    <th className="ls-num">盈亏比(Omega)</th>
                    <th className="ls-num">最大回撤</th>
                    <th className="ls-num">客观收益分</th>
                    <th className="ls-num">本周期分权</th>
                    <th>归因诊断（策略 vs 行情）</th>
                    <th>自动调优动作</th>
                  </tr>
                </thead>
                <tbody>
                  {(activeHorizon.strategies ?? []).slice(0, 15).map((st) => {
                    const m = st.metrics;
                    const dg = st.diagnosis;
                    const badge = DIAG_BADGE[dg.diagnosis_code] ?? { tone: 'neutral' as const };
                    const rob = m.robust_return_pct != null && Number.isFinite(Number(m.robust_return_pct)) ? Number(m.robust_return_pct) : null;
                    const exc = m.excess_return_pct != null && Number.isFinite(Number(m.excess_return_pct)) ? Number(m.excess_return_pct) : null;
                    const omg = m.omega_ratio != null && Number.isFinite(Number(m.omega_ratio)) ? Number(m.omega_ratio) : null;
                    const mdd = m.max_drawdown_pct != null && Number.isFinite(Number(m.max_drawdown_pct)) ? Number(m.max_drawdown_pct) : null;
                    const obj = m.objective_return_score != null && Number.isFinite(Number(m.objective_return_score)) ? Number(m.objective_return_score) : null;
                    return (
                      <tr key={`${tab}-${st.strategy_code}`}>
                        <td>
                          <b>{st.display_name}</b>
                          {!st.is_live_voter && <span className="muted">（备选替补池）</span>}
                        </td>
                        <td className={`ls-num ${rob == null ? 'ls-flat' : rob >= 0 ? 'ls-up' : 'ls-down'}`}>
                          <b>{rob == null ? '—' : `${rob > 0 ? '+' : ''}${rob.toFixed(2)}%`}</b>
                        </td>
                        <td className={`ls-num ${exc == null ? 'ls-flat' : exc >= 0 ? 'ls-up' : 'ls-down'}`}>
                          {exc == null ? '—' : `${exc > 0 ? '+' : ''}${exc.toFixed(2)}%`}
                        </td>
                        <td className="ls-num">{omg == null ? '—' : omg.toFixed(2)}</td>
                        <td className={`ls-num ${mdd == null ? 'ls-flat' : 'ls-down'}`}>{mdd == null ? '—' : `-${Math.abs(mdd).toFixed(1)}%`}</td>
                        <td className="ls-num"><b>{obj == null ? '—' : obj.toFixed(1)}</b></td>
                        <td className="ls-num">
                          {st.adapted_weight_pct !== null ? <b>{st.adapted_weight_pct}%</b> : <span className="muted">替补</span>}
                        </td>
                        <td>
                          <Badge tone={badge.tone}>{dg.diagnosis_label_cn}</Badge>
                          <div className="muted" style={{ maxWidth: 240 }}>{dg.root_cause_cn}</div>
                        </td>
                        <td style={{ maxWidth: 220 }}>{dg.action_cn}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {(activeHorizon.top_substitutes ?? []).length > 0 && (
              <div className="small muted" style={{ marginTop: 8 }}>
                <b>本周期低相关备选替补池前排：</b>
                {(activeHorizon.top_substitutes ?? []).slice(0, 3).map((s) => {
                  const r = s.robust_return_pct != null && Number.isFinite(Number(s.robust_return_pct)) ? Number(s.robust_return_pct) : null;
                  const sc = s.objective_return_score != null && Number.isFinite(Number(s.objective_return_score)) ? Number(s.objective_return_score) : null;
                  const rTxt = r == null ? '—' : `${r > 0 ? '+' : ''}${r.toFixed(2)}%`;
                  const scTxt = sc == null ? '—' : `${sc.toFixed(1)}分`;
                  return `${s.display_name}（稳健收益 ${rTxt}，${scTxt}）`;
                }).join(' ｜ ')}
              </div>
            )}
          </>
        )}
      </section>

      {/* Part 2: 受控大模型选股策略复核 */}
      <section className="card" aria-label="受控大模型选股与逻辑排雷策略">
        <div className="ls-hero-top" style={{ marginBottom: 10 }}>
          <div>
            <div className="eyebrow">大模型复核</div>
            <h3 style={{ margin: '2px 0' }}>候选股逻辑与风险复核</h3>
            <div className="small muted">
              模型结合公告、新闻和资金集中度复核前 10 名候选股。评分和排序由固定规则计算。
            </div>
          </div>
          <div className="chips">
            <Badge tone="neutral">
              今日额度：{llm ? `${llm.calls_used_today} / ${llm.daily_cap} 次` : '—'}
            </Badge>
            {llm?.generated_at_cst && <Badge tone="good">最近复核 {llm.generated_at_cst} · {llm.model}</Badge>}
            {isAdmin ? (
              <>
                <select
                  aria-label="选择复核大模型"
                  value={effectiveModel}
                  onChange={(e) => setSelectedModel(e.target.value)}
                  disabled={runningLlm || !configured.length}
                  style={{ maxWidth: '100%', fontSize: 13, padding: '6px 8px', borderRadius: 6 }}
                >
                  {!effectiveModel && <option value="" disabled>请选择可用模型</option>}
                  {modelChoices.map((m) => (
                    <option key={m} value={m} disabled={!configured.includes(m)}>
                      {m === 'gemini-4-neon' ? 'gemini-4-neon (xhigh)' : m}{!configured.includes(m) && '（未配置）'}
                    </option>
                  ))}
                </select>
                <button className="btn btn-small" onClick={() => void handleRunLlm()} disabled={runningLlm || Boolean(disabledReason)}>
                  {runningLlm ? '大模型正在复核前10名…' : '立即调用大模型复核前10名'}
                </button>
                {disabledReason && <span role="status" className="small muted">{disabledReason}</span>}
              </>
            ) : (
              <Badge tone="neutral">仅管理员可触发大模型复核</Badge>
            )}
          </div>
        </div>

        {llm?.market_view_cn && (
          <div className="small" style={{ marginBottom: 10, padding: '8px 10px', borderRadius: 6, background: 'var(--bg-subtle, rgba(127,127,127,0.08))' }}>
            <b>大模型本轮大盘与前排总观点：</b>{llm.market_view_cn}
          </div>
        )}

        {llm && llm.evaluations && llm.evaluations.length > 0 ? (
          <div className="ls-table-wrap">
            <table className="ls-table small">
              <thead>
                <tr>
                  <th>股票（点入深度诊股）</th>
                  <th>行业板块</th>
                  <th>大模型定性评级</th>
                  <th className="ls-num">映射分</th>
                  <th>建议持股节奏</th>
                  <th>核心逻辑与催化复核</th>
                  <th>抱团与量化风险排雷</th>
                  <th>买点操作建议</th>
                </tr>
              </thead>
              <tbody>
                {llm.evaluations.map((ev) => (
                  <tr key={ev.symbol}>
                    <td>
                      {ev.instrument_id ? (
                        <Link to={`/stock/${ev.instrument_id}`}>
                          <b>{ev.display_name}</b> <span className="muted mono">{ev.symbol}</span>
                        </Link>
                      ) : (
                        <><b>{ev.display_name}</b> <span className="muted mono">{ev.symbol}</span></>
                      )}
                    </td>
                    <td>{ev.sector_name}</td>
                    <td>
                      <Badge tone={ev.risk_veto || ev.verdict === 'avoid' || ev.verdict === 'caution' ? 'bad' : ev.verdict === 'strong_buy' || ev.verdict === 'buy' ? 'good' : 'neutral'}>
                        {ev.verdict_label}
                      </Badge>
                    </td>
                    <td className="ls-num"><b>{ev.deterministic_score != null && Number.isFinite(Number(ev.deterministic_score)) ? Number(ev.deterministic_score).toFixed(0) : '—'}</b></td>
                    <td>{ev.holding_horizon}</td>
                    <td style={{ maxWidth: 230 }}>{ev.catalyst_thesis}</td>
                    <td style={{ maxWidth: 200 }}>{ev.crowd_and_quant_risk}</td>
                    <td style={{ maxWidth: 180 }}>{ev.entry_tactic}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="small muted">
            {llm?.detail || (llm?.ready ? llm.message : null) || '暂无复核结果。'}
          </div>
        )}
      </section>
    </div>
  );
}
