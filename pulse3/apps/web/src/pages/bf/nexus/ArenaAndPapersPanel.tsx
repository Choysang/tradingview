/**
 * Strategy Taxonomy Router, Swiss-System Glicko-2 Arena, AlphaPROBE Candidates,
 * 2024–2026 Top-Venue Papers, and Unified GIPS-AShare-2026-v1 Accounting Benchmark Parity Auditor (Nexus 3.5).
 */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Badge } from '../../../components/Badges';
import { EmptyState, ErrorState, Loading, SectionTitle } from '../../../components/States';
import { fmtTime } from '../../../lib/format';
import { plainEvalSource } from '../../../lib/plainChinese';
import {
  DISCOVERED_GATE_TEXT,
  fmtVal,
  HORIZON_BUCKET_TEXT,
  LAYER_TEXT,
  LIFECYCLE_TIER_TEXT,
  nexusOps,
  PARADIGM_TEXT,
  type StrategyTaxonomyEntry,
} from './api';
import './nexus.css';

export function SwissArenaView() {
  const [layer, setLayer] = useState('');
  const [horizonBucket, setHorizonBucket] = useState('');
  const [paradigm, setParadigm] = useState('');
  const [role, setRole] = useState('');

  const q = useQuery({
    queryKey: ['bf-nexus', 'arena', layer, horizonBucket, paradigm, role],
    queryFn: ({ signal }) =>
      nexusOps.arena(
        {
          ...(layer ? { layer } : {}),
          ...(horizonBucket ? { horizon_bucket: horizonBucket } : {}),
          ...(paradigm ? { paradigm } : {}),
          ...(role ? { role } : {}),
        },
        signal,
      ),
    staleTime: 60_000,
  });

  if (q.isLoading) return <Loading label="读取瑞士轮 Glicko-2 策略天梯与多维分类路由…" />;
  if (q.error) return <ErrorState error={q.error} what="瑞士轮策略天梯" onRetry={() => void q.refetch()} />;
  if (!q.data) return null;

  const d = q.data.data;
  const champions = d.strategies.filter((s) => s.is_cluster_champion);
  const empiricalCount = d.strategies.filter((s) => s.evaluation_source === 'unified_backtest_engine').length;

  return (
    <section aria-label="策略实证赛马天梯与批量对比">
      <div className="nx-banner">
        <div>
          <b>全量战法实证赛马天梯（已完成 {d.rounds_completed} 轮两两对决 · 实测 {d.sessions_evaluated} 个交易日）</b>
          <div className="small muted">
            参评战法 <b>{d.total_strategies}</b> 套（其中真实历史回测 <b>{empiricalCount}</b> 套，涵盖选股、盘中做T、宽基轮动与反量化防带崩） · 去重分组 <b>{d.orthogonal_clusters}</b> 类 · 评估方式：{plainEvalSource(d.evaluation_basis)}
          </div>
          <div className="small muted">统一扣费规则：次日开盘成交 + 涨跌停不可成交模拟 + 印花税与佣金滑点全额扣除</div>
        </div>
        <Badge tone="good">保守战力下界评分 + 分散保底分仓</Badge>
      </div>

      {/* Multi-dimensional Taxonomy Filter Router */}
      <div className="filters" style={{ marginTop: 10 }}>
        <label className="select-label">
          适用场景
          <select value={layer} onChange={(e) => setLayer(e.target.value)} aria-label="决策层级">
            <option value="">全部场景</option>
            {Object.entries(LAYER_TEXT).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label className="select-label">
          持股周期
          <select value={horizonBucket} onChange={(e) => setHorizonBucket(e.target.value)} aria-label="持仓期限">
            <option value="">全部周期</option>
            {Object.entries(HORIZON_BUCKET_TEXT).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label className="select-label">
          战法流派
          <select value={paradigm} onChange={(e) => setParadigm(e.target.value)} aria-label="方法流派">
            <option value="">全部流派</option>
            {Object.entries(PARADIGM_TEXT).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label className="select-label">
          组合定位
          <select value={role} onChange={(e) => setRole(e.target.value)} aria-label="组合角色">
            <option value="">全部定位</option>
            <option value="core_alpha">核心进攻选股</option>
            <option value="defensive_shield">抗跌防御护盾</option>
            <option value="cost_reducer">盘中做T/网格降本</option>
            <option value="risk_veto">防雷与防带崩否决</option>
            <option value="exploratory_shadow">模拟盘观察验证</option>
          </select>
        </label>
      </div>

      {/* Orthogonal Cluster Champions (derived from strategies.filter(is_cluster_champion)) */}
      <h3>各思路分组胜出主力战法（同质战法自动去重，只留每组最强 · 共 {champions.length} 套）</h3>
      {champions.length === 0 ? (
        <EmptyState>当前筛选条件未命中胜出主力战法。</EmptyState>
      ) : (
        <div className="nx-grid-3">
          {champions.slice(0, 6).map((c) => (
            <div key={c.strategy_code} className="nx-gauge-box">
              <div className="nx-pick-head">
                <b>{c.display_name}</b>
                <Badge tone="good">
                  话语权 {(Number(c.ensemble_weight) * 100).toFixed(1)}%（保底 {(Number(c.ram_floor_weight) * 100).toFixed(1)}%）
                </Badge>
              </div>
              <div className="chips">
                <Badge tone="neutral">{LAYER_TEXT[c.layer] ?? c.layer}</Badge>
                <Badge tone="neutral">{HORIZON_BUCKET_TEXT[c.horizon_bucket] ?? c.horizon_bucket}</Badge>
                <Badge tone="neutral">稳健战力分 {c.conservative_score}</Badge>
                <Badge tone="neutral">扣费收益 {fmtVal(c.net_return_pct, '%')} · 性价比 {fmtVal(c.sharpe_ratio)}</Badge>
              </div>
              <div className="small muted">{c.summary}</div>
            </div>
          ))}
        </div>
      )}

      {/* Full Filtered Strategy Catalog & Real Backtest Metrics Table */}
      <h3>全部战法实证对比总表（当前展示 {d.strategies.length} 套）</h3>
      {d.strategies.length === 0 ? (
        <EmptyState>当前筛选条件下没有匹配的战法。</EmptyState>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table className="table small">
            <thead>
              <tr>
                <th>战法名称与核心说明</th>
                <th>适用分类（场景 / 周期 / 流派）</th>
                <th>战力分 / 稳健下界</th>
                <th>赛马胜负</th>
                <th>扣费收益 / 跑赢大盘 / 性价比 / 最大回撤</th>
                <th>可信度 / 极端亏损 / 稳健度</th>
                <th>话语权 · 回测状态 · 晋升等级</th>
              </tr>
            </thead>
            <tbody>
              {d.strategies.map((s: StrategyTaxonomyEntry) => {
                const tInfo = LIFECYCLE_TIER_TEXT[s.lifecycle_tier] ?? { label: s.lifecycle_tier, tone: 'neutral' as const };
                return (
                  <tr key={s.strategy_code}>
                    <td>
                      <b>{s.display_name}</b>
                      {s.paper_citation && <div className="muted">{s.paper_citation}</div>}
                    </td>
                    <td>
                      <div className="chips">
                        <Badge tone="neutral">{LAYER_TEXT[s.layer] ?? s.layer}</Badge>
                        <Badge tone="neutral">{HORIZON_BUCKET_TEXT[s.horizon_bucket] ?? s.horizon_bucket}</Badge>
                        <Badge tone="neutral">{PARADIGM_TEXT[s.paradigm] ?? s.paradigm}</Badge>
                      </div>
                    </td>
                    <td>
                      <div>均分 {s.glicko_mu}（波动 ±{s.glicko_phi}）</div>
                      <b>稳健分 {s.conservative_score}</b>
                    </td>
                    <td>{s.swiss_wins}胜 {s.swiss_draws}平 {s.swiss_losses}负</td>
                    <td>
                      <div>收益 {fmtVal(s.net_return_pct, '%')} / 超额 {fmtVal(s.excess_return_pct, '%')}</div>
                      <div>性价比 {fmtVal(s.sharpe_ratio)} / 回撤 {fmtVal(s.max_drawdown_pct, '%')}</div>
                    </td>
                    <td>
                      <div>显著度 {fmtVal(s.nw_t_stat)} · 极端回撤 {fmtVal(s.worst_cvar_pct, '%')}</div>
                      <div>排名稳 {fmtVal(s.rre_stability)} / 抗噪 {fmtVal(s.pfs_robustness)}</div>
                    </td>
                    <td>
                      <div className="chips">
                        <Badge tone={tInfo.tone}>{tInfo.label}</Badge>
                        <Badge tone="neutral">占比 {(Number(s.ensemble_weight) * 100).toFixed(1)}%</Badge>
                      </div>
                      <div className="muted">{plainEvalSource(s.evaluation_source)}</div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* Auto-Discovered New Strategy Candidates Pool */}
      <h3 style={{ marginTop: 16 }}>系统自动挖掘的新战法候选与五道质检（共 {d.discovered_candidates.length} 项）</h3>
      {d.discovered_candidates.length === 0 ? (
        <EmptyState>当前尚无自动挖掘新战法（定期演化挖掘运行后会自动展示过关与淘汰明细）。</EmptyState>
      ) : (
        <table className="table small">
          <thead>
            <tr>
              <th>新挖掘战法</th>
              <th>演进代数</th>
              <th>与旧战法重合度</th>
              <th>排名稳健 / 抗干扰</th>
              <th>扣费性价比 / 可信度</th>
              <th>质检结果</th>
            </tr>
          </thead>
          <tbody>
            {d.discovered_candidates.map((cand) => {
              const gMeta = DISCOVERED_GATE_TEXT[cand.gate_verdict] ?? { label: cand.gate_verdict, tone: 'neutral' as const };
              return (
                <tr key={cand.candidate_id}>
                  <td>
                    <b>{cand.display_name}</b>
                  </td>
                  <td>第 {cand.dag_depth} 代衍生</td>
                  <td>{fmtVal(cand.max_corr_existing)}</td>
                  <td>{fmtVal(cand.rre_stability)} / {fmtVal(cand.pfs_robustness)}</td>
                  <td>{fmtVal(cand.net_sharpe)} / {fmtVal(cand.nw_t_stat)}</td>
                  <td><Badge tone={gMeta.tone}>{gMeta.label}</Badge></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      {d.recent_pairings.length > 0 && (
        <details className="small" style={{ marginTop: 10 }}>
          <summary>查看最近一轮瑞士轮同分捉对厮杀对局记录（{d.recent_pairings.length} 场）</summary>
          <ul className="plain small" style={{ marginTop: 6 }}>
            {d.recent_pairings.map((p, idx) => (
              <li key={idx}>
                <Badge tone="neutral">第 {p.round_no} 轮</Badge>{' '}
                <span className="mono">{p.left_code}</span> 对阵 <span className="mono">{p.right_code}</span> →{' '}
                <Badge tone={p.winner === 'draw' ? 'neutral' : 'good'}>
                  {p.winner === 'left' ? '左方胜' : p.winner === 'right' ? '右方胜' : p.winner === 'draw' ? '战平' : p.winner}
                </Badge>{' '}
                <span className="mono">({p.score_delta})</span>{' '}
                <span className="muted">（{p.reason}）</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

export function PapersAndBenchmarkView() {
  const arenaQ = useQuery({
    queryKey: ['bf-nexus', 'arena-papers'],
    queryFn: ({ signal }) => nexusOps.arena({}, signal),
    staleTime: 60_000,
  });
  const intQ = useQuery({
    queryKey: ['bf-nexus', 'integrity'],
    queryFn: ({ signal }) => nexusOps.integrity(signal),
    staleTime: 60_000,
  });

  if (arenaQ.isLoading || intQ.isLoading) return <Loading label="读取 2024–2026 顶会论文算子与统一国际记账对账报告…" />;
  if (arenaQ.error) return <ErrorState error={arenaQ.error} what="顶会论文算子" onRetry={() => void arenaQ.refetch()} />;
  if (intQ.error) return <ErrorState error={intQ.error} what="统一记账对账" onRetry={() => void intQ.refetch()} />;
  if (!arenaQ.data || !intQ.data) return null;

  const papers = arenaQ.data.data.top_papers_2026;
  const audit = intQ.data.data;
  const std = audit.benchmark_standard;
  const dbh = audit.database_health;

  return (
    <section aria-label="2026顶会论文算子与国际公认统一记账标准">
      <SectionTitle
        title="2024–2026 金融与计算机顶会论文实装算子矩阵"
        hint="集成 ICLR / ICML / NeurIPS / KDD / AAAI / IJCAI / Management Science / JFQA 权威方法，全部转化为零前视确定性算子。"
      />
      <div className="nx-grid-2">
        {papers.map((p) => (
          <article key={p.paper_id} className="card item">
            <div className="item-head">
              <b>{p.title}</b>
              <Badge tone="good">{p.venue_year}</Badge>
            </div>
            <div className="small muted">作者：{p.authors} · 绑定策略：<span className="mono">{p.integrated_strategy_code}</span></div>
            <code className="nx-formula mono">{p.core_formula}</code>
            <div className="small"><b>A股落地算子：</b>{p.ashare_operator}</div>
          </article>
        ))}
      </div>

      <h3 style={{ marginTop: 18 }}>
        {std.standard_id} 国际公认统一成交记账基准与 7 入口动态对账{' '}
        <Badge tone={audit.overall_status === 'healthy' ? 'good' : audit.overall_status === 'warnings_present' ? 'warn' : 'bad'}>
          {audit.overall_status} · {audit.audit_version}
        </Badge>
      </h3>
      <div className="card">
        <dl className="nx-price-strip">
          <div><dt>基准协议版本</dt><dd className="mono">{std.standard_id}</dd></div>
          <div><dt>信号与成交时序</dt><dd>{std.execution_timing}</dd></div>
          <div><dt>卖出印花税</dt><dd>{std.stamp_duty_bps} bps</dd></div>
          <div><dt>双边券商佣金</dt><dd>{std.commission_bps} bps (最低{std.min_commission_cny}元)</dd></div>
          <div><dt>过户费</dt><dd>{std.transfer_fee_bps} bps</dd></div>
          <div><dt>滑点模型</dt><dd>{std.slippage_model}</dd></div>
        </dl>
        <div className="small muted" style={{ marginTop: 6 }}>
          <b>涨跌停与排队规则：</b>{std.limit_queue_rule}
        </div>
        <div className="small muted">
          <b>统一验证协议：</b>{std.validation_protocol}
        </div>

        <table className="table small" style={{ marginTop: 10 }}>
          <thead>
            <tr>
              <th>回测/记账入口</th>
              <th>模块路径</th>
              <th>统一基准</th>
              <th>T+1约束</th>
              <th>费率与涨跌停口径</th>
              <th>说明</th>
            </tr>
          </thead>
          <tbody>
            {audit.entrypoint_accounting_parity.map((ep) => (
              <tr key={ep.entrypoint}>
                <td><b>{ep.entrypoint}</b></td>
                <td className="mono">{ep.module_path}</td>
                <td>
                  <Badge tone={ep.uses_unified_standard ? 'good' : 'neutral'}>
                    {ep.uses_unified_standard ? '统一基准对齐' : '预注册冻结影子'}
                  </Badge>
                </td>
                <td><Badge tone={ep.t1_enforced ? 'good' : 'bad'}>{ep.t1_enforced ? '严格T+1' : '未强制'}</Badge></td>
                <td className="small">
                  <div>{ep.fee_basis}</div>
                  <div className="muted">{ep.limit_rule}</div>
                </td>
                <td>{ep.note}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Outbox Channels & Database Health */}
      <div className="nx-grid-2" style={{ marginTop: 12 }}>
        <div className="card">
          <h4>Outbox 事件发布通道自检（{audit.outbox_event_channels.length} 个通道）</h4>
          <table className="table small">
            <thead><tr><th>事件类型</th><th>生产者接线</th><th>累计发送</th><th>最近发送时间</th></tr></thead>
            <tbody>
              {audit.outbox_event_channels.map((ch) => (
                <tr key={ch.event_type}>
                  <td className="mono">{ch.event_type}</td>
                  <td><Badge tone={ch.producer_wired ? 'good' : 'bad'}>{ch.producer_wired ? '已接线' : '未接线'}</Badge></td>
                  <td className="mono">{ch.total_emitted}</td>
                  <td className="small muted">{ch.last_emitted_at ? fmtTime(ch.last_emitted_at) : '暂无'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="card">
          <h4>PostgreSQL Nexus 持久化表与索引健康状态</h4>
          <dl className="nx-price-strip">
            <div><dt>Nexus 表就绪</dt><dd>{dbh.nexus_tables_ready ? '就绪' : '异常'}</dd></div>
            <div><dt>核心索引就绪</dt><dd>{dbh.performance_indexes_ready ? '就绪' : '未齐'}</dd></div>
            <div><dt>个股工作台缓存</dt><dd>{dbh.workbench_cache_rows} 行</dd></div>
            <div><dt>交叉核验消息簇</dt><dd>{dbh.cross_verified_clusters} 条</dd></div>
            <div><dt>RAPTOR 实时调权</dt><dd>{dbh.realtime_adjustments_rows} 条</dd></div>
            <div><dt>天梯评分 / 挖掘候选</dt><dd>{dbh.arena_ratings_rows} / {dbh.discovered_candidates_rows}</dd></div>
          </dl>
        </div>
      </div>

      <details className="small" style={{ marginTop: 10 }}>
        <summary>查看跨数据源字段统一命名与单位/缺失值纠正规范表（{audit.source_normalization_matrix.length} 个核心源）</summary>
        <table className="table small" style={{ marginTop: 6 }}>
          <thead><tr><th>数据源 ID</th><th>领域</th><th>原始异构字段</th><th>统一标准字段</th><th>缺失与单位防错策略</th></tr></thead>
          <tbody>
            {audit.source_normalization_matrix.map((m) => (
              <tr key={m.source_id}>
                <td className="mono">{m.source_id}</td>
                <td>{m.domain}</td>
                <td className="mono">{m.raw_fields}</td>
                <td className="mono">{m.canonical_fields}</td>
                <td>{m.missing_value_policy}；{m.unit_guard}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </section>
  );
}
