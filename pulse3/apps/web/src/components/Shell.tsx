/**
 * Consolidated 5-pillar App Shell:
 * - Single-row, uncluttered sticky topbar with 5 core workspaces (今日选股 · 市场与热点 · 策略与进化 · 实盘与账本 · 系统巡检)
 * - Contextual secondary sub-navigation bar showing only the active workspace's tools (zero functionality lost)
 * - Live SSE push indicator, compact data health pill, Ctrl+K global search across all 25 views, and Light/Dark switch
 */
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link, NavLink, Outlet, useLocation, useSearchParams } from 'react-router-dom';
import { dataStatusQuery } from '../api/keys';
import { USE_MOCK } from '../config';
import { useSyntheticSeen } from '../hooks/useSynthetic';
import { useTheme } from '../hooks/useTheme';
import { useUpdatesStatus } from '../hooks/useUpdates';
import { fmtAge } from '../lib/format';
import { shortcutFor } from '../pages/bf/board/palette';
import { useAuthMe } from '../pages/bf/live/api';
import { ALL_PALETTE_PAGES, NAV_PILLARS, isSubItemActive, resolveActivePillar } from '../routes/navConfig';
import { Badge } from './Badges';
import { CommandPalette } from './CommandPalette';
import { ErrorBoundary } from './ErrorBoundary';

async function mockSwitch(name: string): Promise<void> {
  await fetch(`/__mock/${name}`, { method: 'POST' });
}

function MockControls() {
  const qc = useQueryClient();
  const upd = useUpdatesStatus();
  const act = (name: string) => async (): Promise<void> => {
    await mockSwitch(name);
    upd.pollNow();
    void qc.invalidateQueries({ queryKey: ['dataStatus'] });
  };
  return (
    <span className="mock-controls" aria-label="合成样本控制">
      <button className="btn btn-small" onClick={act('publish')} title="在模拟服务端发布新版本并推送 decision.published">模拟新发布</button>
      <button className="btn btn-small" onClick={act('glitch')} title="推送一条重复事件和一条旧版本事件，页面应忽略">重复/乱序事件</button>
      <button className="btn btn-small" onClick={act('expire')} title="使游标过期，页面应整体重取">游标过期</button>
      <button className="btn btn-small" onClick={act('stale')} title="切换模拟服务端的数据过期状态">切换过期</button>
    </span>
  );
}

function CompactHealthPill() {
  const q = useQuery(dataStatusQuery());
  const items = q.data?.data.items ?? [];
  if (q.isError) return <NavLink to="/ops" className="health-pills"><Badge tone="warn">体检失败</Badge></NavLink>;
  if (!q.data) return <span className="muted small">体检中…</span>;
  // Deduplicate by enabled (source_id/endpoint_id) so one source's historical stock partitions never inflate into dozens of alerts
  const byEp = new Map<string, typeof items>();
  for (const it of items) {
    if (!it.enabled) continue;
    const k = `${it.source_id}/${it.endpoint_id}`;
    const arr = byEp.get(k);
    if (arr) arr.push(it);
    else byEp.set(k, [it]);
  }
  let down = 0;
  let stale = 0;
  let healthy = 0;
  for (const list of byEp.values()) {
    const hasHealthy = list.some((x) => x.runtime_state === 'healthy');
    const allBad = !hasHealthy && list.some((x) => x.runtime_state === 'unavailable' || x.runtime_state === 'auth_required');
    if (allBad) down += 1;
    else if (list.some((x) => x.freshness_state === 'stale')) stale += 1;
    else if (list.every((x) => x.runtime_state === 'healthy')) healthy += 1;
  }
  const complete = byEp.size > 0 && healthy === byEp.size;
  const tone = down ? 'bad' : stale ? 'warn' : complete ? 'good' : 'neutral';
  const text = down ? `通道待修 ${down}` : stale ? `待刷新 ${stale}` : complete ? '数据正常'
    : byEp.size ? `正常通道 ${healthy}/${byEp.size}` : '暂无通道';
  return (
    <NavLink to="/ops" className="health-pills" title={`正在运行的 ${byEp.size} 个数据通道：待修 ${down}、待刷新 ${stale}。点击进入系统体检中心`}>
      <Badge tone={tone}>{text}</Badge>
    </NavLink>
  );
}

