/**
 * Papers, data status, portfolio. Small pages that share the same honesty rules.
 */
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { ops } from '../api/ops';
import { dataStatusQuery } from '../api/keys';
import type { PaperMethodCard, SourceHealth } from '../api/types';
import { AccountSummary, ActionabilityList } from '../components/Account';
import { Badge, MissingText } from '../components/Badges';
import { stockHref } from '../components/Lists';
import { MetaStrip } from '../components/MetaStrip';
import { ReleaseBar } from '../components/ReleaseBar';
import { EmptyState, ErrorState, Loading, SectionTitle } from '../components/States';
import { usePinnedPages } from '../hooks/usePinnedPages';
import { useAccountContext, useAccountProjection } from '../hooks/useAccount';
import { useReleaseSelection } from '../hooks/useRelease';
import { useWatchlists } from '../hooks/useUserState';
import { PUB_STATUS_LABEL, READ_DEPTH_LABEL, fmtAge, fmtInt, fmtMoney, fmtTime } from '../lib/format';
import {
  IMPLEMENTED_PAPER_SHOWCASE,
  plainEndpointName,
  plainFreshnessState,
  plainRuntimeState,
  plainSourceName,
} from '../lib/plainChinese';
import type { Tone } from '../lib/version';
import { useLiveQuotesBatch } from './bf/live/api';
import { extGet } from './ext/c/api';
import type { ForwardBooksData } from './ext/c/types';

