/**
 * All-in-One Plain-Chinese Stock Deep-Dive Workbench Panel.
 *
 * Displays for any stock clicked from 综合优选总榜 / 实时选股:
 * 1. Concentrated Recommended Buy / Pullback / Intraday-T / Stop-Loss / Take-Profit Order Card
 * 2. Independent Short (5d) / Swing (15d) / Long (40d) / Composite Scores + 10-Strategy Detailed Ratings & Explanations
 * 3. Technical + Main-Force Capital Flow + Verified News + Sentiment/Quant Leader-Companion Contagion Check
 * 4. Famous Hot-Money & Institutional LHB Seat Personas (WHO bought, next-day T+1 & 5-day holding behavior, counter-tactic)
 * 5. Controlled LLM (gpt-6-luna) Qualitative Thesis & Risk-Veto Review
 */
import { Badge } from '../../../components/Badges';
import { ErrorState, Loading } from '../../../components/States';
import { fmtTime } from '../../../lib/format';
import { useStockDeepDive } from './api';
import './bf-live.css';

function fmtFixed(v: number | string | null | undefined, digits: number): string | null {
  if (v === null || v === undefined || v === '') return null;
  const n = typeof v === 'number' ? v : Number(v);
  return Number.isFinite(n) ? n.toFixed(digits) : null;
}

function scoreTone(tone: string): 'good' | 'warn' | 'bad' | 'neutral' {
  if (tone === 'strong_buy' || tone === 'buy') return 'good';
  if (tone === 'caution' || tone === 'avoid') return 'bad';
  return 'neutral';
}

