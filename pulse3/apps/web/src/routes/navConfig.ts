/**
 * Consolidated 5-pillar navigation architecture:
 * Reduces 25 flat top-level links into 5 clear, purpose-driven workspaces with contextual sub-tabs,
 * while preserving 100% of existing routes, deep links, and Ctrl+K command palette search.
 */

export interface SubNavItem {
  to: string;
  label: string;
  hint?: string;
  matchPrefixes?: string[];
}

export interface NavPillar {
  id: 'pick' | 'market' | 'evolution' | 'books' | 'ops';
  label: string;
  to: string;
  description: string;
  items: SubNavItem[];
}

export const NAV_PILLARS: NavPillar[] = [
  {
    id: 'pick',
    label: '今日选股',
    to: '/',
    description: '全市场实时行情、多策略共振选股、经典榜单与大白话问句选股',
    items: [
      { to: '/', label: '实时选股雷达', hint: '全A 5,500+ 大盘走势与主板优选股实时更新', matchPrefixes: ['/live'] },
      { to: '/nexus', label: '五维选股中枢', hint: '多策略优选总榜 · 升温板块备选池 · 宏观风向' },
      { to: '/classic', label: '经典总榜与自选', hint: '按短线/波段/长线排名的榜单与个人自选' },
      { to: '/screen', label: '问句选股', hint: '直接输入大白话条件筛选股票' },
      { to: '/themes', label: '题材图谱', hint: '行业与热点板块资金涨跌热力图' },
    ],
  },
  {
    id: 'market',
    label: '市场与热点',
    to: '/market',
    description: '全A实时大盘、量化防带崩雷达、热点板块、周期、龙虎榜与财经日历',
    items: [
      { to: '/market', label: '市场总览' },
      { to: '/themes', label: '题材图谱' },
      { to: '/sector-detail', label: '板块详情', matchPrefixes: ['/sector/'] },
      { to: '/regime', label: '市场周期' },
      { to: '/seats', label: '龙虎榜席位' },
      { to: '/calendar', label: '财经日历' },
    ],
  },
  {
    id: 'evolution',
    label: '策略与进化',
    to: '/evolution',
    description: '短/波/长三周期独立收益调优、66套战法实证赛马、大模型复核及论文落地',
    items: [
      { to: '/evolution', label: '策略进化总控', hint: '三周期独立收益分权 · 66套战法赛马 · 受控大模型复核' },
      { to: '/strategies', label: '策略与联赛' },
      { to: '/playbooks', label: '战法库' },
      { to: '/lab', label: '因子与形态' },
      { to: '/lab/batch', label: '批量对比' },
      { to: '/lab/ledger', label: '历史实验台账' },
      { to: '/papers', label: '研究论文与落地' },
    ],
  },
  {
    id: 'books',
    label: '实盘与账本',
    to: '/portfolio',
    description: '账户可行动计划、融合主书、前向主书与历史战绩',
    items: [
      { to: '/portfolio', label: '账户与可行动' },
      { to: '/lab/fusion', label: '融合主书' },
      { to: '/books', label: '前向主书' },
      { to: '/track-record', label: '榜单战绩' },
      { to: '/lab/fwdlog', label: '前向实验日志' },
      { to: '/lab/batch6', label: '短线研究（第六批）' },
    ],
  },
  {
    id: 'ops',
    label: '系统巡检',
    to: '/ops',
    description: '24×7定时巡检自愈、数据源健康与告警中心',
    items: [
      { to: '/ops', label: '定时巡检与自愈', hint: '5阶段闭环状态 · 计划任务 · 自动恢复日志' },
      { to: '/users', label: '账号与权限', hint: '管理员账号管理 · 子账号分配与密码修改' },
      { to: '/data', label: '数据状态' },
      { to: '/health', label: '数据健康' },
      { to: '/alerts', label: '告警中心' },
    ],
  },
];

function pathMatches(pathname: string, item: SubNavItem): boolean {
  if (item.to === '/') {
    return pathname === '/' || pathname === '/live';
  }
  if (pathname === item.to) return true;
  if (item.matchPrefixes?.some((p) => pathname === p || pathname.startsWith(p))) return true;
  return false;
}

export function resolveActivePillar(pathname: string): NavPillar {
  if (pathname === '/' || pathname === '/live' || pathname.startsWith('/stock/')) {
    return NAV_PILLARS[0]!;
  }
  // Prefer market pillar when directly on /themes so market sub-tabs are accessible,
  // while keeping /themes also one click away from pick pillar's sub-bar!
  if (pathname === '/themes') {
    return NAV_PILLARS[1]!;
  }
  for (const pillar of NAV_PILLARS) {
    if (pillar.items.some((it) => pathMatches(pathname, it))) {
      return pillar;
    }
  }
  return NAV_PILLARS[0]!;
}

export function isSubItemActive(pathname: string, item: SubNavItem): boolean {
  return pathMatches(pathname, item);
}

/** Deduplicated full catalog of all 25 pages for the Ctrl+K command palette. */
export const ALL_PALETTE_PAGES: Array<{ path: string; label: string }> = (() => {
  const seen = new Set<string>();
  const out: Array<{ path: string; label: string }> = [];
  for (const pillar of NAV_PILLARS) {
    for (const item of pillar.items) {
      if (seen.has(item.to)) continue;
      seen.add(item.to);
      out.push({ path: item.to, label: `${pillar.label} · ${item.label}` });
    }
  }
  return out;
})();