export function PapersPage() {
  const [status, setStatus] = useState('');
  const [depth, setDepth] = useState('');
  const pages = usePinnedPages({
    queryKey: ['papers', status, depth],
    fetchPage: (cursor, signal) => ops.listPapers({
      ...(status ? { publication_status: status as PaperMethodCard['publication_status'] } : {}),
      ...(depth ? { read_depth: depth as PaperMethodCard['read_depth'] } : {}), cursor,
    }, { signal }),
    pinOf: () => ({ releaseId: null, rankingId: `${status}|${depth}`, actionabilityId: null }),
    entriesOf: (p) => p.data.items,
    keyOf: (x) => `${x.paper_id}:${x.paper_revision}`,
  });
  return (
    <div className="page">
      <SectionTitle
        title="研究论文与实盘战法落地清单"
        hint="不只做纸面阅读：上方清晰列出每一篇顶刊论文与量化研究成果如何用大白话转化成了本系统真正跑在实盘里的选股战法、盘中做T与防带崩风控；下方为完整原始文献档案库。"
        right={
          <div className="chips">
            <Link className="btn btn-small btn-on" to="/evolution">查看 65 套战法实证排名 →</Link>
            <Link className="btn btn-small" to="/playbooks">查看经典战法库 →</Link>
          </div>
        }
      />

      <section className="card" aria-label="已沉淀落地的顶刊论文与实盘战法" style={{ marginBottom: 16 }}>
        <div className="item-head" style={{ marginBottom: 10 }}>
          <h3 style={{ margin: 0 }}>已沉淀进实盘战法与风控的核心研究成果（{IMPLEMENTED_PAPER_SHOWCASE.length} 大落地引擎）</h3>
          <span className="small muted">以下方法均已写成确定性量化代码，并接入每日选股或 65 套战法实证赛马</span>
        </div>
        <div className="source-grid">
          {IMPLEMENTED_PAPER_SHOWCASE.map((item) => (
            <article key={item.id} className="card" style={{ margin: 0 }}>
              <div className="item-head">
                <b>{item.plainTitle}</b>
                <Badge tone="good">{item.statusLabel}</Badge>
              </div>
              <div className="small muted" style={{ marginBottom: 6 }}>研究来源：{item.academicSource}</div>
              <div className="small" style={{ marginBottom: 4 }}>
                <b>解决什么痛点：</b>{item.painPointPlain}
              </div>
              <div className="small" style={{ marginBottom: 6 }}>
                <b>怎么用进炒股：</b>{item.methodPlain}
              </div>
              <div className="item-head" style={{ marginTop: 6 }}>
                <span className="small muted">落地位置：{item.landedModule}</span>
                <Link className="btn btn-small" to={item.targetPath}>去体验 →</Link>
              </div>
            </article>
          ))}
        </div>
      </section>

      <h3 style={{ marginBottom: 8 }}>原始学术文献调研档案库（追踪阅读深度，未复现的绝不冒充已验证战法）</h3>
      <div className="filters">
        <label className="select-label">发表状态<select value={status} onChange={(e) => setStatus(e.target.value)}><option value="">全部</option>{Object.entries(PUB_STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <label className="select-label">研究进度<select value={depth} onChange={(e) => setDepth(e.target.value)}><option value="">全部</option>{Object.entries(READ_DEPTH_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
      </div>
      {pages.isLoading && <Loading />}
      {pages.error && !pages.firstPage && <ErrorState error={pages.error} what="论文列表" onRetry={pages.reload} />}
      {pages.firstPage && <MetaStrip meta={pages.firstPage.meta} title="文献档案库" hideCoverage />}
      {pages.firstPage && pages.paging.entries.length === 0 && <EmptyState>没有符合条件的文献。</EmptyState>}
      <ul className="cards-list">
        {pages.paging.entries.map((p) => (
          <li key={p.paper_id} className="card item">
            <div className="item-head"><b>{p.title}</b></div>
            <div className="item-head">
              <Badge tone={p.publication_status === 'withdrawn' ? 'bad' : 'neutral'}>{PUB_STATUS_LABEL[p.publication_status]}</Badge>
              <Badge tone={p.read_depth === 'reproduced' ? 'good' : 'neutral'}>{READ_DEPTH_LABEL[p.read_depth]}</Badge>
              <span className="muted small">{p.venue ?? <MissingText>发表期刊未知</MissingText>} · {p.publication_year ?? '年份未知'}</span>
            </div>
            <a href={p.primary_url} target="_blank" rel="noreferrer noopener" className="small">查看原始论文 →</a>
          </li>
        ))}
      </ul>
      {pages.hasMore && <button className="btn" onClick={pages.loadMore} disabled={pages.isFetchingMore}>加载更多</button>}
    </div>
  );
}

const RUNTIME_TONE: Record<SourceHealth['runtime_state'], Tone> = { healthy: 'good', degraded: 'warn', unavailable: 'bad', auth_required: 'bad', paused: 'neutral', unconfigured: 'neutral' };
const RUNTIME_RANK: Record<SourceHealth['runtime_state'], number> = { healthy: 0, paused: 1, unconfigured: 2, degraded: 3, unavailable: 4, auth_required: 5 };

interface GroupedEndpoint {
  key: string;
  source_id: string;
  endpoint_id: string;
  enabled: boolean;
  total_partitions: number;
  healthy_partitions: number;
  runtime_state: SourceHealth['runtime_state'];
  freshness_state: SourceHealth['freshness_state'];
  last_attempt_at: string | null;
  last_transport_ok_at: string | null;
  last_new_record_at: string | null;
  last_canonical_ready_at: string | null;
  max_failures: number;
  last_error_code: string | null;
  next_attempt_at: string | null;
  degraded_partitions: SourceHealth[];
}

function maxIso(a: string | null, b: string | null): string | null {
  if (!a) return b;
  if (!b) return a;
  return a >= b ? a : b;
}

export function DataStatusPage() {
  const q = useQuery(dataStatusQuery());
  const [filter, setFilter] = useState<'all' | 'attention' | 'healthy'>('all');
  const items = q.data?.data.items ?? [];

  const grouped = useMemo<GroupedEndpoint[]>(() => {
    const byKey = new Map<string, SourceHealth[]>();
    for (const s of items) {
      const k = `${s.source_id}/${s.endpoint_id}`;
      const arr = byKey.get(k);
      if (arr) arr.push(s);
      else byKey.set(k, [s]);
    }
    const out: GroupedEndpoint[] = [];
    for (const [key, list] of byKey.entries()) {
      const first = list[0]!;
      const healthyCount = list.filter((x) => x.runtime_state === 'healthy').length;
      const degraded = list.filter((x) => x.runtime_state !== 'healthy');
      // If majority/latest partition is healthy, show healthy unless all partitions are failing
      const worst = list.reduce((acc, cur) => (RUNTIME_RANK[cur.runtime_state] > RUNTIME_RANK[acc.runtime_state] ? cur : acc), first);
      const effState: SourceHealth['runtime_state'] = healthyCount > 0 && degraded.length > 0 ? 'degraded' : worst.runtime_state;
      const bestFresh = list.some((x) => x.freshness_state === 'current')
        ? 'current'
        : list.some((x) => x.freshness_state === 'not_expected')
          ? 'not_expected'
          : list.some((x) => x.freshness_state === 'stale')
            ? 'stale'
            : first.freshness_state;
      let lastAttempt: string | null = null;
      let lastOk: string | null = null;
      let lastNew: string | null = null;
      let lastReady: string | null = null;
      let nextAttempt: string | null = null;
      let maxFail = 0;
      let lastErr: string | null = null;
      for (const x of list) {
        lastAttempt = maxIso(lastAttempt, x.last_attempt_at);
        lastOk = maxIso(lastOk, x.last_transport_ok_at);
        lastNew = maxIso(lastNew, x.last_new_record_at);
        lastReady = maxIso(lastReady, x.last_canonical_ready_at);
        nextAttempt = maxIso(nextAttempt, x.next_attempt_at);
        if (x.consecutive_failures > maxFail) maxFail = x.consecutive_failures;
        if (x.last_error_code) lastErr = x.last_error_code;
      }
      out.push({
        key,
        source_id: first.source_id,
        endpoint_id: first.endpoint_id,
        enabled: list.some((x) => x.enabled),
        total_partitions: list.length,
        healthy_partitions: healthyCount,
        runtime_state: effState,
        freshness_state: bestFresh,
        last_attempt_at: lastAttempt,
        last_transport_ok_at: lastOk,
        last_new_record_at: lastNew,
        last_canonical_ready_at: lastReady,
        max_failures: maxFail,
        last_error_code: lastErr,
        next_attempt_at: nextAttempt,
        degraded_partitions: degraded,
      });
    }
    out.sort((a, b) => RUNTIME_RANK[b.runtime_state] - RUNTIME_RANK[a.runtime_state] || a.key.localeCompare(b.key));
    return out;
  }, [items]);

  const activeGroups = grouped.filter((g) => g.enabled);
  const pausedGroups = grouped.filter((g) => !g.enabled);
  const attentionCount = activeGroups.filter((g) => g.runtime_state !== 'healthy').length;
  const shown = activeGroups.filter((g) => (filter === 'all' ? true : filter === 'attention' ? g.runtime_state !== 'healthy' : g.runtime_state === 'healthy'));

  return (
    <div className="page">
      <SectionTitle
        title="数据通道状态 · 实时采集监控"
        hint="展示正在运行的所有行情、公告、快讯、资金流与龙虎榜数据通道；已退役或由备用源接管的旧通道折叠归档在底部，不再产生误报噪音。"
        right={
          <div className="segmented" role="group" aria-label="按健康度筛选通道">
            <button className={filter === 'all' ? 'on' : ''} onClick={() => setFilter('all')}>运行中通道 ({activeGroups.length})</button>
            <button className={filter === 'attention' ? 'on' : ''} onClick={() => setFilter('attention')}>待关注 ({attentionCount})</button>
            <button className={filter === 'healthy' ? 'on' : ''} onClick={() => setFilter('healthy')}>正常 ({activeGroups.length - attentionCount})</button>
          </div>
        }
      />
      {q.isLoading && <Loading />}
      {q.error && <ErrorState error={q.error} what="数据状态" onRetry={() => void q.refetch()} />}
      {q.data && <MetaStrip meta={q.data.meta} title={`运行中数据通道 ${activeGroups.length} 条`} hideCoverage />}
      {shown.length === 0 && q.data && <EmptyState>当前筛选条件下没有数据通道。</EmptyState>}
      <div className="source-grid">
        {shown.map((s) => (
          <article key={s.key} className="card source">
            <div className="item-head">
              <b>{plainSourceName(s.source_id)}</b>
              <span className="muted small">· {plainEndpointName(s.endpoint_id)}</span>
            </div>
            <div className="item-head">
              <Badge tone="good">运行中</Badge>
              <Badge tone={RUNTIME_TONE[s.runtime_state]}>{plainRuntimeState(s.runtime_state)}</Badge>
              <Badge tone={s.freshness_state === 'current' ? 'good' : 'neutral'}>{plainFreshnessState(s.freshness_state)}</Badge>
              {s.total_partitions > 1 && (
                <Badge tone={s.healthy_partitions === s.total_partitions ? 'good' : 'warn'}>
                  正常分段 {s.healthy_partitions}/{s.total_partitions}
                </Badge>
              )}
            </div>
            <dl className="kv compact">
              <dt>最近一次采集</dt><dd>{s.last_attempt_at ? `${fmtTime(s.last_attempt_at)}（${fmtAge(s.last_attempt_at)}）` : <MissingText>等待首次采集</MissingText>}</dd>
              <dt>最近连接成功</dt><dd>{s.last_transport_ok_at ? fmtTime(s.last_transport_ok_at) : <MissingText>无</MissingText>}</dd>
              <dt>最近收到新数据</dt><dd>{s.last_new_record_at ? fmtTime(s.last_new_record_at) : <MissingText>无</MissingText>}</dd>
              <dt>最近入库可用</dt><dd>{s.last_canonical_ready_at ? fmtTime(s.last_canonical_ready_at) : <MissingText>无</MissingText>}</dd>
              <dt>连续失败次数</dt><dd>{s.max_failures} 次</dd>
            </dl>
          </article>
        ))}
      </div>
      {pausedGroups.length > 0 && (
        <details className="card small" style={{ marginTop: 14 }}>
          <summary>查看 {pausedGroups.length} 个已停用 / 已由备用源替代的历史接口（不计入告警）</summary>
          <ul className="plain" style={{ marginTop: 8 }}>
            {pausedGroups.map((s) => (
              <li key={s.key} style={{ padding: '4px 0' }}>
                <b>{plainSourceName(s.source_id)}</b> · {plainEndpointName(s.endpoint_id)} — <Badge tone="neutral">已停用/已替代</Badge>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

export function PortfolioPage() {
  const rel = useReleaseSelection();
  const acct = useAccountContext();
  const wl = useWatchlists();
  const proj = useAccountProjection(acct.ctx, acct.complete);
  const booksQ = useQuery({
    queryKey: ['extc', 'forward-books'],
    queryFn: ({ signal }) => extGet<ForwardBooksData>('c/forward-books', undefined, signal),
    staleTime: 30_000,
  });
  const wlIds = useMemo(() => (wl.primary?.members.map((m) => m.instrument_id) ?? []), [wl.primary]);
  const wlQuotes = useLiveQuotesBatch(wlIds, wlIds.length > 0);
  const [draft, setDraft] = useState({ account: acct.ctx.accountId ?? '', av: String(acct.ctx.accountVersion ?? ''), vs: acct.ctx.valuationSnapshotId ?? '' });
  const holdings = proj.data?.data.positions.map((p) => p.instrument_id) ?? [];
  const candidates = [...holdings, ...wlIds];
  const books = booksQ.data?.data.books ?? [];

  return (
    <div className="page">
      <ReleaseBar rel={rel} />
      <SectionTitle
        title="账户与可行动 · 实盘账本与自选跟踪"
        hint="自动加载线上跟踪账本（前向主书 / 影子账本）与个人自选实时行情；无需手动输入 UUID 即可直达持仓、净值与次日计划。"
        right={
          <div className="chips">
            <Link className="btn btn-small" to="/books">前向主书详情 →</Link>
            <Link className="btn btn-small" to="/lab/fusion">融合主书 →</Link>
            <Link className="btn btn-small btn-on" to="/">返回实时选股雷达</Link>
          </div>
        }
      />

      {/* Live Tracked Books Overview */}
      <section className="card" aria-label="线上跟踪账本总览">
        <div className="item-head" style={{ marginBottom: 8 }}>
          <h3 style={{ margin: 0 }}>线上实时跟踪账本（{books.length}）</h3>
          <span className="small muted">每日盘后自动按次日开盘成交规则记账结算</span>
        </div>
        {booksQ.isLoading && <Loading label="读取线上跟踪账本…" />}
        {booksQ.error && <ErrorState error={booksQ.error} what="线上跟踪账本" onRetry={() => void booksQ.refetch()} />}
        {!booksQ.isLoading && books.length === 0 && <EmptyState>当前暂无跟踪账本记录。</EmptyState>}
        {books.length > 0 && (
          <div className="books-grid">
            {books.map((b) => {
              const l = b.latest;
              const nav = l?.nav_cny ? Number(l.nav_cny) : null;
              const ret = nav && Number.isFinite(nav) ? ((nav / 1_000_000 - 1) * 100) : null;
              return (
                <article key={b.account_id} className="card" style={{ margin: 0 }}>
                  <div className="item-head">
                    <b>{b.label}</b>
                    <Badge tone="warn">{b.status_label || '检验中'}</Badge>
                    <span className="small muted mono">v{b.account_version}</span>
                  </div>
                  {l ? (
                    <>
                      <dl className="facts" style={{ marginTop: 8 }}>
                        <div><dt>最新交易日</dt><dd className="mono">{l.trade_date}</dd></div>
                        <div><dt>账户净值</dt><dd className="mono">{l.nav_cny ? fmtMoney(l.nav_cny) : '—'}</dd></div>
                        <div>
                          <dt>累计收益</dt>
                          <dd className="mono" style={{ color: ret !== null ? (ret >= 0 ? 'var(--up)' : 'var(--down)') : undefined, fontWeight: 700 }}>
                            {ret !== null ? `${ret >= 0 ? '+' : ''}${ret.toFixed(2)}%` : '—'}
                          </dd>
                        </div>
                        <div><dt>持仓 / 计划买</dt><dd>{l.holdings.length} 只 / {l.planned_buys.length} 只</dd></div>
                      </dl>
                      {l.holdings.length > 0 && (
                        <div className="table-wrap" style={{ marginTop: 8 }}>
                          <table className="table">
                            <thead><tr><th>当前持仓</th><th className="num">数量</th><th className="num">成本</th><th className="num">最新价</th></tr></thead>
                            <tbody>
                              {l.holdings.slice(0, 6).map((h) => (
                                <tr key={h.instrument_id}>
                                  <td><Link to={stockHref(h.instrument_id, rel.effectiveReleaseId)}><b>{h.name ?? h.code}</b> <span className="mono muted">{h.code}</span></Link></td>
                                  <td className="num">{fmtInt(h.quantity)}</td>
                                  <td className="num">{h.cost_cny ? fmtMoney(h.cost_cny) : '—'}</td>
                                  <td className="num">{h.mark_price ? fmtMoney(h.mark_price) : '—'}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                      {l.planned_buys.length > 0 && (
                        <div className="chips" style={{ marginTop: 8 }}>
                          <span className="small muted">次日计划买：</span>
                          {l.planned_buys.slice(0, 5).map((pb) => (
                            <Link key={pb.instrument_id} className="btn btn-small" to={stockHref(pb.instrument_id, rel.effectiveReleaseId)}>
                              #{pb.alpha_rank} {pb.name ?? pb.code}
                            </Link>
                          ))}
                        </div>
                      )}
                    </>
                  ) : <EmptyState>暂无交易日结算记录。</EmptyState>}
                </article>
              );
            })}
          </div>
        )}
      </section>

      {/* Personal Watchlist Live Monitor */}
      <section className="card" aria-label="我的自选实时跟踪">
        <div className="item-head" style={{ marginBottom: 8 }}>
          <h3 style={{ margin: 0 }}>我的自选股实时监控（{wlIds.length} 只）</h3>
          <Link className="btn btn-small" to="/">去实时雷达加自选 (★) →</Link>
        </div>
        {wlIds.length === 0 ? (
          <EmptyState>还没有收藏自选股。在首页「实时选股雷达」点击任意股票旁的 ★ 即可加入自选并联动低吸/止损告警。</EmptyState>
        ) : wlQuotes.isLoading ? (
          <Loading label="读取自选股实时快照…" />
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>股票</th><th className="num">最新价</th><th className="num">涨跌幅</th><th className="num">量比</th><th className="num">换手率</th><th>状态</th></tr></thead>
              <tbody>
                {(wlQuotes.data?.data.items ?? []).map((it) => {
                  const pct = it.pct_chg ? Number(it.pct_chg) : null;
                  return (
                    <tr key={it.instrument_id}>
                      <td><Link to={stockHref(it.instrument_id, rel.effectiveReleaseId)}><b>{it.display_name}</b> <span className="mono muted">{it.symbol}</span></Link></td>
                      <td className="num mono">{it.price ?? '—'}</td>
                      <td className="num mono" style={{ color: pct !== null ? (pct >= 0 ? 'var(--up)' : 'var(--down)') : undefined, fontWeight: 700 }}>
                        {pct !== null ? `${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%` : '—'}
                      </td>
                      <td className="num mono">{it.volume_ratio ? `${it.volume_ratio}x` : '—'}</td>
                      <td className="num mono">{it.turnover_pct ? `${it.turnover_pct}%` : '—'}</td>
                      <td><Badge tone={it.limit_status === 'limit_up' ? 'bad' : 'neutral'}>{it.limit_status === 'limit_up' ? '涨停' : it.freshness_state}</Badge></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Advanced Custom Account Pointer (Collapsed unless active) */}
      <details className="card" open={acct.complete}>
        <summary>指定自定义账本与可行动检查（高级）</summary>
        <form className="form" style={{ marginTop: 10 }} onSubmit={(e) => { e.preventDefault(); acct.set(draft); }}>
          <label>账户编号<input value={draft.account} onChange={(e) => setDraft({ ...draft, account: e.target.value })} placeholder="输入或粘贴账本 UUID" /></label>
          <label>账户版本<input type="number" value={draft.av} onChange={(e) => setDraft({ ...draft, av: e.target.value })} /></label>
          <label>估值快照编号<input value={draft.vs} onChange={(e) => setDraft({ ...draft, vs: e.target.value })} /></label>
          <button className="btn btn-small">加载账本</button>
        </form>
        {acct.complete && (
          <div style={{ marginTop: 12 }}>
            <AccountSummary ctx={acct.ctx} releaseId={rel.effectiveReleaseId} />
            <h3>可行动榜</h3>
            <ActionabilityList ctx={acct.ctx} releaseId={rel.effectiveReleaseId} candidateInstrumentIds={candidates} />
          </div>
        )}
      </details>
    </div>
  );
}