export function Shell() {
  const synthetic = useSyntheticSeen();
  const theme = useTheme();
  const upd = useUpdatesStatus();
  const [sp] = useSearchParams();
  const carry = sp.get('release');
  const { pathname } = useLocation();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const authMeQ = useAuthMe();
  const siteUser = authMeQ.data?.data;

  const activePillar = resolveActivePillar(pathname);
  const isStockDetail = pathname.startsWith('/stock/');

  // Ctrl/Cmd+K opens the command palette; "/" focuses the screen ask bar on /screen (never while typing in a field)
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      const action = shortcutFor(e, pathname);
      if (action === 'toggle-palette') {
        e.preventDefault();
        setPaletteOpen((o) => !o);
      } else if (action === 'focus-ask') {
        const ask = document.querySelector<HTMLInputElement>('input[aria-label="问句"]');
        if (ask) {
          e.preventDefault();
          ask.focus();
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [pathname]);

  const themeLabel = theme.choice === 'auto' ? '系统' : theme.choice === 'light' ? '浅色' : '深色';

  return (
    <div className="app">
      {synthetic && (
        <div className="synthetic-banner" role="note">
          <b>合成样本</b>
          <span>当前页面的所有股票、价格、排名和计划都是虚构的演示数据，不是真实行情，也不构成任何投资建议。</span>
          {USE_MOCK && <MockControls />}
        </div>
      )}
      {!upd.connected && (
        <div className="notice notice-bad" role="alert">
          更新通道中断（{upd.lastError}）。页面内容可能已过期，恢复后会自动补取。
          <button className="btn btn-small" onClick={upd.pollNow}>立即重试</button>
        </div>
      )}

      <header className="topbar">
        <NavLink to={carry ? `/?release=${carry}` : '/'} className="brand" aria-label="Pulse 实时选股首页">
          <svg width="24" height="24" viewBox="0 0 32 32" aria-hidden="true">
            <rect width="32" height="32" rx="8" fill="var(--accent)" />
            <path d="M5 18h5l3-8 5 14 3-9h6" fill="none" stroke="#fff" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span>Pulse</span>
        </NavLink>

        <nav className="nav nav-pillars" aria-label="主导航">
          {NAV_PILLARS.map((pillar) => {
            const on = activePillar.id === pillar.id;
            const dest = carry && pillar.to === '/' ? `/?release=${carry}` : pillar.to;
            return (
              <Link
                key={pillar.id}
                to={dest}
                className={on ? 'active' : ''}
                aria-current={on ? 'page' : undefined}
                title={pillar.description}
              >
                {pillar.label}
              </Link>
            );
          })}
        </nav>

        <div className="topbar-right">
          <button
            className="btn btn-small btn-search"
            onClick={() => setPaletteOpen(true)}
            aria-label="打开搜索（Ctrl+K）"
            title="搜索股票或快速跳转任意功能页（Ctrl+K / Cmd+K）"
          >
            <span>搜索</span>
            <kbd className="kbd">Ctrl K</kbd>
          </button>

          <NavLink
            to="/ops"
            className="health-pills"
            title={upd.liveTick?.session_clock.as_of_cst ?? '查看实时推送与系统巡检状态'}
          >
            <Badge tone={upd.streamState === 'live' ? 'good' : upd.streamState === 'retrying' ? 'warn' : 'neutral'}>
              {upd.streamState === 'live' ? '● 实时' : upd.streamState === 'retrying' ? '○ 重连' : '轮询'}
              {upd.liveTick?.session_clock.label ? ` · ${upd.liveTick.session_clock.label}` : ''}
            </Badge>
          </NavLink>

          <CompactHealthPill />

          <button
            className="btn btn-small btn-ghost"
            onClick={upd.refreshAllNow}
            title="立即同步最新行情、快讯与推荐榜"
          >
            {upd.lastOkAt ? fmtAge(new Date(upd.lastOkAt).toISOString()) : '刷新'}
          </button>

          <button
            className="btn btn-small btn-ghost"
            onClick={theme.cycle}
            aria-label={`主题：${themeLabel}`}
            title="切换浅色 / 深色 / 跟随系统主题"
          >
            {themeLabel}
          </button>

          {siteUser && (
            <NavLink
              to="/users"
              className="health-pills"
              title={siteUser.is_admin ? '当前为管理员（全部权限），点击管理子账号与密码' : '当前为普通子账号，点击查看权限或修改密码'}
            >
              <Badge tone={siteUser.is_admin ? 'good' : 'neutral'}>
                {siteUser.is_admin ? `管理员 · ${siteUser.username}` : `子账号 · ${siteUser.username}`}
              </Badge>
            </NavLink>
          )}
        </div>
      </header>

      {/* Contextual Secondary Sub-Navigation Bar */}
      <div className="subnav-wrap">
        <nav className="subnav" aria-label={`${activePillar.label}子导航`}>
          {isStockDetail ? (
            <>
              <Link to="/" className="subnav-item">← 返回实时选股</Link>
              <Link to="/nexus" className="subnav-item">五维选股中枢</Link>
              <Link to="/classic" className="subnav-item">经典总榜与自选</Link>
              <Link to="/themes" className="subnav-item">题材图谱</Link>
              <span className="subnav-sep" aria-hidden="true">|</span>
              <span className="small muted">个股专业研究工作台</span>
            </>
          ) : (
            activePillar.items.map((item) => {
              const on = isSubItemActive(pathname, item);
              const dest = carry && (item.to === '/' || item.to === '/nexus' || item.to === '/classic')
                ? `${item.to}?release=${carry}`
                : item.to;
              return (
                <Link
                  key={item.to}
                  to={dest}
                  className={`subnav-item ${on ? 'active' : ''}`}
                  aria-current={on ? 'page' : undefined}
                  title={item.hint}
                >
                  {item.label}
                </Link>
              );
            })
          )}
        </nav>
      </div>

      <main className="main">
        <ErrorBoundary resetKey={pathname}>
          <Outlet />
        </ErrorBoundary>
      </main>

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        pages={ALL_PALETTE_PAGES}
        release={carry}
      />

      <footer className="footer">
        平台输出的是基于规则与统计的研究结果，不构成投资建议，也不代替你下单。排名是同一目标下的相对顺序，除非标明「校准概率」，否则不是上涨概率。
      </footer>
    </div>
  );
}