export function StockDeepDivePanel({ instrumentId }: { instrumentId: string }) {
  const q = useStockDeepDive(instrumentId);
  const d = q.data?.data;

  if (q.isLoading && !d) {
    return (
      <section className="card" aria-label="全景多策略深度诊股加载中">
        <Loading label="正在汇总全部 10 大战法评分、集中挂单价、主力资金、大游资持仓画像与量化防带崩体检…" />
      </section>
    );
  }
  if (q.error && !d) {
    return (
      <section className="card" aria-label="全景多策略深度诊股异常">
        <ErrorState error={q.error} what="全景深度诊股暂不可用" onRetry={() => void q.refetch()} />
      </section>
    );
  }
  if (!d) return null;

  const oc = d.order_card;
  const ob = d.orderbook_5;
  const val = d.valuation;
  const cs = d.consensus_summary;
  const hs = cs.horizon_scores;
  const cf = d.capital_flow;
  const qc = d.quant_contagion;
  const hm = d.hot_money_seats;
  const llm = d.llm_review;

  const verdictTone: 'good' | 'warn' | 'bad' | 'neutral' =
    oc.action_verdict === 'strong_priority' || oc.action_verdict === 'accumulate_on_dip'
      ? 'good'
      : oc.action_verdict === 'risk_avoid' || llm.risk_veto
        ? 'bad'
        : 'warn';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* 1. 集中推荐买入、挂单、做T与风控止损止盈卡 */}
      <section className="card" aria-label="集中推荐买入与挂单执行卡">
        <div className="ls-hero-top" style={{ marginBottom: 10 }}>
          <div>
            <div className="eyebrow">多策略共识 · 一站式买点与挂单执行卡</div>
            <h2 style={{ margin: '2px 0' }}>
              {d.display_name}（{d.symbol}）— {oc.action_verdict_cn}
            </h2>
            <div className="small muted">
              当前市场环境：{d.market_regime_label}
              {oc.latest_price
                ? ` · ${oc.price_basis === 'live' ? '实时价' : '参考价'} ${oc.latest_price} 元`
                : (oc.price_basis_label_cn ? ` · ${oc.price_basis_label_cn}` : '')}
              {oc.pct_chg ? `（${oc.pct_chg}%）` : ''}
              {oc.quote_time_cst ? ` · 报价时间 ${oc.quote_time_cst}` : ''}
              {fmtFixed(val?.pe_ttm, 1) ? ` · 动态市盈率 ${fmtFixed(val?.pe_ttm, 1)}` : ''}
              {fmtFixed(val?.pb, 2) ? ` · 市净率 ${fmtFixed(val?.pb, 2)}` : ''}
              {fmtFixed(val?.total_cap_yi, 1) ? ` · 总市值 ${fmtFixed(val?.total_cap_yi, 1)}亿` : ''}
              {fmtFixed(val?.float_cap_yi, 1) ? `（流通 ${fmtFixed(val?.float_cap_yi, 1)}亿）` : ''}
            </div>
          </div>
          <div className="chips">
            <Badge tone={verdictTone}>{oc.action_verdict_cn}</Badge>
            <Badge tone={cs.bullish_strategy_count >= 6 ? 'good' : cs.bullish_strategy_count >= 4 ? 'neutral' : 'warn'}>
              {cs.bullish_strategy_count}/{cs.total_strategy_count} 套战法一致看好
            </Badge>
            {fmtFixed(ob?.weibi_pct, 1) && (
              <Badge tone={Number(ob!.weibi_pct) >= 15 ? 'good' : Number(ob!.weibi_pct) <= -15 ? 'bad' : 'neutral'}>
                五档委比 {Number(ob!.weibi_pct) > 0 ? `+${fmtFixed(ob!.weibi_pct, 1)}%` : `${fmtFixed(ob!.weibi_pct, 1)}%`}
              </Badge>
            )}
          </div>
        </div>

        <div className="ls-etf-kpis" style={{ marginBottom: 10 }}>
          <div className="ls-etf-kpi">
            <div className="ls-metric-label">首选低吸挂单区间</div>
            <div className="ls-metric-val">
              {oc.initial_buy_low ?? '—'} ~ {oc.initial_buy_high ?? '—'} 元
            </div>
          </div>
          <div className="ls-etf-kpi">
            <div className="ls-metric-label">回踩强支撑补仓挂单点</div>
            <div className="ls-metric-val">{oc.pullback_add_price ? `${oc.pullback_add_price} 元` : '—'}</div>
          </div>
          <div className="ls-etf-kpi">
            <div className="ls-metric-label">盘中做T参考（低吸 / 高抛）</div>
            <div className="ls-metric-val">
              {oc.intraday_t_buy ?? '—'} / {oc.intraday_t_sell ?? '—'} 元
            </div>
          </div>
          <div className="ls-etf-kpi">
            <div className="ls-metric-label">跌破必走硬性止损价</div>
            <div className="ls-metric-val ls-down">{oc.hard_stop_loss ? `${oc.hard_stop_loss} 元` : '—'}</div>
          </div>
          <div className="ls-etf-kpi">
            <div className="ls-metric-label">分批止盈目标（第一 / 第二）</div>
            <div className="ls-metric-val ls-up">
              {oc.take_profit_1 ?? '—'} / {oc.take_profit_2 ?? '—'} 元
            </div>
          </div>
          <div className="ls-etf-kpi">
            <div className="ls-metric-label">仓位上限与建议持股期</div>
            <div className="ls-metric-val" style={{ fontSize: '0.92rem' }}>
              上限 {oc.max_position_pct} · {oc.holding_horizon_cn}
            </div>
          </div>
        </div>

        <div className="small" style={{ padding: '8px 10px', borderRadius: 6, background: 'var(--bg-subtle, rgba(127,127,127,0.08))' }}>
          <b>挂单执行纪律：</b>{oc.order_discipline_cn}
        </div>

        {oc.risk_vetoes.length > 0 && (
          <div className="notice notice-warn" style={{ marginTop: 8 }}>
            <b>风险排雷提醒：</b>{oc.risk_vetoes.join('；')}
          </div>
        )}

        {ob?.has_data && (
          <div style={{ marginTop: 10, padding: '8px 10px', borderRadius: 6, border: '1px solid var(--border, rgba(127,127,127,0.2))' }}>
            <div className="small" style={{ marginBottom: 6 }}>
              <b>实时买卖五档盘口：</b>{ob.weibi_verdict_cn}
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }} className="small mono">
              <div>
                <div className="muted" style={{ marginBottom: 2 }}>买盘五档（承接挂单）</div>
                {(ob.bids ?? []).map((b) => (
                  <div key={`b${b.level}`} style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span>买{b.level} <b className="ls-up">{fmtFixed(b.price, 2) ?? '—'}</b></span>
                    <span>{b.lots != null && Number.isFinite(Number(b.lots)) ? Number(b.lots).toLocaleString() : '—'} 手</span>
                  </div>
                ))}
              </div>
              <div>
                <div className="muted" style={{ marginBottom: 2 }}>卖盘五档（上方压单）</div>
                {(ob.asks ?? []).map((a) => (
                  <div key={`a${a.level}`} style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span>卖{a.level} <b className="ls-down">{fmtFixed(a.price, 2) ?? '—'}</b></span>
                    <span>{a.lots != null && Number.isFinite(Number(a.lots)) ? Number(a.lots).toLocaleString() : '—'} 手</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </section>

      {/* 2. 短线 / 波段 / 长线独立评分 + 10大战法逐项评级与详细说法 */}
      <section className="card" aria-label="短中长三周期独立评分与多策略逐项详解">
        <div className="ls-hero-top" style={{ marginBottom: 10 }}>
          <div>
            <h3 style={{ margin: 0 }}>短线 / 波段 / 长线独立评分与各战法逐项说法</h3>
            <div className="small muted">
              短线（5日）、波段（15日）、长线（40日）采用各自独立的历史真实收益率打分与分权，互不混用；{cs.consensus_level_cn}。
            </div>
          </div>
          <Badge tone={cs.bullish_strategy_count >= 6 ? 'good' : 'neutral'}>{cs.consensus_level_cn}</Badge>
        </div>

        <div className="ls-etf-kpis" style={{ marginBottom: 12 }}>
          {(['composite', 'short', 'swing', 'long'] as const).map((hk) => {
            const item = hs[hk];
            if (!item) return null;
            return (
              <div key={hk} className="ls-etf-kpi">
                <div className="ls-metric-label">{item.label_cn}</div>
                <div className="ls-metric-val">
                  <b>{fmtFixed(item.score, 1) ?? '—'} 分</b>{' '}
                  <Badge tone={scoreTone(item.tone)}>{item.rating_cn}</Badge>
                </div>
                <div className="small muted" style={{ marginTop: 2 }}>{item.description_cn}</div>
              </div>
            );
          })}
        </div>

        <div className="ls-table-wrap">
          <table className="ls-table">
            <thead>
              <tr>
                <th>参评战法名称</th>
                <th className="ls-num">个股打分</th>
                <th>战法评级</th>
                <th className="ls-num">短线权重</th>
                <th className="ls-num">波段权重</th>
                <th className="ls-num">长线权重</th>
                <th>战法状态</th>
                <th>大白话详细说法</th>
              </tr>
            </thead>
            <tbody>
              {(d.strategy_ratings ?? []).map((st) => (
                <tr key={st.voter_id}>
                  <td><b>{st.display_name}</b></td>
                  <td className="ls-num"><b>{fmtFixed(st.score, 1) ?? '—'}</b></td>
                  <td><Badge tone={scoreTone(st.tone)}>{st.rating_cn}</Badge></td>
                  <td className="ls-num muted">{st.weight_short_pct}%</td>
                  <td className="ls-num muted">{st.weight_swing_pct}%</td>
                  <td className="ls-num muted">{st.weight_long_pct}%</td>
                  <td><span className="small muted">{st.strategy_health_cn}</span></td>
                  <td className="small">{st.explanation_cn}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* 3. 全方位立体诊断：技术面 / 增量主力资金 / 消息催化 / 情绪抱团与量化防带崩 */}
      <div className="nx-grid-2">
        {/* 增量主力资金 */}
        <section className="card" aria-label="增量主力资金与量价流向">
          <div className="ls-hero-top" style={{ marginBottom: 8 }}>
            <h3 style={{ margin: 0 }}>增量主力资金与量能体检</h3>
            <Badge tone={cf.inflow_days_of_5 >= 3 ? 'good' : cf.has_data ? 'neutral' : 'warn'}>{cf.verdict_cn}</Badge>
          </div>
          <div className="ls-etf-kpis" style={{ marginBottom: 8 }}>
            <div className="ls-etf-kpi">
              <div className="ls-metric-label">最新主力净流入</div>
              <div className="ls-metric-val">{cf.latest_main_text}</div>
            </div>
            <div className="ls-etf-kpi">
              <div className="ls-metric-label">近5日主力累计净额</div>
              <div className="ls-metric-val">{cf.five_day_net_text}（{cf.inflow_days_of_5}/5日流入）</div>
            </div>
            <div className="ls-etf-kpi">
              <div className="ls-metric-label">实时量比 / 换手率</div>
              <div className="ls-metric-val">{cf.volume_ratio ?? '—'} 倍 / {cf.turnover_pct ?? '—'}</div>
            </div>
          </div>
          {cf.daily_history.length > 0 ? (
            <table className="ls-table small">
              <thead>
                <tr>
                  <th>交易日</th>
                  <th className="ls-num">主力净流入</th>
                  <th className="ls-num">超大单净流入</th>
                  <th className="ls-num">主力净占比</th>
                </tr>
              </thead>
              <tbody>
                {(cf.daily_history ?? []).map((row) => (
                  <tr key={row.trade_date}>
                    <td>{row.trade_date}</td>
                    <td className={`ls-num ${row.main_net_cny == null ? 'ls-flat' : row.main_net_cny >= 0 ? 'ls-up' : 'ls-down'}`}>{row.main_net_text}</td>
                    <td className={`ls-num ${row.super_large_net_cny == null ? 'ls-flat' : row.super_large_net_cny >= 0 ? 'ls-up' : 'ls-down'}`}>{row.super_large_text}</td>
                    <td className="ls-num muted">{row.main_ratio_pct !== null ? `${row.main_ratio_pct > 0 ? '+' : ''}${row.main_ratio_pct}%` : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <div className="small muted">近期暂无分日主力资金流向记录，请参考上方实时量比与下方筹码成本区。</div>
          )}
        </section>

        {/* 情绪抱团与量化龙头伴生防带崩 */}
        <section className="card" aria-label="情绪抱团与量化龙头伴生体检">
          <div className="ls-hero-top" style={{ marginBottom: 8 }}>
            <h3 style={{ margin: 0 }}>情绪抱团与量化龙头防带崩体检</h3>
            <Badge tone={qc.risk_level === 'high' ? 'bad' : qc.risk_level === 'elevated' ? 'warn' : 'good'}>
              {qc.risk_label_cn}
            </Badge>
          </div>
          <div className="small" style={{ marginBottom: 8 }}>
            <div><b>量化联动定位：</b>{qc.role_cn}</div>
            {qc.detected && qc.bound_stock_name && (
              <div style={{ marginTop: 4 }}>
                <b>绑定关联标的：</b>{qc.bound_stock_name}（{qc.bound_stock_symbol}） · 紧密耦合度 {qc.coupling_score ?? '—'} · 跟跌放大倍数 {qc.downside_beta ?? '—'} 倍
              </div>
            )}
            <div className="muted" style={{ marginTop: 4 }}>{qc.warning_cn}</div>
          </div>
          <div style={{ borderTop: '1px solid var(--border)', paddingTop: 8 }} className="small">
            <div>
              <b>散户情绪与拥挤度：</b>
              <Badge tone={d.sentiment_crowd.crowd_verdict_cn.includes('过热') ? 'bad' : 'good'}>
                {d.sentiment_crowd.crowd_verdict_cn}
              </Badge>
            </div>
            <div className="muted" style={{ marginTop: 4 }}>
              近期活跃发帖 {d.sentiment_crowd.total_posts} 条（主要发酵时段：{d.sentiment_crowd.dominant_session_cn}）— {d.sentiment_crowd.summary_cn}
            </div>
          </div>
        </section>
      </div>

      {/* 4. 大游资 / 机构龙虎榜席位画像（谁买了？次日与长期持仓策略） */}
      <section className="card" aria-label="大游资与机构龙虎榜席位持仓策略分析">
        <div className="ls-hero-top" style={{ marginBottom: 8 }}>
          <div>
            <h3 style={{ margin: 0 }}>大游资与机构龙虎榜画像（谁买了 · 次日与5日持仓风格）</h3>
            <div className="small muted">
              {hm.has_lhb
                ? `最近上榜日：${hm.latest_report_date ?? '—'} · 格局大游资 ${hm.synergy_leader_count} 席 · 一日游砸盘席位 ${hm.one_day_raider_count} 席 · 拉萨散户席位 ${hm.lhasa_buyer_count} 席`
                : '近30日暂无龙虎榜披露（未触发异动上榜，以常规资金主导）'}
            </div>
          </div>
          <Badge tone={hm.fake_institution_verdict_cn.includes('高危') ? 'bad' : hm.has_lhb ? 'good' : 'neutral'}>
            {hm.fake_institution_verdict_cn}
          </Badge>
        </div>

        <div className="small" style={{ marginBottom: 8 }}>
          <b>综合博弈应对：</b>{hm.opponent_strategy_cn}
          {hm.fake_institution_reason ? <span className="muted">（{hm.fake_institution_reason}）</span> : null}
        </div>

        {hm.seats.length > 0 && (
          <div className="ls-table-wrap">
            <table className="ls-table small">
              <thead>
                <tr>
                  <th>席位与大游资身份</th>
                  <th>方向与净额</th>
                  <th>次日（T+1）习惯走势</th>
                  <th>中短期（5日）持仓风格</th>
                  <th>我们的应对策略</th>
                </tr>
              </thead>
              <tbody>
                {hm.seats.map((s, idx) => (
                  <tr key={`${s.seat_name}-${idx}`}>
                    <td>
                      <b>{s.persona_label}</b>
                      <div className="muted">{s.seat_name}</div>
                    </td>
                    <td>
                      <Badge tone={s.side === 'buy' ? 'good' : s.side === 'sell' ? 'bad' : 'warn'}>{s.side_cn}</Badge>
                      <div className="mono">{s.net_amount_text}</div>
                    </td>
                    <td>{s.next_day_t1_behavior}</td>
                    <td>
                      <div>{s.medium_term_5d_behavior}</div>
                      <div className="muted">{s.style_summary}</div>
                    </td>
                    <td>{s.counter_tactic}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* 5. 受控大模型 (gpt-6-luna) 逻辑复核与消息面要点 */}
      <div className="nx-grid-2">
        <section className="card" aria-label="受控大模型定性复核研判">
          <div className="ls-hero-top" style={{ marginBottom: 8 }}>
            <div>
              <h3 style={{ margin: 0 }}>大模型深度复核（{llm.model}）</h3>
              <div className="small muted">
                {llm.evaluated && llm.generated_at_cst ? `复核时间：${llm.generated_at_cst}` : '仅输出定性逻辑与排雷判断，不替代客观收益打分'}
              </div>
            </div>
            <Badge tone={llm.risk_veto ? 'bad' : llm.evaluated && llm.verdict && ['strong_buy', 'buy'].includes(llm.verdict) ? 'good' : 'neutral'}>
              {llm.verdict_label}
            </Badge>
          </div>
          <div className="small" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {llm.holding_horizon && <div><b>建议持股节奏：</b>{llm.holding_horizon}</div>}
            <div><b>核心逻辑与催化复核：</b>{llm.catalyst_thesis}</div>
            <div><b>抱团与量化风险评估：</b>{llm.crowd_and_quant_risk}</div>
            <div><b>买点操作节奏：</b>{llm.entry_tactic}</div>
          </div>
        </section>

        <section className="card" aria-label="技术面与个股消息面速览">
          <div className="ls-hero-top" style={{ marginBottom: 8 }}>
            <h3 style={{ margin: 0 }}>技术面筹码与消息面速览</h3>
            <Badge tone={d.news_catalyst.directive_cn.includes('利好') ? 'good' : d.news_catalyst.directive_cn.includes('否决') ? 'bad' : 'neutral'}>
              {d.news_catalyst.directive_cn}
            </Badge>
          </div>
          <div className="small" style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <div><b>多周期趋势：</b>{d.technical.mtf_label_cn} · {d.technical.trend_cn}</div>
            <div><b>筹码成本重心：</b>{d.technical.cost_center_price ?? '—'} 元 · 核心成交区 [{d.technical.value_area}]</div>
            {d.news_catalyst.bull_points.length > 0 && <div><b>利好依据：</b>{d.news_catalyst.bull_points.join('；')}</div>}
            {d.news_catalyst.bear_points.length > 0 && <div><b>风险提示：</b>{d.news_catalyst.bear_points.join('；')}</div>}
            {d.news_catalyst.verified_news.slice(0, 3).map((nw) => (
              <div key={nw.cluster_id} className="muted">
                • [{nw.polarity === 'positive' ? '利多' : nw.polarity === 'negative' ? '利空' : '中性'}] {nw.headline}
                {nw.published_at ? `（${fmtTime(nw.published_at)}）` : ''}
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}
